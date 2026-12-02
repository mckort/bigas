"""Monthly budgets and usage for outside agents (and owner stats)."""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from bigas.gateway.policy import DENY, Decision
from bigas.gateway.store import get_gateway_store
from bigas.gateway.tiers import ACT, tool_tier

logger = logging.getLogger(__name__)

OWNER_CURSOR_ID = "cursor-implement"
OWNER_STATS_ID = "owner-gateway"

BUDGET_FIELDS = (
    "monthly_call_limit",
    "monthly_operate_limit",
    "monthly_spend_limit",
    "budget_currency",
    "paused_by_budget",
    "warning_80_sent_month",
)


def current_month(now: Optional[float] = None) -> str:
    ts = now if now is not None else time.time()
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m")


def month_label(month: str) -> str:
    try:
        dt = datetime.strptime(month + "-01", "%Y-%m-%d")
        return dt.strftime("%B")
    except ValueError:
        return month


def _metric_key(actor_id: str, metric: str, month: Optional[str] = None) -> str:
    return f"monthly:{actor_id}:{metric}:{month or current_month()}"


def get_monthly_usage(actor_id: str, month: Optional[str] = None) -> Dict[str, Any]:
    store = get_gateway_store()
    month = month or current_month()
    calls_total = store.get_counter(_metric_key(actor_id, "calls_total", month))
    calls_operate = store.get_counter(_metric_key(actor_id, "calls_operate", month))
    spend_micros = store.get_counter(_metric_key(actor_id, "spend_micros", month))
    bigas_usd_micros = store.get_counter(_metric_key(actor_id, "bigas_usd_micros", month))
    return {
        "month": month,
        "calls_total": calls_total,
        "calls_operate": calls_operate,
        "spend_total": round(spend_micros / 1_000_000, 6),
        "bigas_cost_usd": round(bigas_usd_micros / 1_000_000, 6),
    }


def _active_caps(agent: Dict[str, Any]) -> Dict[str, Optional[float]]:
    def _int(value) -> Optional[int]:
        if value is None or value == "":
            return None
        try:
            n = int(value)
        except (TypeError, ValueError):
            return None
        return n if n >= 0 else None

    def _money(value) -> Optional[float]:
        if value is None or value == "":
            return None
        try:
            n = float(value)
        except (TypeError, ValueError):
            return None
        return n if n >= 0 else None

    return {
        "calls": _int(agent.get("monthly_call_limit")),
        "operate": _int(agent.get("monthly_operate_limit")),
        "spend": _money(agent.get("monthly_spend_limit")),
    }


def budget_enabled(agent: Dict[str, Any]) -> bool:
    caps = _active_caps(agent)
    return any(v is not None for v in caps.values()) or bool(agent.get("paused_by_budget"))


def _at_cap(usage: Dict[str, Any], caps: Dict[str, Optional[float]], tier: str) -> Tuple[bool, str]:
    name = "call"
    if caps.get("calls") is not None and usage["calls_total"] >= int(caps["calls"]):
        return True, "call"
    if caps.get("operate") is not None and tier == ACT and usage["calls_operate"] >= int(caps["operate"]):
        return True, "operate"
    if caps.get("spend") is not None and usage["spend_total"] >= float(caps["spend"]):
        return True, "spend"
    return False, name


def _over_any_cap(usage: Dict[str, Any], caps: Dict[str, Optional[float]]) -> bool:
    """True when this month's usage is still at or over any cap, whatever the next tool is."""
    if caps.get("calls") is not None and usage["calls_total"] >= int(caps["calls"]):
        return True
    if caps.get("operate") is not None and usage["calls_operate"] >= int(caps["operate"]):
        return True
    if caps.get("spend") is not None and usage["spend_total"] >= float(caps["spend"]):
        return True
    return False


def _pause_still_applies(agent: Dict[str, Any], caps: Dict[str, Optional[float]]) -> bool:
    """A budget pause blocks calls only while this month is still over a cap.

    ``paused_by_budget_month`` records when the pause happened. A new month, or
    usage that no longer exceeds a cap, means the pause is stale.
    """
    month = current_month()
    paused_month = agent.get("paused_by_budget_month")
    if paused_month and paused_month != month:
        return False
    if not any(v is not None for v in caps.values()):
        return False
    return _over_any_cap(get_monthly_usage(agent["id"], month), caps)


def _clear_budget_pause(agent: Dict[str, Any]) -> None:
    from bigas.gateway import service as gw

    fresh = get_gateway_store().get_agent(agent["id"]) or agent
    fresh["paused_by_budget"] = False
    fresh["paused_by_budget_month"] = None
    fresh["suspended"] = False
    gw._save_agent(fresh)
    agent["paused_by_budget"] = False
    agent["paused_by_budget_month"] = None
    agent["suspended"] = False


def reconcile_budget_pause(agent: Dict[str, Any]) -> None:
    """Clear a budget pause that belongs to an earlier month or no longer exceeds a cap."""
    if not agent.get("id") or agent.get("kind") == "owner" or not agent.get("paused_by_budget"):
        return
    if _pause_still_applies(agent, _active_caps(agent)):
        return
    _clear_budget_pause(agent)


def budget_view(agent: Dict[str, Any]) -> Dict[str, Any]:
    reconcile_budget_pause(agent)
    caps = _active_caps(agent)
    usage = get_monthly_usage(agent["id"])
    limits = {
        "calls": caps["calls"],
        "operate": caps["operate"],
        "spend": caps["spend"],
        "currency": (agent.get("budget_currency") or "SEK").upper(),
    }
    remaining = {}
    if caps["calls"] is not None:
        remaining["calls"] = max(0, int(caps["calls"]) - usage["calls_total"])
    if caps["operate"] is not None:
        remaining["operate"] = max(0, int(caps["operate"]) - usage["calls_operate"])
    if caps["spend"] is not None:
        remaining["spend"] = max(0.0, round(float(caps["spend"]) - usage["spend_total"], 6))
    return {
        "month": usage["month"],
        "limits": limits,
        "used": {
            "calls": usage["calls_total"],
            "operate": usage["calls_operate"],
            "spend": usage["spend_total"],
            "bigas_usd": usage.get("bigas_cost_usd") or 0.0,
        },
        "remaining": remaining,
        "paused_by_budget": bool(agent.get("paused_by_budget")),
        "uncapped": agent.get("kind") == "owner",
    }


def check_before_call(agent: Dict[str, Any], tool_name: str) -> Optional[Decision]:
    if agent.get("kind") == "owner":
        return None
    tier = tool_tier(tool_name)
    reconcile_budget_pause(agent)
    caps = _active_caps(agent)
    if agent.get("paused_by_budget"):
        return Decision(
            DENY,
            tier,
            "Monthly tool call budget exceeded. This agent is paused until you resume it or raise the cap.",
            "budget_exhausted",
        )
    if not any(v is not None for v in caps.values()):
        return None
    usage = get_monthly_usage(agent["id"])
    blocked, kind = _at_cap(usage, caps, tier)
    if not blocked:
        return None
    _auto_pause(agent, kind, caps, usage)
    label = agent.get("name") or agent.get("id") or "This agent"
    if kind == "spend":
        msg = (
            f"{label} reached its monthly spend cap "
            f"({caps['spend']} {(agent.get('budget_currency') or 'SEK').upper()}). "
            "The agent is paused until you resume it or raise the cap."
        )
    elif kind == "operate":
        msg = (
            f"{label} used all {int(caps['operate'])} operate-tier calls this month. "
            "The agent is paused until you resume it or raise the cap."
        )
    else:
        msg = (
            f"{label} used all {int(caps['calls'])} gateway calls this month. "
            "The agent is paused until you resume it or raise the cap."
        )
    return Decision(DENY, tier, msg, "budget_exhausted")


def record_call(
    agent: Dict[str, Any],
    tool_name: str,
    *,
    spend: float = 0.0,
    bigas_usd: float = 0.0,
    save_agent: Optional[Any] = None,
) -> None:
    """Count one gateway call for monthly budgets. Owner calls are tracked but never blocked."""
    actor_id = OWNER_STATS_ID if agent.get("kind") == "owner" else agent["id"]
    tier = tool_tier(tool_name)
    month = current_month()
    store = get_gateway_store()
    store.incr_counter(_metric_key(actor_id, "calls_total", month))
    if tier == ACT:
        store.incr_counter(_metric_key(actor_id, "calls_operate", month))
    try:
        usd = float(bigas_usd or 0.0)
    except (TypeError, ValueError):
        usd = 0.0
    if usd > 0 and agent.get("kind") != "owner":
        usd_micros = int(round(usd * 1_000_000))
        if usd_micros > 0:
            store.incr_counter(_metric_key(actor_id, "bigas_usd_micros", month), usd_micros)
    if spend > 0:
        micros = int(round(float(spend) * 1_000_000))
        if micros > 0:
            store.incr_counter(_metric_key(actor_id, "spend_micros", month), micros)
            try:
                from bigas.gateway import receipts

                receipts.add_spend(agent, spend)
            except Exception:
                logger.exception("Failed to record run receipt spend for %s", agent.get("id"))
    if agent.get("kind") == "owner":
        return
    usage = get_monthly_usage(actor_id, month)
    _maybe_warn_80(agent, usage, save_agent=save_agent)


def _auto_pause(agent: Dict[str, Any], kind: str, caps: Dict[str, Any], usage: Dict[str, Any]) -> None:
    from bigas.gateway import service as gw

    fresh = get_gateway_store().get_agent(agent["id"]) or agent
    fresh["paused_by_budget"] = True
    fresh["paused_by_budget_month"] = current_month()
    fresh["suspended"] = True
    gw._save_agent(fresh)
    gw._cancel_pending(agent_id=agent["id"], note="Agent auto-paused: monthly budget exhausted.")
    gw.audit(
        fresh,
        "gateway",
        "budget_pause",
        code="budget_exhausted",
        arguments={"kind": kind, "usage": usage, "caps": caps},
    )
    _notify_budget(
        f"**{fresh.get('name') or fresh['id']}** reached 100% of its {month_label(current_month())} budget and was paused.",
        critical=True,
    )


def _maybe_warn_80(agent: Dict[str, Any], usage: Dict[str, Any], *, save_agent: Optional[Any] = None) -> None:
    caps = _active_caps(agent)
    month = current_month()
    if agent.get("warning_80_sent_month") == month:
        return
    triggered = False
    for kind, cap, used in (
        ("calls", caps.get("calls"), usage["calls_total"]),
        ("operate", caps.get("operate"), usage["calls_operate"]),
        ("spend", caps.get("spend"), usage["spend_total"]),
    ):
        if cap is None:
            continue
        threshold = max(1, (int(cap * 80) + 99) // 100) if kind != "spend" else max(0.01, float(cap) * 0.8)
        if (kind == "spend" and used >= threshold) or (kind != "spend" and used >= int(threshold)):
            triggered = True
            break
    if not triggered:
        return
    from bigas.gateway import service as gw

    fresh = get_gateway_store().get_agent(agent["id"]) or agent
    fresh["warning_80_sent_month"] = month
    if save_agent:
        save_agent(fresh)
    else:
        gw._save_agent(fresh)
    gw.audit(fresh, "gateway", "budget_warning", code="budget_80", arguments={"usage": usage, "caps": caps})
    label = fresh.get("name") or fresh["id"]
    _notify_budget(
        f"**{label}** has used 80% of its {month_label(month)} budget.",
        critical=False,
    )


def _notify_budget(message: str, *, critical: bool) -> None:
    url = (
        os.environ.get("DISCORD_WEBHOOK_URL_PRODUCT")
        or os.environ.get("DISCORD_WEBHOOK_URL_GATEWAY")
        or os.environ.get("DISCORD_WEBHOOK_URL_CHIEF")
        or ""
    ).strip()
    if not url:
        return
    try:
        from bigas.discord_webhook import post_to_discord

        prefix = "⚠️" if not critical else "🛑"
        post_to_discord(url, f"{prefix} {message}", mirror_chat=False)
    except Exception:
        logger.warning("Gateway budget Discord notification failed", exc_info=True)


def normalize_budget_patch(body: Dict[str, Any]) -> Dict[str, Any]:
    """Validate budget fields from API PATCH / budget CLI."""
    out: Dict[str, Any] = {}
    for key in ("monthly_call_limit", "monthly_operate_limit"):
        if key not in body:
            continue
        value = body[key]
        if value is None or value == "":
            out[key] = None
            continue
        if isinstance(value, bool):
            raise ValueError(f"{key} must be a whole number.")
        try:
            n = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} must be a whole number.") from exc
        if n < 0:
            raise ValueError(f"{key} must be 0 or more.")
        out[key] = n
    if "monthly_spend_limit" in body:
        value = body["monthly_spend_limit"]
        if value is None or value == "":
            out["monthly_spend_limit"] = None
        else:
            try:
                n = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError("monthly_spend_limit must be a number.") from exc
            if n < 0:
                raise ValueError("monthly_spend_limit must be 0 or more.")
            out["monthly_spend_limit"] = n
    if "budget_currency" in body and body["budget_currency"] is not None:
        cur = str(body["budget_currency"]).strip().upper()
        if cur not in {"SEK", "USD"}:
            raise ValueError("budget_currency must be SEK or USD.")
        out["budget_currency"] = cur
    return out


def gateway_usage_summary() -> List[Dict[str, Any]]:
    from bigas.gateway import service as gw

    rows = []
    for agent in gw.list_agents():
        view = budget_view(agent)
        view["id"] = agent["id"]
        view["name"] = agent.get("name") or agent["id"]
        view["level"] = agent.get("level")
        rows.append(view)
    owner_usage = get_monthly_usage(OWNER_STATS_ID)
    rows.append(
        {
            "id": OWNER_STATS_ID,
            "name": "Marcus (owner)",
            "uncapped": True,
            "month": owner_usage["month"],
            "used": {
                "calls": owner_usage["calls_total"],
                "operate": owner_usage["calls_operate"],
                "spend": owner_usage["spend_total"],
                "bigas_usd": owner_usage.get("bigas_cost_usd") or 0.0,
            },
            "limits": {"calls": None, "operate": None, "spend": None, "currency": "SEK"},
            "remaining": {},
            "paused_by_budget": False,
        }
    )
    return rows


# ---------------------------------------------------------------- Cursor implement cap (opt-in)


def _cursor_settings() -> Dict[str, Any]:
    from bigas.gateway import service as gw

    return gw.get_gateway_settings()


def get_cursor_runs_limit() -> Optional[int]:
    raw = _cursor_settings().get("monthly_cursor_runs_limit")
    if raw is None or raw == "":
        return None
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def cursor_runs_used(month: Optional[str] = None) -> int:
    return get_monthly_usage(OWNER_CURSOR_ID, month)["calls_total"]


def check_cursor_implement_launch() -> Optional[str]:
    cap = get_cursor_runs_limit()
    if cap is None:
        return None
    used = cursor_runs_used()
    if used >= cap:
        _notify_budget(
            f"Cursor implementation run cap reached ({used}/{cap} this month). "
            "Raise monthly_cursor_runs_limit in gateway settings or wait for next month.",
            critical=True,
        )
        return (
            f"Monthly Cursor implementation cap reached ({cap} runs). "
            "Nothing was launched; try again next month or raise the cap in Outside agents settings."
        )
    return None


def record_cursor_implement_launch() -> None:
    month = current_month()
    get_gateway_store().incr_counter(_metric_key(OWNER_CURSOR_ID, "calls_total", month))


def set_cursor_runs_limit(value: Optional[int]) -> Dict[str, Any]:
    from bigas.gateway import service as gw

    settings = dict(_cursor_settings())
    settings["monthly_cursor_runs_limit"] = value
    return gw.put_gateway_settings(settings)