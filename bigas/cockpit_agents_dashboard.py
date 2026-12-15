"""Cockpit Agents dashboard: MCP analytics, outside agents, autonomy scorecard.

``GET /api/cockpit/agents`` loads this. MCP events come from the analytics store
(Firestore ``mcp_analytics_events``, or the in-memory ring when persist is off /
tests). Gateway agents and pending approvals come from the agent gateway when
it is enabled. Autonomy (readiness vs realized per project) comes from
``cockpit_autonomy`` when ``user_id`` is provided.
"""
from __future__ import annotations

import logging
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_DAYS = 7
MAX_DAYS = 30
EVENT_SCAN_LIMIT = 5000
TOP_N = 12
RECENT_ERRORS = 15


def _parse_ts(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _day_key(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).date().isoformat()


def _finite_latency(value: Any) -> Optional[float]:
    """Latency in ms, or None when the stored value is missing or not a finite number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _pctile(sorted_vals: List[float], p: float) -> Optional[float]:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    rank = (len(sorted_vals) - 1) * p
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return round(sorted_vals[lo], 2)
    frac = rank - lo
    return round(sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac, 2)


def _count_rows(counter: Dict[str, int], *, key_name: str = "name", limit: int = TOP_N) -> List[Dict[str, Any]]:
    rows = [
        {key_name: name, "label": name, "amount": count, "calls": count}
        for name, count in counter.items()
        if name and count
    ]
    rows.sort(key=lambda r: (-int(r["amount"]), str(r[key_name])))
    return rows[:limit]


def _tool_rows(stats: Dict[str, Dict[str, Any]], limit: int = TOP_N) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for name, st in stats.items():
        if not name:
            continue
        calls = int(st.get("calls") or 0)
        if calls <= 0:
            continue
        latencies = [n for n in (st.get("latencies") or []) if _finite_latency(n) is not None]
        avg = round(sum(latencies) / len(latencies), 2) if latencies else None
        rows.append(
            {
                "name": name,
                "label": name,
                "amount": calls,
                "calls": calls,
                "errors": int(st.get("errors") or 0),
                "missing": int(st.get("missing") or 0),
                "avg_latency_ms": avg,
            }
        )
    rows.sort(key=lambda r: (-int(r["amount"]), str(r["name"])))
    return rows[:limit]


def summarize_mcp_events(
    events: List[Dict[str, Any]],
    *,
    days: int,
    now: Optional[datetime] = None,
    truncated: bool = False,
) -> Dict[str, Any]:
    """Roll MCP analytics events into dashboard-friendly counters and series."""
    now = now or datetime.now(timezone.utc)
    days = max(1, min(int(days or DEFAULT_DAYS), MAX_DAYS))
    start = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)

    by_status: Dict[str, int] = defaultdict(int)
    by_harness: Dict[str, int] = defaultdict(int)
    by_agent: Dict[str, int] = defaultdict(int)
    by_event_type: Dict[str, int] = defaultdict(int)
    missing_tools: Dict[str, int] = defaultdict(int)
    tool_stats: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"calls": 0, "errors": 0, "missing": 0, "latencies": []}
    )
    series_by_day: Dict[str, Dict[str, Any]] = {}
    for offset in range(days):
        key = _day_key(start + timedelta(days=offset))
        series_by_day[key] = {
            "date": key,
            "calls": 0,
            "by_status": defaultdict(int),
            "by_harness": defaultdict(int),
        }

    latencies: List[float] = []
    recent_errors: List[Dict[str, Any]] = []
    tool_calls = 0
    success = 0
    error = 0
    missing = 0
    initializes = 0

    for raw in events:
        if not isinstance(raw, dict):
            continue
        ts = _parse_ts(raw.get("timestamp"))
        if ts is None or ts < start or ts > now + timedelta(minutes=5):
            continue
        day = _day_key(ts)
        if day not in series_by_day:
            continue

        event_type = str(raw.get("event_type") or "").strip() or "unknown"
        status = str(raw.get("status") or "").strip() or "unknown"
        tool_name = str(raw.get("tool_name") or "").strip()
        agent_id = str(raw.get("agent_id") or "anonymous").strip() or "anonymous"
        harness = raw.get("client_harness") if isinstance(raw.get("client_harness"), dict) else {}
        harness_name = str(harness.get("name") or "unknown").strip() or "unknown"
        latency_f = _finite_latency(raw.get("latency_ms"))

        by_event_type[event_type] += 1
        by_status[status] += 1
        by_harness[harness_name] += 1
        by_agent[agent_id] += 1
        series_by_day[day]["calls"] += 1
        series_by_day[day]["by_status"][status] += 1
        series_by_day[day]["by_harness"][harness_name] += 1

        if event_type == "initialize":
            initializes += 1
        elif status == "missing_capability" or event_type == "missing_capability":
            missing += 1
            tool_calls += 1
            if tool_name:
                missing_tools[tool_name] += 1
                tool_stats[tool_name]["calls"] += 1
                tool_stats[tool_name]["missing"] += 1
        else:
            tool_calls += 1
            if tool_name:
                tool_stats[tool_name]["calls"] += 1
                if status == "error":
                    tool_stats[tool_name]["errors"] += 1
                if latency_f is not None:
                    tool_stats[tool_name]["latencies"].append(latency_f)
            if status == "success":
                success += 1
            elif status == "error":
                error += 1

        if latency_f is not None and event_type != "initialize":
            latencies.append(latency_f)

        if status == "error" or event_type == "missing_capability" or status == "missing_capability":
            recent_errors.append(
                {
                    "timestamp": ts.isoformat().replace("+00:00", "Z"),
                    "tool_name": tool_name or event_type,
                    "status": status,
                    "error_code": raw.get("error_code"),
                    "error_message": raw.get("error_message"),
                    "agent_id": agent_id,
                    "harness": harness_name,
                }
            )

    latencies = [n for n in latencies if _finite_latency(n) is not None]
    latencies.sort()
    avg_latency = round(sum(latencies) / len(latencies), 2) if latencies else None
    recent_errors.sort(key=lambda row: row.get("timestamp") or "", reverse=True)

    series_days = []
    for key in sorted(series_by_day):
        row = series_by_day[key]
        series_days.append(
            {
                "date": row["date"],
                "calls": row["calls"],
                "by_status": dict(row["by_status"]),
                "by_harness": dict(row["by_harness"]),
            }
        )

    total_events = sum(by_event_type.values())
    return {
        "days": days,
        "start": start.isoformat().replace("+00:00", "Z"),
        "end": now.isoformat().replace("+00:00", "Z"),
        "truncated": truncated,
        "totals": {
            "events": total_events,
            "tool_calls": tool_calls,
            "success": success,
            "error": error,
            "missing_capability": missing,
            "initializes": initializes,
            "avg_latency_ms": avg_latency,
            "p95_latency_ms": _pctile(latencies, 0.95),
            "error_rate_pct": round((error / tool_calls) * 100, 1) if tool_calls else None,
        },
        "by_status": _count_rows(by_status),
        "by_harness": _count_rows(by_harness),
        "by_agent": _count_rows(by_agent),
        "by_tool": _tool_rows(tool_stats),
        "missing_tools": _count_rows(missing_tools),
        "series": {"days": series_days},
        "recent_errors": recent_errors[:RECENT_ERRORS],
    }


def _gateway_snapshot() -> Dict[str, Any]:
    from bigas.gateway import budget
    from bigas.gateway import service as gw

    if not gw.gateway_enabled():
        return {"enabled": False, "paused": False, "agents": [], "pending_approvals": 0}
    try:
        agents = [gw.agent_view(a) for a in gw.list_agents()]
        approvals = gw.pending_approvals()
        return {
            "enabled": True,
            "paused": gw.is_paused(),
            "agents": agents,
            "pending_approvals": len(approvals),
            "usage": budget.gateway_usage_summary(),
            "cursor_cap": {
                "monthly_runs_limit": budget.get_cursor_runs_limit(),
                "used": budget.cursor_runs_used(),
            },
        }
    except Exception as exc:
        logger.exception("Cockpit agents gateway snapshot failed")
        return {
            "enabled": True,
            "paused": False,
            "agents": [],
            "pending_approvals": 0,
            "error": str(exc),
        }


def agents_dashboard(*, days: int = DEFAULT_DAYS, user_id: Optional[str] = None) -> Dict[str, Any]:
    """Build the Agents dashboard payload."""
    from bigas.gateway import mcp_analytics as ma

    days = max(1, min(int(days or DEFAULT_DAYS), MAX_DAYS))
    now = datetime.now(timezone.utc)
    start = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)

    mcp_block: Dict[str, Any] = {
        "enabled": ma.analytics_enabled(),
        "persist": ma.persist_enabled(),
    }
    if not ma.analytics_enabled():
        mcp_block["totals"] = {
            "events": 0,
            "tool_calls": 0,
            "success": 0,
            "error": 0,
            "missing_capability": 0,
            "initializes": 0,
            "avg_latency_ms": None,
            "p95_latency_ms": None,
            "error_rate_pct": None,
        }
        mcp_block.update(
            {
                "days": days,
                "start": start.isoformat().replace("+00:00", "Z"),
                "end": now.isoformat().replace("+00:00", "Z"),
                "truncated": False,
                "by_status": [],
                "by_harness": [],
                "by_agent": [],
                "by_tool": [],
                "missing_tools": [],
                "series": {"days": []},
                "recent_errors": [],
                "hint": "MCP analytics is off (BIGAS_MCP_ANALYTICS_ENABLED).",
            }
        )
    else:
        try:
            events, truncated = ma.list_events_since(start, limit=EVENT_SCAN_LIMIT)
            mcp_block.update(
                summarize_mcp_events(events, days=days, now=now, truncated=truncated)
            )
            if not ma.persist_enabled() and not events:
                mcp_block["hint"] = (
                    "Events are logged to Cloud Logging only "
                    "(BIGAS_MCP_ANALYTICS_PERSIST=off or no Firestore). "
                    "Enable persist to fill this dashboard."
                )
        except Exception as exc:
            logger.exception("Cockpit MCP analytics summary failed")
            mcp_block["error"] = str(exc)
            mcp_block.update(
                summarize_mcp_events([], days=days, now=now, truncated=False)
            )

    autonomy_block: Dict[str, Any] = {
        "days": days,
        "projects": [],
        "totals": {
            "projects": 0,
            "readiness_pct": None,
            "realized_pct": None,
            "agent_events": 0,
            "human_events": 0,
        },
    }
    if user_id:
        try:
            from bigas.cockpit_autonomy import autonomy_dashboard

            autonomy_block = autonomy_dashboard(user_id=user_id, days=days, now=now)
        except Exception as exc:
            logger.exception("Cockpit autonomy scorecard failed")
            autonomy_block["error"] = str(exc)

    return {
        "days": days,
        "gateway": _gateway_snapshot(),
        "mcp": mcp_block,
        "autonomy": autonomy_block,
    }
