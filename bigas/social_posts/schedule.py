"""Compute scheduled publish times for a catalog series."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence


def _parse_dt(value: str) -> Optional[datetime]:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def next_slot(
    start: datetime,
    *,
    weekdays_only: bool,
    hour_utc: int,
    minute: int = 0,
) -> datetime:
    """First slot at or after ``start`` matching cadence."""
    current = start.astimezone(timezone.utc)
    candidate = current.replace(hour=hour_utc, minute=minute, second=0, microsecond=0)
    if candidate < current:
        candidate += timedelta(days=1)
    while weekdays_only and candidate.weekday() >= 5:
        candidate += timedelta(days=1)
        candidate = candidate.replace(hour=hour_utc, minute=minute, second=0, microsecond=0)
    return candidate


def assign_series_schedule(
    count: int,
    *,
    cadence: Dict[str, Any],
    start_after: Optional[datetime] = None,
) -> List[str]:
    if count <= 0:
        return []
    now = start_after or datetime.now(timezone.utc)
    weekdays_only = bool(cadence.get("weekdays_only", True))
    hour = int(cadence.get("post_hour_utc", 14))
    gap_min = int(cadence.get("minutes_between_posts", 0))
    slot = next_slot(now, weekdays_only=weekdays_only, hour_utc=hour)
    out: List[str] = []
    for _ in range(count):
        out.append(slot.isoformat())
        if gap_min > 0:
            slot = slot + timedelta(minutes=gap_min)
        else:
            slot = next_slot(
                slot + timedelta(days=1),
                weekdays_only=weekdays_only,
                hour_utc=hour,
            )
    return out


def due_posts(
    posts: Sequence[Dict[str, Any]],
    *,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    current = now or datetime.now(timezone.utc)
    ready: List[Dict[str, Any]] = []
    for row in posts:
        if str(row.get("status") or "") != "scheduled":
            continue
        when = _parse_dt(str(row.get("scheduled_at") or ""))
        if when is not None and when <= current:
            ready.append(row)
    ready.sort(key=lambda r: (r.get("scheduled_at") or "", r.get("sort_order") or 0))
    return ready
