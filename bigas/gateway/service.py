"""Agent gateway: who is calling, may they, and what happens if they may not.

Owner credentials (``BIGAS_ACCESS_KEYS``, OAuth logins from the cockpit's
allowed accounts) work exactly as before. Outside agents get a ``bga_`` token
tied to one access level (look, propose, operate). Every agent call is
checked, counted and logged; Act tools wait in the approval queue.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import re
import secrets
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from bigas.gateway import budget, policy, services as gw_services
from bigas.gateway.policy import ALLOW, DENY, LEVELS, OWNER, Decision
from bigas.gateway.store import get_gateway_store, window_key
from bigas.gateway.tiers import (
    ACT,
    PROPOSE,
    SCOPED_AUTO_TOOLS,
    TIER_LABELS,
    is_financial,
    is_irreversible,
    safety_tag_for_tool,
    scoped_auto_kind,
    tool_tier,
)

logger = logging.getLogger(__name__)

TOKEN_PREFIX = "bga_"
CACHE_SECONDS = 90
APPROVAL_TTL_SECONDS = 24 * 3600
SHORT_APPROVAL_TTL_SECONDS = 2 * 3600
SHORT_TTL_TOOLS = {
    "trigger_deployment",
    "cherry_pick_hotfix",
    "ship_project_release",
    "mark_project_release_released",
}
MAX_RESULT_CHARS = 20000
INTENT_ARG = "_intent"

GATEWAY_TOOLS = [
    {
        "name": "gateway_whoami",
        "description": (
            "Who you are in Bigas: your access level, which tools run directly, which need the "
            "owner's approval, your limits used today, and your open approval requests. "
            "Call this first if you are unsure what you may do."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "get_approval_status",
        "description": (
            "Check an approval request you got from a tool that needs the owner's approval. "
            "Returns pending, approved, denied (with the owner's note), expired, or the tool's result once it ran."
        ),
        "parameters": {
            "type": "object",
            "properties": {"approval_id": {"type": "string"}},
            "required": ["approval_id"],
        },
    },
    {
        "name": "list_my_approvals",
        "description": "List your recent approval requests and their status (newest first).",
        "parameters": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["pending", "succeeded", "failed", "denied", "expired", "cancelled"],
                }
            },
        },
    },
]
GATEWAY_TOOL_NAMES = {t["name"] for t in GATEWAY_TOOLS}


class GatewayError(ValueError):
    """A request the owner made that cannot be done (shown to them as is)."""


class GatewayAuditError(RuntimeError):
    """Audit log could not be written (mutating tools fail closed on this)."""


# ---------------------------------------------------------------- config


def gateway_enabled() -> bool:
    return (os.environ.get("BIGAS_AGENT_GATEWAY") or "").strip().lower() in {"1", "true", "yes", "on"}


def validate_gateway_config(access_mode: str) -> None:
    """Refuse to start an enabled gateway that agents could walk around."""
    if gateway_enabled() and access_mode != "restricted":
        raise ValueError(
            "BIGAS_AGENT_GATEWAY is on but BIGAS_ACCESS_MODE is not 'restricted'. "
            "Set BIGAS_ACCESS_MODE=restricted (with BIGAS_ACCESS_KEYS) or turn the gateway off."
        )


def _owner_keys() -> set:
    try:
        from flask import current_app, has_app_context

        if has_app_context():
            keys = current_app.config.get("BIGAS_ACCESS_KEYS")
            if isinstance(keys, str):
                return {k.strip() for k in keys.split(",") if k.strip()}
            if keys:
                return set(keys)
    except RuntimeError:
        pass
    raw = os.environ.get("BIGAS_ACCESS_KEYS") or ""
    return {k.strip() for k in raw.split(",") if k.strip()}


# ---------------------------------------------------------------- cache

_cache: Dict[str, Tuple[float, Any]] = {}
_cache_lock = threading.Lock()


def _cached(key: str, load: Callable[[], Any]) -> Any:
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_SECONDS:
            logger.debug(
                "firestore_cache hit namespace=gateway_service key=%s cfo-saving-id=optimize-firestore-reads",
                key,
            )
            return hit[1]
    logger.debug(
        "firestore_cache miss namespace=gateway_service key=%s cfo-saving-id=optimize-firestore-reads",
        key,
    )
    value = load()
    with _cache_lock:
        _cache[key] = (now, value)
    return value


def _forget(*keys: str) -> None:
    with _cache_lock:
        for key in keys:
            _cache.pop(key, None)


def reset_cache_for_tests() -> None:
    with _cache_lock:
        _cache.clear()


# ---------------------------------------------------------------- identity


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def is_agent_token(credential: Optional[str]) -> bool:
    return bool(credential) and str(credential).startswith(TOKEN_PREFIX)


def owner_agent(agent_id: str, name: str) -> Dict[str, Any]:
    return {"id": agent_id, "name": name, "kind": OWNER}


def resolve_agent(credential: Optional[str]) -> Optional[Dict[str, Any]]:
    """Map a credential to the agent it belongs to. None means not a valid credential."""
    if not credential:
        return None
    if is_agent_token(credential):
        token_hash = _sha256(credential)
        agent_id = _cached(f"tok:{token_hash}", lambda: get_gateway_store().get_token(token_hash))
        if not agent_id:
            return None
        agent = get_agent(agent_id)
        if not agent or agent.get("token_hash") != token_hash:
            return None
        return agent
    if credential in _owner_keys():
        return owner_agent("owner-key", "You (access key)")
    try:
        from bigas.oauth.service import verify_access_token

        payload = verify_access_token(credential)
    except Exception:
        payload = None
    if payload:
        email = str(payload.get("email") or "").strip()
        return owner_agent(f"owner-oauth:{email or 'claude'}", email or "You (Claude)")
    return None


# ---------------------------------------------------------------- agents


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return slug[:40]


def _new_token(agent_id: str) -> str:
    return f"{TOKEN_PREFIX}{agent_id.replace('-', '')[:12]}_{secrets.token_urlsafe(32)}"


def _prepare_agent_policy(agent: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return a deep copy with policy defaults filled in.

    Callers can mutate the result without changing the store row or a later read.
    """
    if not agent:
        return agent
    agent = copy.deepcopy(agent)
    if agent.get("kind") == OWNER:
        return agent
    level = agent.get("level") or "look"
    if "services" not in agent:
        agent["services"] = gw_services.preset_services_for_level(level)
    if "projects" not in agent:
        agent["projects"] = {
            k: level for k in gw_services.portfolio_keys_for_ui()
        }
        agent["needs_project_confirmation"] = True
    if "outbound" not in agent or not isinstance(agent.get("outbound"), dict):
        agent["outbound"] = {}
    return agent


def get_agent(agent_id: str) -> Optional[Dict[str, Any]]:
    def _load():
        return _prepare_agent_policy(get_gateway_store().get_agent(agent_id))

    loaded = _cached(f"agent:{agent_id}", _load)
    if not isinstance(loaded, dict):
        return loaded
    return copy.deepcopy(loaded)


def list_agents() -> List[Dict[str, Any]]:
    agents = [
        prepared
        for prepared in (_prepare_agent_policy(row) for row in get_gateway_store().list_agents())
        if prepared
    ]
    agents.sort(key=lambda a: a.get("created_at") or 0)
    return agents


def _agent_cache_keys(agent: Dict[str, Any]) -> List[str]:
    """Every in-process lookup key for this agent (id and token hash)."""
    keys = [f"agent:{agent['id']}"]
    token_hash = agent.get("token_hash")
    if token_hash:
        keys.append(f"tok:{token_hash}")
    return keys


def _save_agent(agent: Dict[str, Any]) -> None:
    get_gateway_store().put_agent(agent)
    _forget(*_agent_cache_keys(agent))


def _check_level(level: str) -> str:
    level = (level or "").strip().lower()
    if level not in LEVELS:
        raise GatewayError(f"Level must be one of: {', '.join(policy.LEVEL_ORDER)}.")
    return level


def connect_agent(
    name: str,
    level: str,
    *,
    created_by: str = "",
    projects: Optional[Dict[str, str]] = None,
    services: Optional[Dict[str, str]] = None,
    outbound: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], str]:
    """Create an agent and its token. The token is returned once and never stored."""
    name = (name or "").strip()
    agent_id = _slug(name)
    if not agent_id:
        raise GatewayError("Give the agent a name, for example grok-growth.")
    level = _check_level(level)
    store = get_gateway_store()
    if store.get_agent(agent_id):
        raise GatewayError(f"An agent called {agent_id} already exists. Pick another name.")
    token = _new_token(agent_id)
    token_hash = _sha256(token)
    now = time.time()
    agent = {
        "id": agent_id,
        "name": name,
        "kind": "agent",
        "level": level,
        "suspended": False,
        "allow_tools": [],
        "deny_tools": [],
        "limits": {},
        "token_hash": token_hash,
        "token_hint": token[-4:],
        "token_created_at": now,
        "created_at": now,
        "created_by": created_by,
        "last_used_at": None,
        "role": "",
        "heartbeat_interval_sec": None,
        "monthly_call_limit": None,
        "monthly_operate_limit": None,
        "monthly_spend_limit": None,
        "budget_currency": "SEK",
        "paused_by_budget": False,
        "paused_by_budget_month": None,
        "warning_80_sent_month": None,
        "projects": gw_services.normalize_project_map(projects),
        "services": gw_services.normalize_service_map(services, level=level),
        "outbound": gw_services.normalize_outbound_map(outbound),
        "needs_project_confirmation": False,
    }
    store.put_token(token_hash, agent_id)
    _save_agent(agent)
    return agent, token


def new_token(agent_id: str) -> str:
    """Replace an agent's token. The old one stops working at once."""
    agent = _require_agent(agent_id)
    store = get_gateway_store()
    old = agent.get("token_hash")
    token = _new_token(agent_id)
    agent["token_hash"] = _sha256(token)
    agent["token_hint"] = token[-4:]
    agent["token_created_at"] = time.time()
    store.put_token(agent["token_hash"], agent_id)
    _save_agent(agent)
    if old:
        store.delete_token(old)
        _forget(f"tok:{old}")
    return token


def _require_agent(agent_id: str) -> Dict[str, Any]:
    agent = get_gateway_store().get_agent(agent_id)
    if not agent:
        raise GatewayError(f"No agent called {agent_id}.")
    return agent


def _tool_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = value.split(",")
    return [str(v).strip() for v in value if str(v).strip()]


def _normalize_limit_overrides(raw: Any) -> Dict[str, int]:
    """Keep only known limit keys with non-negative ints. Empty/null clears a key."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise GatewayError("limits must be an object, for example {\"proposals_per_day\": 40}.")
    out: Dict[str, int] = {}
    for key, value in raw.items():
        if key not in policy.LIMIT_WINDOWS:
            raise GatewayError(
                f"Unknown limit {key}. Use: {', '.join(sorted(policy.LIMIT_WINDOWS))}."
            )
        if value is None or value == "":
            continue
        # bool subclasses int, so int(True) is 1. Reject before coercing.
        if isinstance(value, bool):
            raise GatewayError(f"{key} must be a whole number.")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise GatewayError(f"{key} must be a whole number.") from exc
        if number < 0:
            raise GatewayError(f"{key} must be 0 or more.")
        out[key] = number
    return out


def _parse_limit_max(key: str, value: Any) -> int:
    if isinstance(value, bool):
        raise GatewayError(f"{key} must be a whole number.")
    # int(20.5) is 20. Reject fractional numbers instead of truncating them.
    if isinstance(value, float) and not value.is_integer():
        raise GatewayError(f"{key} must be a whole number.")
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise GatewayError(f"{key} must be a whole number.") from exc
    if number < 0:
        raise GatewayError(f"{key} must be 0 or more.")
    return number


def _prune_expired_boosts(
    boosts: Optional[Dict[str, Any]], now: Optional[float] = None
) -> Dict[str, Dict[str, Any]]:
    """Drop expired or malformed temporary boosts."""
    ts = time.time() if now is None else now
    out: Dict[str, Dict[str, Any]] = {}
    for key, boost in (boosts or {}).items():
        if key not in policy.LIMIT_WINDOWS:
            continue
        active = policy.active_limit_boost(boost, ts)
        if active is not None:
            out[key] = active
    return out


def _normalize_limit_boost_patch(
    raw: Any, *, now: Optional[float] = None, hours: int = policy.LIMIT_BOOST_HOURS
) -> Tuple[Dict[str, Dict[str, Any]], set[str]]:
    """Validate a boost patch.

    Returns ``(updates, clear_keys)``. ``null`` / ``""`` and an already-expired
    ``until`` clear that key. Omit a key to leave the stored boost alone.
    """
    if raw is None:
        return {}, set()
    if not isinstance(raw, dict):
        raise GatewayError(
            "limit_boosts must be an object, for example {\"proposals_per_day\": 200}."
        )
    if hours <= 0:
        raise GatewayError("boost hours must be greater than 0.")
    ts = time.time() if now is None else now
    until = ts + (hours * 3600)
    out: Dict[str, Dict[str, Any]] = {}
    clear: set[str] = set()
    for key, value in raw.items():
        if key not in policy.LIMIT_WINDOWS:
            raise GatewayError(
                f"Unknown limit {key}. Use: {', '.join(sorted(policy.LIMIT_WINDOWS))}."
            )
        if value is None or value == "":
            clear.add(key)
            continue
        if isinstance(value, dict):
            max_v = _parse_limit_max(key, value.get("max"))
            raw_until = value.get("until")
            if raw_until is None:
                out[key] = {"max": max_v, "until": until}
                continue
            if isinstance(raw_until, bool):
                raise GatewayError(f"{key} until must be a unix timestamp.")
            try:
                until_v = float(raw_until)
            except (TypeError, ValueError, OverflowError) as exc:
                raise GatewayError(f"{key} until must be a unix timestamp.") from exc
            if not math.isfinite(until_v):
                raise GatewayError(f"{key} until must be a unix timestamp.")
            # A timestamp already in the past clears that boost instead of
            # leaving the previous one running.
            if until_v <= ts:
                clear.add(key)
                continue
            out[key] = {"max": max_v, "until": until_v}
        else:
            out[key] = {"max": _parse_limit_max(key, value), "until": until}
    return out, clear


def apply_limit_boosts(
    agent_id: str,
    values: Dict[str, Any],
    *,
    hours: int = policy.LIMIT_BOOST_HOURS,
) -> Dict[str, Any]:
    """Raise one or more limits temporarily; permanent overrides stay unchanged."""
    return update_agent(agent_id, limit_boosts=values, limit_boost_hours=hours)


def update_agent(agent_id: str, **changes: Any) -> Dict[str, Any]:
    agent = _require_agent(agent_id)
    if changes.get("level") is not None:
        agent["level"] = _check_level(changes["level"])
    if changes.get("name") is not None and str(changes["name"]).strip():
        agent["name"] = str(changes["name"]).strip()
    if changes.get("allow_tools") is not None:
        agent["allow_tools"] = _tool_list(changes["allow_tools"])
    if changes.get("deny_tools") is not None:
        agent["deny_tools"] = _tool_list(changes["deny_tools"])
    if "limits" in changes:
        # Replace the whole override map. null clears every override.
        # Omit a key (or pass null for that key) to use the level default.
        agent["limits"] = _normalize_limit_overrides(changes["limits"])
        # Permanent save clears every temporary boost so the two cannot fight.
        agent["limit_boosts"] = {}
    if "limit_boosts" in changes:
        hours = changes.get("limit_boost_hours", policy.LIMIT_BOOST_HOURS)
        try:
            hours = int(hours)
        except (TypeError, ValueError) as exc:
            raise GatewayError("boost hours must be a whole number.") from exc
        raw_boosts = changes["limit_boosts"]
        if raw_boosts is None:
            agent["limit_boosts"] = {}
        else:
            if not isinstance(raw_boosts, dict):
                raise GatewayError(
                    "limit_boosts must be an object, for example {\"proposals_per_day\": 200}."
                )
            now = time.time()
            boosts = _prune_expired_boosts(agent.get("limit_boosts"), now)
            patch, clear_keys = _normalize_limit_boost_patch(raw_boosts, now=now, hours=hours)
            for key in clear_keys:
                boosts.pop(key, None)
            boosts.update(patch)
            agent["limit_boosts"] = boosts
    else:
        agent["limit_boosts"] = _prune_expired_boosts(agent.get("limit_boosts"))
    if changes.get("suspended") is not None:
        agent["suspended"] = bool(changes["suspended"])
        if agent["suspended"]:
            _cancel_pending(agent_id=agent_id, note="Agent paused by the owner.")
        else:
            agent["paused_by_budget"] = False
            agent["paused_by_budget_month"] = None
    if changes.get("resume_budget"):
        agent["paused_by_budget"] = False
        agent["paused_by_budget_month"] = None
        if changes.get("suspended") is None:
            agent["suspended"] = False
    budget_patch = {k: changes[k] for k in budget.BUDGET_FIELDS if k in changes}
    if budget_patch:
        try:
            parsed = budget.normalize_budget_patch(budget_patch)
        except ValueError as exc:
            raise GatewayError(str(exc)) from exc
        for key, value in parsed.items():
            agent[key] = value
        for key in ("monthly_call_limit", "monthly_operate_limit", "monthly_spend_limit"):
            if key in budget_patch and budget_patch[key] in (None, ""):
                agent[key] = None
        raised = any(
            key in budget_patch
            and budget_patch[key] not in (None, "")
            and agent.get(key) is not None
            for key in ("monthly_call_limit", "monthly_operate_limit", "monthly_spend_limit")
        )
        if raised and agent.get("paused_by_budget"):
            agent["paused_by_budget"] = False
            agent["paused_by_budget_month"] = None
            agent["suspended"] = False
    if "projects" in changes:
        agent["projects"] = gw_services.normalize_project_map(changes.get("projects"))
        agent["needs_project_confirmation"] = False
    if "services" in changes:
        agent["services"] = gw_services.normalize_service_map(
            changes.get("services"), level=agent.get("level") or "look"
        )
    if "outbound" in changes:
        agent["outbound"] = gw_services.normalize_outbound_map(changes.get("outbound"))
    if changes.get("clear_project_confirmation"):
        agent["needs_project_confirmation"] = False
    if changes.get("apply_level_preset"):
        agent["services"] = gw_services.preset_services_for_level(agent.get("level") or "look")
    if "role" in changes:
        agent["role"] = str(changes.get("role") or "").strip()
    if "heartbeat_interval_sec" in changes:
        raw = changes.get("heartbeat_interval_sec")
        if raw in (None, ""):
            agent["heartbeat_interval_sec"] = None
        else:
            try:
                seconds = int(raw)
            except (TypeError, ValueError) as exc:
                raise GatewayError("heartbeat_interval_sec must be a whole number.") from exc
            if seconds < 0:
                raise GatewayError("heartbeat_interval_sec must be 0 or more.")
            agent["heartbeat_interval_sec"] = seconds or None
    _save_agent(agent)
    return agent


def remove_agent(agent_id: str) -> None:
    agent = _require_agent(agent_id)
    store = get_gateway_store()
    _cancel_pending(agent_id=agent_id, note="Agent removed by the owner.")
    if agent.get("token_hash"):
        store.delete_token(agent["token_hash"])
        _forget(f"tok:{agent['token_hash']}")
    store.delete_agent(agent_id)
    _forget(f"agent:{agent_id}")


# ---------------------------------------------------------------- pause switch


def is_paused() -> bool:
    return bool(get_gateway_settings().get("paused"))


def get_gateway_settings() -> Dict[str, Any]:
    return dict(_cached("settings", lambda: get_gateway_store().get_settings()))


def put_gateway_settings(settings: Dict[str, Any]) -> Dict[str, Any]:
    get_gateway_store().put_settings(dict(settings))
    _forget("settings")
    return get_gateway_settings()


def set_paused(paused: bool, *, by: str = "") -> Dict[str, Any]:
    settings = get_gateway_settings()
    settings.update({"paused": bool(paused), "paused_by": by, "paused_at": time.time()})
    put_gateway_settings(settings)
    if paused:
        _cancel_pending(note="Outside agents paused by the owner.")
    return settings


# ---------------------------------------------------------------- limits


def _used(agent: Dict[str, Any], now: Optional[float] = None) -> Dict[str, int]:
    store = get_gateway_store()
    out = {}
    for name, seconds in policy.LIMIT_WINDOWS.items():
        out[name] = store.get_counter(window_key(name, agent["id"], seconds, now))
    return out


def count_usage(agent: Dict[str, Any], counters: List[str]) -> None:
    store = get_gateway_store()
    for name in counters:
        store.incr_counter(window_key(name, agent["id"], policy.LIMIT_WINDOWS[name]))


def check(
    agent: Dict[str, Any],
    tool: str,
    arguments: Optional[Dict[str, Any]] = None,
) -> Decision:
    tier = tool_tier(tool)
    if agent.get("kind") == OWNER:
        return Decision(ALLOW, tier)
    agent = _prepare_agent_policy(dict(agent)) or agent
    blocked = budget.check_before_call(agent, tool)
    if blocked is not None:
        return blocked
    decision = policy.decide(
        agent, tool, paused=is_paused(), used=_used(agent), arguments=arguments
    )
    if (
        tool == "autofix_pr"
        and decision.outcome == policy.ALLOW
        and agent.get("kind") != OWNER
    ):
        from bigas.gateway.autofix_policy import (
            autofix_pr_hold_reason,
            evaluate_autofix_pr_auto_run,
        )

        ok, detail = evaluate_autofix_pr_auto_run(agent, arguments or {})
        if ok:
            decision = policy.Decision(
                policy.ALLOW,
                decision.tier,
                detail,
                "pipeline_pr_auto_allowed",
                decision.counters,
            )
        else:
            limits = policy.level_limits(agent)
            counters = [
                name
                for name in ("calls_per_hour", "approval_requests_per_day")
                if name in limits
            ]
            used_map = _used(agent)
            for key in counters:
                cap = limits.get(key)
                if cap is not None and used_map.get(key, 0) >= cap:
                    return policy.Decision(
                        policy.DENY,
                        decision.tier,
                        f"{agent.get('name') or agent.get('id')} has used all {cap} "
                        f"{policy.LIMIT_LABELS[key]}. The limit resets automatically.",
                        "limit_reached",
                    )
            decision = policy.Decision(
                policy.HOLD,
                decision.tier,
                autofix_pr_hold_reason(detail),
                "approval_required_autofix",
                counters,
            )
    return decision


def policy_context_for_call(
    tool: str, arguments: Optional[Dict[str, Any]]
) -> Dict[str, str]:
    defn = gw_services.service_for_tool(tool)
    keys = gw_services.extract_project_keys(tool, arguments or {})[0] if defn else []
    return {
        "service": defn.id if defn else "",
        "service_label": defn.label if defn else "",
        "project_key": keys[0] if keys else "",
    }


def record_monthly_call(
    agent: Dict[str, Any],
    tool: str,
    *,
    spend: float = 0.0,
    bigas_usd: float = 0.0,
) -> None:
    budget.record_call(
        agent, tool, spend=spend, bigas_usd=bigas_usd, save_agent=_save_agent
    )


# ---------------------------------------------------------------- audit


def is_mutating_tier(tier: str) -> bool:
    return tier in (PROPOSE, ACT)


def _audit_entry(
    agent: Dict[str, Any],
    tool: str,
    decision: str,
    *,
    tier: str = "",
    code: str = "",
    status: Optional[int] = None,
    approval_id: str = "",
    ms: Optional[int] = None,
    arguments: Optional[Dict[str, Any]] = None,
    exec_status: str = "",
) -> Dict[str, Any]:
    ctx = policy_context_for_call(tool, arguments)
    return {
        "ts": time.time(),
        "agent_id": agent["id"],
        "agent_name": agent.get("name") or agent["id"],
        "access_level": agent.get("level") or "",
        "tool": tool,
        "tier": tier or tool_tier(tool),
        "decision": decision,
        "code": code,
        "status": status,
        "exec_status": exec_status,
        "approval_id": approval_id or None,
        "ms": ms,
        "args": sorted((arguments or {}).keys()),
        "project_key": ctx.get("project_key") or None,
        "service": ctx.get("service") or None,
    }


def _touch_agent_last_used(agent: Dict[str, Any], tool: str, now: float) -> None:
    last = agent.get("last_used_at") or 0
    if now - last > 60:
        fresh = get_gateway_store().get_agent(agent["id"])
        if fresh:
            fresh["last_used_at"] = now
            fresh["last_tool"] = tool
            # The caller's dict is often the cached agent. Update it too so a
            # later call in the same 60s window does not save again.
            agent["last_used_at"] = now
            _save_agent(fresh)


def audit(
    agent: Dict[str, Any],
    tool: str,
    decision: str,
    *,
    tier: str = "",
    code: str = "",
    status: Optional[int] = None,
    approval_id: str = "",
    ms: Optional[int] = None,
    arguments: Optional[Dict[str, Any]] = None,
    exec_status: str = "",
    fail_closed: bool = False,
) -> Optional[str]:
    if agent.get("kind") == OWNER:
        return None  # owner calls stay as today; the gateway logs outside agents
    entry = _audit_entry(
        agent,
        tool,
        decision,
        tier=tier,
        code=code,
        status=status,
        approval_id=approval_id,
        ms=ms,
        arguments=arguments,
        exec_status=exec_status,
    )
    now = entry["ts"]
    try:
        audit_id = get_gateway_store().add_audit(agent["id"], entry)
    except Exception:
        if fail_closed:
            logger.exception("Gateway audit write failed (fail-closed) for %s", agent.get("id"))
            raise GatewayAuditError("Audit log persistence failure: action aborted") from None
        logger.exception("Gateway audit write failed for %s", agent.get("id"))
        return None
    try:
        _touch_agent_last_used(agent, tool, now)
    except Exception:
        logger.exception("Gateway last-used update failed for %s", agent.get("id"))
    return audit_id


def _completed_audit_code(exec_status: str) -> str:
    if exec_status == "success":
        return "ok"
    if exec_status == "failure":
        return "error"
    return ""


def complete_audit_outcome(
    agent: Dict[str, Any],
    audit_id: str,
    *,
    status: Optional[int] = None,
    ms: Optional[int] = None,
    exec_status: str = "",
    code: Optional[str] = None,
) -> None:
    if agent.get("kind") == OWNER or not audit_id:
        return
    if code is None:
        code = _completed_audit_code(exec_status)
    patch = {"status": status, "ms": ms, "exec_status": exec_status, "code": code}
    try:
        get_gateway_store().update_audit(agent["id"], audit_id, patch)
    except Exception:
        logger.exception("Gateway audit outcome update failed for %s", agent.get("id"))


def reserve_mutating_audit(
    agent: Dict[str, Any],
    tool: str,
    *,
    tier: str,
    arguments: Optional[Dict[str, Any]] = None,
) -> str:
    """Fail-closed pre-dispatch audit reservation for Propose and Act tools."""
    audit_id = audit(
        agent,
        tool,
        "allowed",
        tier=tier,
        code="pre_exec",
        arguments=arguments,
        exec_status="pending",
        fail_closed=True,
    )
    return audit_id or ""


def recent_activity(
    agent_id: str,
    limit: int = 30,
    *,
    since: Optional[float] = None,
    until: Optional[float] = None,
) -> List[Dict[str, Any]]:
    return get_gateway_store().list_audit(agent_id, limit=limit, since=since, until=until)


# ---------------------------------------------------------------- approvals


def args_hash(arguments: Dict[str, Any]) -> str:
    return _sha256(json.dumps(arguments or {}, sort_keys=True, ensure_ascii=False, default=str))


def split_intent(arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
    args = dict(arguments or {})
    intent = str(args.pop(INTENT_ARG, "") or "").strip()[:500]
    return args, intent


def create_approval(
    agent: Dict[str, Any],
    tool_entry: Dict[str, Any],
    arguments: Dict[str, Any],
    *,
    intent: str = "",
    decision: Optional[Decision] = None,
) -> Dict[str, Any]:
    tool = tool_entry.get("name") or ""
    now = time.time()
    ttl = SHORT_APPROVAL_TTL_SECONDS if tool in SHORT_TTL_TOOLS else APPROVAL_TTL_SECONDS
    approval = {
        "id": f"apr_{secrets.token_urlsafe(9)}",
        "agent_id": agent["id"],
        "agent_name": agent.get("name") or agent["id"],
        "tool": tool,
        "tool_path": tool_entry.get("path") or "",
        "tool_method": (tool_entry.get("method") or "POST").upper(),
        "arguments": arguments or {},
        "args_sha256": args_hash(arguments or {}),
        "intent": intent,
        "tier": tool_tier(tool),
        "status": "pending",
        "created_at": now,
        "expires_at": now + ttl,
        "decided_at": None,
        "decided_by": "",
        "note": "",
        "result_status": None,
        "result": None,
    }
    ctx = policy_context_for_call(tool, arguments or {})
    approval["project_key"] = ctx.get("project_key") or ""
    approval["service"] = ctx.get("service") or ""
    approval["service_label"] = ctx.get("service_label") or ""
    get_gateway_store().put_approval(approval)
    if decision is not None:
        count_usage(agent, decision.counters)
    _notify_owner(approval)
    return approval


def _expire_if_due(approval: Dict[str, Any]) -> Dict[str, Any]:
    if approval.get("status") == "pending" and time.time() > (approval.get("expires_at") or 0):
        approval["status"] = "expired"
        approval["decided_at"] = approval.get("expires_at")
        get_gateway_store().put_approval(approval)
    return approval


def get_approval(approval_id: str) -> Optional[Dict[str, Any]]:
    approval = get_gateway_store().get_approval(approval_id)
    return _expire_if_due(approval) if approval else None


def pending_approvals() -> List[Dict[str, Any]]:
    out = []
    for a in get_gateway_store().list_approvals(status="pending"):
        a = _expire_if_due(a)
        if a["status"] == "pending":
            out.append(a)
    out.sort(key=lambda a: a.get("created_at") or 0)
    return out


def _cancel_pending(*, agent_id: Optional[str] = None, note: str = "") -> None:
    for a in get_gateway_store().list_approvals(status="pending", agent_id=agent_id, limit=500):
        a["status"] = "cancelled"
        a["decided_at"] = time.time()
        a["note"] = note
        get_gateway_store().put_approval(a)


def deny_approval(approval_id: str, *, by: str = "", note: str = "") -> Dict[str, Any]:
    approval = get_approval(approval_id)
    if not approval:
        raise GatewayError("That request no longer exists.")
    if approval["status"] != "pending":
        raise GatewayError(f"That request is already {approval['status']}.")
    approval.update(
        {"status": "denied", "decided_at": time.time(), "decided_by": by, "note": (note or "").strip()[:500]}
    )
    get_gateway_store().put_approval(approval)
    agent = get_gateway_store().get_agent(approval["agent_id"])
    if agent:
        audit(
            agent,
            approval["tool"],
            "denied_by_owner",
            approval_id=approval_id,
            exec_status="aborted",
        )
        try:
            from bigas.gateway import receipts

            receipts.on_approval_denied(agent, approval["tool"])
        except Exception:
            logger.exception("Run receipt denied approval hook failed")
    return approval


def approve_approval(
    approval_id: str,
    *,
    by: str = "",
    dispatch: Callable[[str, str, Dict[str, Any]], Tuple[int, Any, str]],
) -> Dict[str, Any]:
    """Approve and run the frozen call now. Limits are checked again first."""
    approval = get_approval(approval_id)
    if not approval:
        raise GatewayError("That request no longer exists.")
    if approval["status"] != "pending":
        raise GatewayError(f"That request is already {approval['status']}.")
    if args_hash(approval.get("arguments") or {}) != approval.get("args_sha256"):
        raise GatewayError("The stored request was changed after it was made. Deny it.")
    agent = get_agent(approval["agent_id"])
    if not agent:
        raise GatewayError("The agent behind this request was removed.")
    recheck = check(agent, approval["tool"], arguments=approval.get("arguments"))
    if recheck.outcome == DENY:
        audit(
            agent,
            approval["tool"],
            "denied",
            tier=recheck.tier,
            code=recheck.code,
            approval_id=approval_id,
            arguments=approval.get("arguments"),
            exec_status="aborted",
        )
        raise GatewayError(f"Can't run it now: {recheck.reason}")

    approval.update({"status": "executing", "decided_at": time.time(), "decided_by": by})
    get_gateway_store().put_approval(approval)
    started = time.time()
    dispatched = False
    bigas_usd = 0.0
    from bigas.gateway import request_cost

    with request_cost.track_gateway_agent_cost(agent["id"]):
        try:
            status_code, _json, text = dispatch(
                approval["tool_path"], approval["tool_method"], approval.get("arguments") or {}
            )
            dispatched = True
            ok = status_code < 400
            approval.update(
                {
                    "status": "succeeded" if ok else "failed",
                    "result_status": status_code,
                    "result": (text or "")[:MAX_RESULT_CHARS],
                }
            )
        except Exception as exc:  # the tool blew up; keep the request honest
            logger.exception("Approved gateway call %s failed", approval_id)
            approval.update({"status": "failed", "result_status": 500, "result": f"Error: {exc}"[:2000]})
        bigas_usd = request_cost.take_bigas_cost_usd()
    get_gateway_store().put_approval(approval)
    if dispatched:
        # Count the run, not the earlier hold. Operate tools always wait for approval,
        # so this is what monthly call and operate caps see.
        spend = request_cost.usd_to_budget_units(
            bigas_usd, agent.get("budget_currency") or "SEK"
        )
        record_monthly_call(agent, approval["tool"], spend=spend, bigas_usd=bigas_usd)
    ok = (approval.get("result_status") or 500) < 400
    audit(
        agent,
        approval["tool"],
        "approved",
        status=approval.get("result_status"),
        approval_id=approval_id,
        ms=int((time.time() - started) * 1000),
        arguments=approval.get("arguments"),
        exec_status="success" if ok else "failure",
    )
    try:
        from bigas.gateway import receipts

        result_body = None
        raw = approval.get("result")
        if isinstance(raw, str) and raw.strip().startswith("{"):
            try:
                result_body = json.loads(raw)
            except json.JSONDecodeError:
                result_body = None
        receipts.on_approval_granted(
            agent,
            approval["tool"],
            status_code=int(approval.get("result_status") or 500),
            response_body=result_body,
            approval_id=approval.get("id") or approval_id,
            arguments=approval.get("arguments") if isinstance(approval.get("arguments"), dict) else None,
        )
    except Exception:
        logger.exception("Run receipt approved hook failed")
    return approval


def approval_for_agent(approval: Dict[str, Any]) -> Dict[str, Any]:
    """What an agent sees about its own request."""
    out = {
        "approval_id": approval["id"],
        "tool": approval["tool"],
        "status": approval["status"],
        "created_at": approval.get("created_at"),
        "expires_at": approval.get("expires_at"),
    }
    if approval.get("note"):
        out["note"] = approval["note"]
    if approval["status"] in {"succeeded", "failed"}:
        out["result"] = approval.get("result")
    out["message"] = {
        "pending": "Waiting for the owner. Check again later.",
        "executing": "Approved and running now.",
        "succeeded": "Approved and done.",
        "failed": "Approved, but the tool failed. See result.",
        "denied": "The owner said no." + (f" Note: {approval['note']}" if approval.get("note") else ""),
        "expired": "Nobody approved it in time. Ask again if it still matters.",
        "cancelled": approval.get("note") or "Cancelled.",
    }.get(approval["status"], "")
    return out


def pending_reply(approval: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "status": "pending_approval",
        "approval_id": approval["id"],
        "expires_at": approval["expires_at"],
        "poll_with": "get_approval_status",
        "message": (
            f"{approval['tool']} needs the owner's approval. It runs exactly as you sent it once they "
            f"approve. Check with get_approval_status(approval_id='{approval['id']}')."
        ),
    }


def _notify_owner(approval: Dict[str, Any]) -> None:
    url = (
        os.environ.get("DISCORD_WEBHOOK_URL_GATEWAY")
        or os.environ.get("DISCORD_WEBHOOK_URL_CHIEF")
        or os.environ.get("DISCORD_WEBHOOK_URL_PRODUCT")
        or ""
    ).strip()
    if not url:
        return
    try:
        from bigas.discord_webhook import post_to_discord
        from bigas.mcp_urls import mcp_public_base_url

        lines = [f"🔐 **{approval['agent_name']}** asks to run `{approval['tool']}`."]
        if approval.get("intent"):
            lines.append(f"Why: {approval['intent']}")
        lines.append(f"Approve or deny in the cockpit: {mcp_public_base_url()}/cockpit")
        post_to_discord(url, "\n".join(lines), mirror_chat=False)
    except Exception:
        logger.warning("Gateway approval notification failed", exc_info=True)


# ---------------------------------------------------------------- agent-facing tools


def whoami(agent: Dict[str, Any], tool_names: List[str]) -> Dict[str, Any]:
    if agent.get("kind") == OWNER:
        return {
            "agent": agent.get("name"),
            "level": "owner",
            "summary": "You are the owner. Every tool runs directly; nothing needs approval.",
        }
    level = LEVELS.get(agent.get("level") or "", {})
    groups = policy.explain(agent, tool_names)
    visible = [t for t in tool_names if policy.tool_visible(agent, t)]
    irreversible = sorted(t for t in visible if is_irreversible(t))
    financial = sorted(t for t in visible if is_financial(t))
    scoped_auto = {
        t: scoped_auto_kind(t)
        for t in visible
        if scoped_auto_kind(t)
    }
    limits = policy.level_limits(agent)
    used = _used(agent)
    pending = [
        approval_for_agent(a)
        for a in get_gateway_store().list_approvals(agent_id=agent["id"], status="pending", limit=20)
    ]
    budget_info = budget.budget_view(agent)
    from bigas.gateway.working_agreement import working_agreement_tips

    tips = working_agreement_tips(intent_arg=INTENT_ARG)
    if irreversible or financial:
        direct_deploy = policy.trigger_deployment_runs_direct(agent, "trigger_deployment", None)
        direct_release = policy.operate_release_deploy_runs_direct(agent, "prepare_deploy", None)
        if ("trigger_deployment" in groups["runs"] and direct_deploy) or (
            "prepare_deploy" in groups["runs"] and direct_release
        ):
            tips.append(
                "Deploy, release, and hotfix tools run directly on Operate projects when the "
                "matching service is on Write. trigger_deployment and prepare_deploy / confirm_deploy "
                "run directly when Deploy / sites is on Write. Live publish follows External communication "
                "(email never Auto)."
            )
        else:
            tips.append(
                "Irreversible and financial tools need owner approval unless Operate direct-run "
                "or External communication Auto applies."
            )
    tips.append(
        "Cursor implement follows Propose/Operate on the project (not a separate service). "
        "Live X/Discord/Dev.to/email uses the outbound matrix; default Off."
    )
    services_map = dict(agent.get("services") or gw_services.preset_services_for_level(agent.get("level") or "look"))
    services_map["cursor_implement"] = gw_services.effective_cursor_implement_mode(agent)
    projects_map = dict(agent.get("projects") or {})
    outbound_map = dict(agent.get("outbound") or {})
    visible_count = len(groups["runs"]) + len(groups["needs_approval"])
    return {
        "agent": agent.get("name"),
        "level": agent.get("level"),
        "summary": level.get("summary", ""),
        "paused": bool(agent.get("suspended")) or is_paused(),
        "allowed_projects": projects_map,
        "services": services_map,
        "outbound": outbound_map,
        "needs_project_confirmation": bool(agent.get("needs_project_confirmation")),
        "tools_summary": {
            "direct_execution_count": len(groups["runs"]),
            "requires_approval_count": len(groups["needs_approval"]),
            "visible_count": visible_count,
        },
        "runs_directly": groups["runs"],
        "needs_owner_approval": groups["needs_approval"],
        "irreversible_tools": irreversible,
        "financial_tools": financial,
        "safety_tags": {
            t: safety_tag_for_tool(t)
            for t in sorted(set(irreversible) | set(financial) | set(scoped_auto))
        },
        "scoped_auto_tools": {
            name: {
                "scope": SCOPED_AUTO_TOOLS.get(name),
                "condition": (
                    "pipeline-opened PR on non-prod base (autofix_auto_bases), "
                    "loop/cooldown guards OK, force=false"
                ),
            }
            for name in sorted(scoped_auto)
        },
        "limits": {
            policy.LIMIT_LABELS[k]: {"used": used.get(k, 0), "max": v} for k, v in limits.items()
        },
        "budget": budget_info,
        "open_approval_requests": pending,
        "tips": tips,
    }


def handle_gateway_tool(
    agent: Dict[str, Any], name: str, arguments: Dict[str, Any], tool_names: List[str]
) -> Tuple[Dict[str, Any], bool]:
    """Run one of the gateway's own tools. Returns (payload, is_error)."""
    if name == "gateway_whoami":
        return whoami(agent, tool_names), False
    if name == "get_approval_status":
        approval_id = str((arguments or {}).get("approval_id") or "").strip()
        approval = get_approval(approval_id) if approval_id else None
        if not approval or (agent.get("kind") != OWNER and approval.get("agent_id") != agent.get("id")):
            return {"error": "No approval request with that id for you."}, True
        return approval_for_agent(approval), False
    if name == "list_my_approvals":
        status = (arguments or {}).get("status") or None
        agent_id = None if agent.get("kind") == OWNER else agent["id"]
        items = get_gateway_store().list_approvals(agent_id=agent_id, status=status, limit=25)
        return {"approvals": [approval_for_agent(_expire_if_due(a)) for a in items]}, False
    return {"error": f"Unknown gateway tool {name}."}, True


# ---------------------------------------------------------------- cockpit views


def agent_view(agent: Dict[str, Any], tool_names: Optional[List[str]] = None) -> Dict[str, Any]:
    level = LEVELS.get(agent.get("level") or "", {})
    budget_info = budget.budget_view(agent)
    out = {
        "id": agent["id"],
        "name": agent.get("name") or agent["id"],
        "level": agent.get("level"),
        "level_label": level.get("label", ""),
        "level_summary": level.get("summary", ""),
        "paused": bool(agent.get("suspended")),
        "paused_by_budget": bool(agent.get("paused_by_budget")),
        "allow_tools": agent.get("allow_tools") or [],
        "deny_tools": agent.get("deny_tools") or [],
        "projects": dict(agent.get("projects") or {}),
        "services": dict(agent.get("services") or gw_services.preset_services_for_level(agent.get("level") or "look")),
        "outbound": dict(agent.get("outbound") or {}),
        "needs_project_confirmation": bool(agent.get("needs_project_confirmation")),
        "portfolio_keys": gw_services.portfolio_keys_for_ui(),
        "outbound_channels": gw_services.outbound_catalog_for_api(),
        "token_hint": agent.get("token_hint") or "",
        "created_at": agent.get("created_at"),
        "last_used_at": agent.get("last_used_at"),
        "last_tool": agent.get("last_tool") or "",
        "role": agent.get("role") or "",
        "heartbeat_interval_sec": agent.get("heartbeat_interval_sec"),
        "limits": [],
    }
    used = _used(agent)
    level_defaults = dict(level.get("limits") or {})
    overrides = agent.get("limits") or {}
    permanent = policy.permanent_level_limits(agent)
    now = time.time()
    boosts = _prune_expired_boosts(agent.get("limit_boosts"), now)
    # Persist pruned boosts so expired rows do not linger after a cockpit load.
    if boosts != (agent.get("limit_boosts") or {}):
        agent["limit_boosts"] = boosts
        _save_agent(agent)
    out["limits"] = []
    for k, v in policy.level_limits(agent, now).items():
        active = policy.active_limit_boost(boosts.get(k), now)
        out["limits"].append(
            {
                "key": k,
                "label": policy.LIMIT_LABELS[k],
                "used": used.get(k, 0),
                "max": v,
                "default": level_defaults.get(k, v),
                "permanent_max": permanent.get(k, v),
                "overridden": k in overrides,
                "boosted": active is not None,
                "boost_until": active["until"] if active else None,
            }
        )
    if tool_names is not None:
        out["tools"] = policy.explain(agent, tool_names)
    out["budget"] = budget_info
    out["budget_currency"] = (agent.get("budget_currency") or "SEK").upper()
    return out


def approval_view(approval: Dict[str, Any]) -> Dict[str, Any]:
    tier = approval.get("tier") or tool_tier(approval.get("tool") or "")
    return {
        "id": approval["id"],
        "agent_id": approval["agent_id"],
        "agent_name": approval.get("agent_name") or approval["agent_id"],
        "tool": approval["tool"],
        "tier_label": TIER_LABELS.get(tier, tier),
        "intent": approval.get("intent") or "",
        "arguments": approval.get("arguments") or {},
        "status": approval["status"],
        "created_at": approval.get("created_at"),
        "expires_at": approval.get("expires_at"),
        "decided_at": approval.get("decided_at"),
        "note": approval.get("note") or "",
        "result": approval.get("result"),
        "project_key": approval.get("project_key") or "",
        "service": approval.get("service") or "",
        "service_label": approval.get("service_label") or "",
    }


def connect_instructions(token: str, base_url: str) -> List[Dict[str, str]]:
    """Copy-paste setup for common MCP clients."""
    url = f"{base_url.rstrip('/')}/mcp"
    return [
        {
            "id": "grok-api",
            "label": "Grok (xAI API, Python)",
            "code": (
                "from xai_sdk import Client\n"
                "from xai_sdk.tools import mcp\n\n"
                "client = Client()  # reads XAI_API_KEY\n"
                "chat = client.chat.create(\n"
                '    model="grok-4",\n'
                f'    tools=[mcp(server_url="{url}", server_label="bigas",\n'
                f'               authorization="Bearer {token}")],\n'
                ")"
            ),
        },
        {
            "id": "grok-build",
            "label": "Grok Build (CLI)",
            "code": f'grok mcp add --transport http bigas {url} --header "Authorization: Bearer {token}"',
        },
        {
            "id": "claude-code",
            "label": "Claude Code",
            "code": f'claude mcp add --transport http bigas {url} --header "Authorization: Bearer {token}"',
        },
        {
            "id": "cursor",
            "label": "Cursor for this outside agent only (mcp.json)",
            "note": (
                "Limited Outside Agents token. Not your owner Desktop Cursor. "
                "Owner Cursor keeps the access key. This token is for Grok Bot "
                "(for example grok-growth) or another limited MCP client."
            ),
            "code": json.dumps(
                {
                    "mcpServers": {
                        "bigas": {
                            "url": url,
                            "headers": {"Authorization": f"Bearer {token}"},
                        }
                    }
                },
                indent=2,
            ),
        },
        {
            "id": "curl",
            "label": "Test with curl",
            "code": (
                f"curl -s {url} -H 'Authorization: Bearer {token}' -H 'Content-Type: application/json' \\\n"
                "  -d '{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\","
                "\"params\":{\"name\":\"gateway_whoami\",\"arguments\":{}}}'"
            ),
        },
    ]


def dispatch_with_owner_key(
    app,
    agent: Optional[Dict[str, Any]] = None,
) -> Callable[[str, str, Dict[str, Any]], Tuple[int, Any, str]]:
    """Run a tool's HTTP handler inside this process with an owner credential."""

    def _dispatch(path: str, method: str, arguments: Dict[str, Any]) -> Tuple[int, Any, str]:
        import json

        from bigas.tickets.actors import ACTOR_HEADER, agent_actor_from_gateway
        from bigas.tickets.claims import bound_gateway_agent

        header = app.config.get("BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key")
        keys = sorted(app.config.get("BIGAS_ACCESS_KEYS") or [])
        headers = {header: keys[0]} if keys else {}
        if agent:
            headers[ACTOR_HEADER] = json.dumps(agent_actor_from_gateway(agent), ensure_ascii=False)
        with bound_gateway_agent(agent):
            with app.test_client() as client:
                if (method or "POST").upper() == "GET":
                    resp = client.open(path, method="GET", headers=headers, query_string=arguments)
                else:
                    resp = client.open(path, method=method or "POST", headers=headers, json=arguments)
        text = resp.get_data(as_text=True)
        body = resp.get_json(silent=True) if resp.is_json else None
        if body is not None:
            from bigas.gateway.mcp_text import mcp_response_text

            text = mcp_response_text(
                (path or "").rsplit("/", 1)[-1],
                body,
                fallback_json=text,
            )
        return resp.status_code, body, text

    return _dispatch
