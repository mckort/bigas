"""Cloudflare Bot Management / managed robots.txt for portfolio sites."""
from __future__ import annotations

import ipaddress
import os
import socket
import time
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urljoin, urlsplit

import requests

from bigas.portfolio import (
    cloudflare_config_for_project,
    site_to_project_map,
    site_urls_for_project,
)

API_BASE = "https://api.cloudflare.com/client/v4"
REQUEST_TIMEOUT = 30
_MAX_REDIRECTS = 3
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_METADATA_HOSTS = {"metadata.google.internal", "metadata.goog"}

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
        detail = _cloudflare_error_detail(errors)
        if not detail:
            detail = (resp.text or "")[:500] or f"HTTP {resp.status_code}"
        raise CloudflareError(f"Cloudflare API error ({resp.status_code}): {detail}")
    if isinstance(payload, dict) and payload.get("success") is False:
        detail = _cloudflare_error_detail(payload.get("errors")) or "unknown error"
        raise CloudflareError(f"Cloudflare API rejected the request: {detail}")
    return payload if isinstance(payload, dict) else {}


def _cloudflare_error_detail(errors: Any) -> str:
    if not isinstance(errors, list) or not errors:
        return ""
    first = errors[0]
    if isinstance(first, dict):
        return str(first.get("message") or first)
    return str(first)


def _resolve_project(project_key: str) -> Dict[str, str]:
    key = (project_key or "").strip().upper()
    if not key:
        raise CloudflareError("project_key is required.")
    cfg = cloudflare_config_for_project(key)
    if not cfg:
        sites = site_urls_for_project(key)
        where = f" ({sites[0]})" if sites else ""
        hint = (
            f" Add cloudflare.zone_id for {key}{where} in bigas.portfolio.yaml, "
            f"or set CLOUDFLARE_ZONE_ID_{key} or BIGAS_CLOUDFLARE_ZONE_MAP."
        )
        raise CloudflareNotConfiguredError(
            f"Cloudflare is not enabled for portfolio project {key}.{hint}"
        )
    return {"project_key": key, **cfg}


def _not_configured_result(
    project_key: str,
    message: str,
    domain: str = "",
) -> Dict[str, Any]:
    text = message or OWNER_TOKEN_INSTRUCTIONS
    return {
        "status": "not_configured",
        "project_key": (project_key or "").strip().upper(),
        "domain": domain or "",
        "owner_action": text,
        "message": text,
    }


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
    try:
        ctx = _resolve_project(project_key)
    except CloudflareNotConfiguredError as exc:
        return _not_configured_result(project_key, str(exc))
    try:
        config = get_bot_management(ctx["zone_id"])
    except CloudflareNotConfiguredError as exc:
        return _not_configured_result(ctx["project_key"], str(exc), ctx.get("domain") or "")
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
    try:
        ctx = _resolve_project(project_key)
    except CloudflareNotConfiguredError as exc:
        return _not_configured_result(project_key, str(exc))
    try:
        config = get_bot_management(ctx["zone_id"])
        body = dict(config)
        body.update(_payload_for_allow(config, allow_ai_crawlers))
        payload = _request("PUT", f"/zones/{ctx['zone_id']}/bot_management", json_body=body)
    except CloudflareNotConfiguredError as exc:
        return _not_configured_result(ctx["project_key"], str(exc), ctx.get("domain") or "")
    raw_result = payload.get("result")
    result: Dict[str, Any] = raw_result if isinstance(raw_result, dict) else body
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
    """True when robots.txt disallows the whole site for this user agent.

    Consecutive ``User-agent`` lines share one group (RFC 9309). An empty
    ``Disallow:`` means allow all, not disallow all.
    """
    if not text or not isinstance(user_agent, str) or not user_agent.strip():
        return False
    ua = user_agent.strip()
    active_agents: List[str] = []
    saw_rules = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        lower = line.lower()
        if lower.startswith("user-agent:"):
            if saw_rules:
                active_agents = []
                saw_rules = False
            agent = line.split(":", 1)[1].strip()
            if agent:
                active_agents.append(agent)
            continue
        saw_rules = True
        if not lower.startswith("disallow:") or not active_agents:
            continue
        path = line.split(":", 1)[1].strip()
        if path != "/":
            continue
        for agent in active_agents:
            if agent == "*" or ua.lower() == agent.lower() or agent.lower() in ua.lower():
                return True
    return False


def _normalize_user_agents(user_agents: Optional[List[str]]) -> List[str]:
    if not user_agents:
        return ["ClaudeBot", "Google-Extended", "GPTBot"]
    if not isinstance(user_agents, list):
        raise CloudflareError("user_agents must be a list of strings.")
    cleaned: List[str] = []
    for ua in user_agents:
        if not isinstance(ua, str):
            raise CloudflareError(
                "user_agents must be non-empty strings without control characters."
            )
        text = ua.strip()
        if not text or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
            raise CloudflareError(
                "user_agents must be non-empty strings without control characters."
            )
        cleaned.append(text)
    return cleaned


def _hosts_for_project(project_key: str) -> Set[str]:
    pk = (project_key or "").strip().upper()
    if not pk:
        return set()
    return {host for host, mapped in site_to_project_map().items() if mapped == pk and host}


def _host_allowed(host: str, port: Optional[int], scheme: str, allowed: Set[str]) -> bool:
    default_port = 443 if scheme == "https" else 80
    if port not in (None, default_port):
        return f"{host}:{port}" in allowed
    return host in allowed or f"{host}:{default_port}" in allowed


def _checked_origin(raw: str, allowed: Set[str], *, mismatch_message: str) -> str:
    text = (raw or "").strip()
    if not text or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise CloudflareError("url contains control characters." if text else mismatch_message)
    if "://" not in text:
        text = "https://" + text
    parts = urlsplit(text)
    scheme = (parts.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise CloudflareError("Only http and https URLs on portfolio sites can be checked.")
    if parts.username or parts.password:
        raise CloudflareError("URLs with credentials are not allowed.")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host or not _host_allowed(host, parts.port, scheme, allowed):
        raise CloudflareError(mismatch_message)
    return f"{scheme}://{host}"


def _resolve_crawler_target(url: str, project_key: str) -> tuple[str, str, Set[str]]:
    """Return project key, origin, and the hosts this check may request."""
    pk = (project_key or "").strip().upper()
    raw = (url or "").strip()
    if pk:
        allowed = _hosts_for_project(pk)
        if raw:
            if not allowed:
                raise CloudflareError(f"No site URL is configured for portfolio project {pk}.")
            origin = _checked_origin(
                raw,
                allowed,
                mismatch_message=f"url host is not a site configured for portfolio project {pk}.",
            )
            return pk, origin, allowed
        urls = site_urls_for_project(pk)
        if not urls:
            raise CloudflareError(f"No site URL is configured for portfolio project {pk}.")
        return pk, urls[0].rstrip("/"), allowed or _hosts_for_project(pk)
    if not raw:
        raise CloudflareError("url or project_key with a mapped site is required.")
    mapping = site_to_project_map()
    origin = _checked_origin(
        raw,
        set(mapping),
        mismatch_message="url host is not a portfolio-configured site.",
    )
    host = (urlsplit(origin).hostname or "").lower()
    mapped = mapping.get(host) or ""
    if not mapped:
        raise CloudflareError("url host is not a portfolio-configured site.")
    return mapped, origin, _hosts_for_project(mapped)


def _ip_is_public(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(addr.is_global)


def _screen_url(url: str, allowed_hosts: Set[str]) -> Optional[str]:
    """Raise when ``url`` must not be requested. Return a DNS error, or None if safe."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise CloudflareError("url contains control characters.")
    parts = urlsplit(url)
    scheme = (parts.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise CloudflareError("Only http and https URLs on portfolio sites can be checked.")
    if parts.username or parts.password:
        raise CloudflareError("URLs with credentials are not allowed.")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host or not _host_allowed(host, parts.port, scheme, allowed_hosts):
        raise CloudflareError("Refusing to follow a redirect off this portfolio site.")
    if host in _METADATA_HOSTS or host.endswith(".metadata.google.internal"):
        raise CloudflareError("Refusing to request a non-public address.")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not _ip_is_public(literal):
            raise CloudflareError("Refusing to request a non-public address.")
        return None
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        return f"Could not resolve host: {exc}"[:200]
    if not infos:
        return "Could not resolve host."
    for info in infos:
        ip_text = str(info[4][0]).split("%", 1)[0]
        try:
            resolved = ipaddress.ip_address(ip_text)
        except ValueError as exc:
            raise CloudflareError("Refusing to request a non-public address.") from exc
        if not _ip_is_public(resolved):
            raise CloudflareError("Refusing to request a non-public address.")
    return None


def _safe_get(
    url: str,
    *,
    allowed_hosts: Set[str],
    user_agent: str,
    read_body: bool,
) -> tuple[Optional[int], Optional[str], str]:
    """GET ``url`` without following redirects onto private or non-portfolio hosts."""
    current = url
    soft = _screen_url(current, allowed_hosts)
    if soft:
        return None, soft, ""
    for _hop in range(_MAX_REDIRECTS + 1):
        try:
            resp = requests.get(
                current,
                timeout=REQUEST_TIMEOUT,
                allow_redirects=False,
                headers={"User-Agent": user_agent},
            )
        except requests.RequestException as exc:
            return None, str(exc)[:200], ""
        status = getattr(resp, "status_code", None)
        if status in _REDIRECT_STATUSES:
            headers = getattr(resp, "headers", {}) or {}
            location = headers.get("Location") or headers.get("location")
            if not location:
                return status, f"HTTP {status}", ""
            nxt = urljoin(current, str(location))
            try:
                soft = _screen_url(nxt, allowed_hosts)
            except CloudflareError as exc:
                return status, str(exc), ""
            if soft:
                return status, soft, ""
            current = nxt
            continue
        body = ""
        if read_body and status is not None and status < 400:
            body = getattr(resp, "text", "") or ""
        error = None
        if status is None:
            error = "Request failed"
        elif status >= 400:
            error = f"HTTP {status}"
        return status, error, body
    return None, "Too many redirects", ""


def _homepage_blocks_crawler(status: Optional[int]) -> bool:
    return status == 403 or status == 429 or (status is not None and status >= 500)


def check_crawler_access(
    *,
    url: str = "",
    project_key: str = "",
    user_agents: Optional[List[str]] = None,
) -> Dict[str, Any]:
    agents = _normalize_user_agents(user_agents)
    pk, base, allowed = _resolve_crawler_target(url, project_key)
    robots_url = f"{base}/robots.txt"

    started = time.perf_counter()
    status_code, error, robots_body = _safe_get(
        robots_url,
        allowed_hosts=allowed,
        user_agent="BigasCrawlerCheck/1.0",
        read_body=True,
    )
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    per_agent: Dict[str, Any] = {}
    for ua in agents:
        disallowed_in_robots = _robots_disallows_user_agent(robots_body, ua)
        page_status, page_err, _page_body = _safe_get(
            base,
            allowed_hosts=allowed,
            user_agent=ua,
            read_body=False,
        )
        per_agent[ua] = {
            "robots_txt_disallow_all": disallowed_in_robots,
            "homepage_http_status": page_status,
            "homepage_error": page_err,
        }

    any_block = any(
        bool(row.get("robots_txt_disallow_all"))
        or _homepage_blocks_crawler(row.get("homepage_http_status"))
        for row in per_agent.values()
    )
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
