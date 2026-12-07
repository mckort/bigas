"""Scheduled job registry, cron helpers, and cockpit heartbeat read model."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from flask import jsonify

from bigas.heartbeats_store import (
    get_heartbeats_store,
    record_job_run,
    safe_is_job_enabled,
    safe_set_job_enabled,
)

logger = logging.getLogger(__name__)

STOCKHOLM = ZoneInfo("Europe/Stockholm")

MAX_CRON_SEARCH_DAYS = 400


@dataclass(frozen=True)
class ScheduledJob:
    id: str
    title: str
    role: str
    cron: str
    timezone: str
    path: str
    method: str = "POST"


JOB_MANIFEST: Tuple[ScheduledJob, ...] = (
    ScheduledJob(
        id="bigas-monday-okr-pulse",
        title="Monday OKR pulse",
        role="Mechanical weekly OKR scoreboard (no new cards)",
        cron="0 9 * * 1",
        timezone="Europe/Stockholm",
        path="/mcp/tools/weekly_okr_pulse",
    ),
    ScheduledJob(
        id="bigas-monday-okr-plan",
        title="Monday OKR plan",
        role="Weekly in-progress loop; opens To Do cards up to cap",
        cron="15 9 * * 1",
        timezone="Europe/Stockholm",
        path="/mcp/tools/weekly_okr_plan",
    ),
    ScheduledJob(
        id="bigas-monthly-okr-impact-review",
        title="Monthly OKR impact review",
        role="Impact verdicts on Done OKR cards",
        cron="0 9 1 * *",
        timezone="Europe/Stockholm",
        path="/mcp/tools/monthly_okr_impact_review",
    ),
    ScheduledJob(
        id="bigas-monthly-okr-research",
        title="Monthly OKR research",
        role="Re-research Objectives still in Research and describe (AI)",
        cron="15 9 1 * *",
        timezone="Europe/Stockholm",
        path="/mcp/tools/monthly_okr_research",
    ),
    ScheduledJob(
        id="bigas-evaluate-goals",
        title="Epic goal evaluation",
        role="Proactive goal engine on delivery Epics",
        cron="0 23 * * 0",
        timezone="Europe/Stockholm",
        path="/api/agents/evaluate-goals",
    ),
    ScheduledJob(
        id="bigas-eval-okr-goal-loop",
        title="OKR goal-loop eval",
        role="LLM benchmark pack (not production OKR automation)",
        cron="0 16 1 * *",
        timezone="Europe/Stockholm",
        path="/tasks/eval/okr-goal-loop",
    ),
)

_JOBS_BY_ID = {job.id: job for job in JOB_MANIFEST}
_JOBS_BY_PATH = {(job.path.rstrip("/"), job.method.upper()): job for job in JOB_MANIFEST}


def job_for_path(path: str, method: str = "POST") -> Optional[ScheduledJob]:
    return _JOBS_BY_PATH.get((path.rstrip("/"), method.upper()))


def _parse_cron_field(part: str, minimum: int, maximum: int) -> Callable[[int], bool]:
    part = (part or "*").strip()
    if part == "*":
        return lambda value: True

    def _parse_piece(piece: str) -> List[int]:
        piece = piece.strip()
        if piece == "*":
            return list(range(minimum, maximum + 1))
        if piece.startswith("*/"):
            step = int(piece[2:])
            return list(range(minimum, maximum + 1, step))
        if "-" in piece:
            start_s, end_s = piece.split("-", 1)
            start, end = int(start_s), int(end_s)
            return list(range(start, end + 1))
        return [int(piece)]

    allowed: set[int] = set()
    for segment in part.split(","):
        for value in _parse_piece(segment):
            if minimum <= value <= maximum:
                allowed.add(value)

    return lambda value: value in allowed


def _field_is_star(part: str) -> bool:
    return (part or "*").strip() == "*"


def _dow_matches(dow_ok: Callable[[int], bool], cron_dow: int) -> bool:
    # Cloud Scheduler / standard cron: 0 and 7 are both Sunday.
    return dow_ok(cron_dow) or (cron_dow == 0 and dow_ok(7))


def _cron_matches(cron: str, stamp: datetime) -> bool:
    minute, hour, dom_part, month, dow_part = cron.split()
    minute_ok = _parse_cron_field(minute, 0, 59)
    hour_ok = _parse_cron_field(hour, 0, 23)
    dom_ok = _parse_cron_field(dom_part, 1, 31)
    month_ok = _parse_cron_field(month, 1, 12)
    dow_ok = _parse_cron_field(dow_part, 0, 7)

    cron_dow = (stamp.weekday() + 1) % 7  # Monday=1 … Sunday=0 in cron
    dom_hit = dom_ok(stamp.day)
    dow_hit = _dow_matches(dow_ok, cron_dow)
    # When both day-of-month and day-of-week are restricted (neither is *),
    # standard cron and Cloud Scheduler match if either field matches.
    # A * in either field keeps the usual AND.
    if not _field_is_star(dom_part) and not _field_is_star(dow_part):
        day_ok = dom_hit or dow_hit
    else:
        day_ok = dom_hit and dow_hit
    return minute_ok(stamp.minute) and hour_ok(stamp.hour) and month_ok(stamp.month) and day_ok


def cron_next_after(cron: str, tz: ZoneInfo, after: datetime) -> datetime:
    """Next fire at or after ``after`` (timezone-aware)."""
    if after.tzinfo is None:
        cursor = after.replace(tzinfo=timezone.utc).astimezone(tz)
    else:
        cursor = after.astimezone(tz)
    cursor = cursor.replace(second=0, microsecond=0) + timedelta(minutes=1)
    deadline = cursor + timedelta(days=MAX_CRON_SEARCH_DAYS)
    while cursor < deadline:
        if _cron_matches(cron, cursor):
            return cursor
        cursor += timedelta(minutes=1)
    raise ValueError(f"No cron match within {MAX_CRON_SEARCH_DAYS} days for {cron!r}")


def cron_interval_seconds(cron: str, tz: ZoneInfo, *, reference: Optional[datetime] = None) -> int:
    ref = reference or datetime.now(tz)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=tz)
    else:
        ref = ref.astimezone(tz)
    first = cron_next_after(cron, tz, ref - timedelta(minutes=1))
    second = cron_next_after(cron, tz, first)
    gap = int((second - first).total_seconds())
    return max(gap, 60)


def format_interval(seconds: int) -> str:
    if seconds < 0:
        return "Not monitored"
    if seconds < 3600:
        minutes = max(1, seconds // 60)
        return f"Every {minutes} min"
    if seconds < 86400:
        hours = max(1, seconds // 3600)
        return f"Every {hours} h"
    days = max(1, seconds // 86400)
    return f"Every {days} d"


def _parse_iso(value: Any) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _response_status(result: Any) -> int:
    if isinstance(result, tuple):
        if len(result) >= 2 and isinstance(result[1], int):
            return int(result[1])
        body = result[0]
        if hasattr(body, "status_code"):
            return int(body.status_code)
        return 200
    if hasattr(result, "status_code"):
        return int(result.status_code)
    return 200


def _response_error_snippet(result: Any) -> str:
    try:
        if isinstance(result, tuple):
            body = result[0]
        else:
            body = result
        if hasattr(body, "get_json"):
            data = body.get_json(silent=True) or {}
            if isinstance(data, dict):
                return str(data.get("error") or data.get("detail") or data)[:500]
    except Exception:
        pass
    return f"HTTP {_response_status(result)}"


def execute_scheduled_job(job_id: str, fn: Callable[[], Any]) -> Any:
    if not safe_is_job_enabled(job_id):
        record_job_run(job_id, "skipped")
        return jsonify({"skipped": "disabled"}), 200
    try:
        result = fn()
    except Exception as exc:
        record_job_run(job_id, "failed", error=str(exc))
        raise
    status = _response_status(result)
    if status >= 400:
        record_job_run(job_id, "failed", error=_response_error_snippet(result))
    else:
        record_job_run(job_id, "success")
    return result


def scheduled_heartbeat(job_id: str) -> Callable:
    """Decorator for Cloud Scheduler HTTP handlers."""

    def decorator(view: Callable) -> Callable:
        @wraps(view)
        def wrapped(*args, **kwargs):
            return execute_scheduled_job(job_id, lambda: view(*args, **kwargs))

        return wrapped

    return decorator


def list_heartbeats(now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    store = get_heartbeats_store()
    rows: List[Dict[str, Any]] = []

    for job in JOB_MANIFEST:
        tz = ZoneInfo(job.timezone)
        state = store.get(job.id) or {}
        enabled = bool(state.get("enabled", True))
        interval = cron_interval_seconds(job.cron, tz, reference=now.astimezone(tz))
        next_run = None
        if enabled:
            try:
                next_run = cron_next_after(job.cron, tz, now.astimezone(tz)).astimezone(timezone.utc)
            except ValueError:
                next_run = None
        rows.append(
            {
                "id": job.id,
                "name": job.title,
                "type": "internal_cron",
                "role": job.role,
                "schedule": job.cron,
                "schedule_label": f"{job.cron} ({job.timezone})",
                "interval_sec": interval,
                "interval_label": format_interval(interval),
                "last_run_at": state.get("last_run_at"),
                "last_status": state.get("last_status"),
                "last_error": state.get("last_error"),
                "next_run_at": next_run.isoformat().replace("+00:00", "Z") if next_run else None,
                "enabled": enabled,
                "can_toggle": True,
                "monitored": True,
            }
        )

    try:
        from bigas.gateway import service as gw
        from bigas.gateway.policy import OWNER

        gateway_paused = gw.is_paused()
        for agent in gw.list_agents():
            if agent.get("kind") == OWNER:
                continue
            raw_interval = agent.get("heartbeat_interval_sec")
            try:
                interval = int(raw_interval) if raw_interval not in (None, "") else 0
            except (TypeError, ValueError):
                interval = 0
            monitored = interval > 0
            last_used = agent.get("last_used_at")
            last_iso = None
            if last_used:
                last_dt = datetime.fromtimestamp(float(last_used), tz=timezone.utc)
                last_iso = last_dt.isoformat().replace("+00:00", "Z")
            suspended = bool(agent.get("suspended")) or bool(agent.get("paused_by_budget"))
            enabled = not suspended and not gateway_paused
            rows.append(
                {
                    "id": agent["id"],
                    "name": agent.get("name") or agent["id"],
                    "type": "external_agent",
                    "role": (agent.get("role") or "").strip() or "Outside agent (gateway)",
                    "schedule": format_interval(interval) if monitored else "Not monitored",
                    "schedule_label": format_interval(interval) if monitored else "Not monitored",
                    "interval_sec": interval if monitored else None,
                    "interval_label": format_interval(interval) if monitored else "Not monitored",
                    "last_run_at": last_iso,
                    "last_status": "active" if last_iso else None,
                    "last_error": None,
                    "next_run_at": None,
                    "enabled": enabled,
                    "can_toggle": False,
                    "monitored": monitored,
                    "last_tool": agent.get("last_tool") or "",
                }
            )
    except Exception:
        logger.warning("Could not list gateway agents for heartbeats", exc_info=True)

    return rows


def _is_stale(last_at: Optional[datetime], interval_sec: int, now: datetime) -> bool:
    if last_at is None or interval_sec <= 0:
        return False
    return (now - last_at).total_seconds() > 2 * interval_sec


def missed_heartbeat_needs(now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    items: List[Dict[str, Any]] = []
    for row in list_heartbeats(now):
        if not row.get("monitored") or not row.get("enabled"):
            continue
        interval = int(row.get("interval_sec") or 0)
        if interval <= 0:
            continue
        last = _parse_iso(row.get("last_run_at"))
        if last is None:
            continue
        if not _is_stale(last, interval, now):
            continue
        name = row.get("name") or row["id"]
        since = row.get("last_run_at") or ""
        label = format_interval(interval)
        detail = (
            f"Last seen {since.replace('T', ' ').replace('Z', ' UTC')}; expected {label.lower()}."
        )
        items.append(
            {
                "id": f"heartbeat:{row['id']}",
                "type": "heartbeat",
                "kind": "heartbeat",
                "label": "Missed heartbeat",
                "title": name,
                "message": detail,
                "entity_id": row["id"],
                "interval_label": label,
                "since": since,
            }
        )
    return items


def toggle_internal_job(job_id: str, enabled: bool) -> Optional[Dict[str, Any]]:
    if job_id not in _JOBS_BY_ID:
        return None
    safe_set_job_enabled(job_id, enabled)
    return {"id": job_id, "enabled": bool(enabled)}
