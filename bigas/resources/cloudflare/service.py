"""Cloudflare Bot Management / managed robots.txt for portfolio sites."""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, List, Optional

import requests

from bigas.portfolio import cloudflare_config_for_project, site_urls_for_project
from bigas.providers.monitoring.service import _check_http_status

logger = logging.getLogger(__name__)

API_BASE = "https://api.cloudflare.com/client/v4"
REQUEST_TIMEOUT = 30

OWNER_TOKEN_INSTRUCTIONS = (
    "Cloudflare API token is not configured. Create a zone-scoped token for the site with "
    "Bot Management Read + Bot Management Write (or Zone Settings Read/Edit where applicable), "
    "then set CLOUDFLARE_API_TOKEN in Bigas (env or Secret Manager). "
    "Optionally set CLOUDFLARE_ZONE_ID_<PROJECT> or cloudflare.zone_id in bigas.portfolio.yaml."
)


class CloudflareError(Exception):
    """Base error for Cloudflare gateway tools."""


class CloudflareNotConfiguredError(CloudflareError):
    """Missing API token or portfolio zone mapping."""


def _api_token() -> str:
    return (os.environ.get("CLOUDFLARE_API_TOKEN") or "").strip()


def _auth_headers() -> Dict[str, str]:
    token = _api_token()
    if not token:
        raise CloudflareNotConfiguredError(OWNER_TOKEN_INSTRUCTIONS)
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _request(method: str, path: str, *, json_body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    url = f"{API_BASE}{path}"
    try:
        resp = requests.request(
            method,
            url,
            headers=_auth_headers(),
            json=json_body,
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise CloudflareError(f"Cloudflare API request failed: {exc}") from exc
    try:
        payload = resp.json()
    except ValueError:
        payload = {}
    if not resp.ok:
        errors = payload.get("errors") if isinstance(payload, dict) else None
        detail = ""
        if isinstance(errors, list) and errors:
            detail = str(errors[0].get("message") or errors[0])
        if not detail:
            detail = (resp.text or "")[:500] or f"HTTP {resp.status_code}"
        raise CloudflareError(f"Cloudflare API error ({resp.status_code}): {detail}")
    if isinstance(payload, dict) and payload.get("success") is False:
        errors = payload.get("errors") or []
        detail = str(errors[0].get("message") if errors else "unknown error")
        raise CloudflareError(f"Cloudflare API rejected the request: {detail}")
    return payload if isinstance(payload, dict) else {}


def _resolve_project(project_key: str) -> Dict[str, str]:
    key = (project_key or "").strip().upper()
    if not key:
        raise CloudflareError("project_key is required.")
    cfg = cloudflare_config_for_project(key)
    if not cfg:
        sites = site_urls_for_project(key)
        hint = f" Add a cloudflare block with zone_id for {key} in bigas.portfolio.yaml."
        if sites:
            hint = (
                f" Add cloudflare.zone_id for {key} ({sites[0]}) in bigas.portfolio.yaml "
                "or BIGAS_CLOUDFLARE_ZONE_MAP."
            )
        raise CloudflareError(f"Cloudflare is not enabled for portfolio project {key}.{hint}")
    return {"project_key": key, **cfg}


def get_bot_management(zone_id: str) -> Dict[str, Any]:
    payload = _request("GET", f"/zones/{zone_id}/bot_management")
    result = payload.get("result")
    return result if isinstance(result, dict) else {}


def _policy_blocks_ai(config: Dict[str, Any]) -> bool:
    if (config.get("ai_bots_protection") or "").lower() == "block":
        return True
    for field in ("ai_training", "ai_search", "ai_user"):
        val = (config.get(field) or "disabled").lower()
        if val in {"block", "disallow", "only_on_ad_pages"}:
            return True
    if config.get("is_robots_txt_managed") and config.get("bot_preference_sync_enabled"):
        for field in ("ai_training", "ai_search", "ai_user"):
            val = (config.get(field) or "disabled").lower()
            if val not in {"", "disabled"}:
                return True
    return False


def ai_crawlers_summary(config: Dict[str, Any]) -> Dict[str, Any]:
    blocked = _policy_blocks_ai(config)
    return {
        "ai_crawlers_allowed": not blocked,
        "ai_bots_protection": config.get("ai_bots_protection"),
        "ai_training": config.get("ai_training"),
        "ai_search": config.get("ai_search"),
        "ai_user": config.get("ai_user"),
        "bot_preference_sync_enabled": bool(config.get("bot_preference_sync_enabled")),
        "is_robots_txt_managed": bool(config.get("is_robots_txt_managed")),
    }


def get_cloudflare_crawler_policy(project_key: str) -> Dict[str, Any]:
    ctx = _resolve_project(project_key)
    try:
        config = get_bot_management(ctx["zone_id"])
    except CloudflareNotConfiguredError:
        return {
            "status": "not_configured",
            "project_key": ctx["project_key"],
            "domain": ctx.get("domain") or "",
            "owner_action": OWNER_TOKEN_INSTRUCTIONS,
            "message": OWNER_TOKEN_INSTRUCTIONS,
        }
    summary = ai_crawlers_summary(config)
    return {
        "status": "ok",
        "project_key": ctx["project_key"],
        "domain": ctx.get("domain") or "",
        "zone_id_configured": True,
        **summary,
    }


def _payload_for_allow(_current: Dict[str, Any], allow: bool) -> Dict[str, Any]:
    if allow:
        return {
            "ai_bots_protection": "disabled",
            "ai_training": "disabled",
            "ai_search": "disabled",
            "ai_user": "disabled",
        }
    return {
        "ai_bots_protection": "block",
        "ai_training": "disallow",
        "ai_search": "block",
        "ai_user": "block",
        "bot_preference_sync_enabled": True,
    }


def update_cloudflare_crawler_policy(
    project_key: str,
    *,
    allow_ai_crawlers: bool = True,
    reason: str = "",
) -> Dict[str, Any]:
    ctx = _resolve_project(project_key)
    try:
        config = get_bot_management(ctx["zone_id"])
    except CloudflareNotConfiguredError:
        return {
            "status": "not_configured",
            "project_key": ctx["project_key"],
            "domain": ctx.get("domain") or "",
            "owner_action": OWNER_TOKEN_INSTRUCTIONS,
            "message": OWNER_TOKEN_INSTRUCTIONS,
        }
    body = dict(config)
    body.update(_payload_for_allow(config, allow_ai_crawlers))
    payload = _request("PUT", f"/zones/{ctx['zone_id']}/bot_management", json_body=body)
    result = payload.get("result") if isinstance(payload.get("result"), dict) else body
    summary = ai_crawlers_summary(result)
    out: Dict[str, Any] = {
        "status": "executed",
        "project_key": ctx["project_key"],
        "domain": ctx.get("domain") or "",
        "allow_ai_crawlers": allow_ai_crawlers,
        **summary,
    }
    if reason.strip():
        out["reason"] = reason.strip()[:500]
    return out


def _robots_disallows_user_agent(text: str, user_agent: str) -> bool:
    if not text or not user_agent:
        return False
    ua = user_agent.strip()
    lines = text.splitlines()
    active_agents: List[str] = []
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        lower = line.lower()
        if lower.startswith("user-agent:"):
            agent = line.split(":", 1)[1].strip()
            active_agents = [agent] if agent else []
            continue
        if lower.startswith("disallow:") and active_agents:
            path = line.split(":", 1)[1].strip()
            if path in {"", "/"}:
                for agent in active_agents:
                    if agent == "*" or ua.lower() == agent.lower() or agent.lower() in ua.lower():
                        return True
    return False


def check_crawler_access(
    *,
    url: str = "",
    project_key: str = "",
    user_agents: Optional[List[str]] = None,
) -> Dict[str, Any]:
    target = (url or "").strip()
    pk = (project_key or "").strip().upper()
    if not target and pk:
        urls = site_urls_for_project(pk)
        target = urls[0] if urls else ""
    if not target:
        raise CloudflareError("url or project_key with a mapped site is required.")
    if not target.startswith("http://") and not target.startswith("https://"):
        target = f"https://{target}"
    base = target.rstrip("/")
    robots_url = f"{base}/robots.txt"
    agents = user_agents or ["ClaudeBot", "Google-Extended", "GPTBot"]

    started = time.perf_counter()
    status_code, error, _ = _check_http_status(robots_url)
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    robots_body = ""
    if status_code and status_code < 400:
        try:
            resp = requests.get(robots_url, timeout=REQUEST_TIMEOUT, headers={"User-Agent": "BigasCrawlerCheck/1.0"})
            if resp.ok:
                robots_body = resp.text or ""
        except requests.RequestException:
            robots_body = ""

    per_agent: Dict[str, Any] = {}
    for ua in agents:
        disallowed_in_robots = _robots_disallows_user_agent(robots_body, ua)
        page_status: Optional[int] = None
        page_err: Optional[str] = None
        try:
            home = requests.get(
                base,
                timeout=REQUEST_TIMEOUT,
                allow_redirects=True,
                headers={"User-Agent": ua},
            )
            page_status = home.status_code
            if home.status_code >= 400:
                page_err = f"HTTP {home.status_code}"
        except requests.RequestException as exc:
            page_err = str(exc)[:200]
        per_agent[ua] = {
            "robots_txt_disallow_all": disallowed_in_robots,
            "homepage_http_status": page_status,
            "homepage_error": page_err,
        }

    any_block = any(v.get("robots_txt_disallow_all") for v in per_agent.values())
    return {
        "status": "ok",
        "url": base,
        "project_key": pk or None,
        "robots_url": robots_url,
        "robots_http_status": status_code,
        "robots_fetch_error": error,
        "response_time_ms": elapsed_ms,
        "ai_crawlers_likely_blocked": any_block,
        "user_agents": per_agent,
        "robots_txt_excerpt": robots_body[:2000],
    }