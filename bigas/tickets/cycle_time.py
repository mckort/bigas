"""Cycle-time stamps: In Progress → PR → merge (Final approval)."""
from __future__ import annotations

from datetime import datetime, timezone
from statistics import mean, median
from typing import Any, Dict, Iterable, List, Optional, Sequence

IN_PROGRESS_STATUSES = frozenset({"In Progress", "In Progress (AI)"})
FINAL_APPROVAL_STATUS = "Final approval (manual)"


def is_in_progress_status(status: Optional[str]) -> bool:
    return (status or "").strip() in IN_PROGRESS_STATUSES


def is_final_approval_status(status: Optional[str]) -> bool:
    return (status or "").strip() == FINAL_APPROVAL_STATUS


def parse_iso(value: Optional[str]) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def hours_between(start: Optional[datetime], end: Optional[datetime]) -> Optional[float]:
    if start is None or end is None or end < start:
        return None
    return (end - start).total_seconds() / 3600.0


def round_hours(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    return round(float(value), 1)


def ticket_cycle_metrics(ticket: Dict[str, Any]) -> Dict[str, Any]:
    """Derived hours for one card. Missing stamps → null hours."""
    in_progress_at = str(ticket.get("in_progress_at") or "").strip()
    pr_created_at = str(ticket.get("pr_created_at") or "").strip()
    pr_merged_at = str(ticket.get("pr_merged_at") or "").strip()
    started = parse_iso(in_progress_at)
    pr_at = parse_iso(pr_created_at)
    merged = parse_iso(pr_merged_at)
    return {
        "in_progress_at": in_progress_at,
        "pr_created_at": pr_created_at,
        "pr_merged_at": pr_merged_at,
        "hours_to_pr": round_hours(hours_between(started, pr_at)),
        "hours_to_merge": round_hours(hours_between(started, merged)),
    }


def _stat(values: Sequence[float]) -> Optional[float]:
    if not values:
        return None
    return round_hours(float(mean(values)))


def _median(values: Sequence[float]) -> Optional[float]:
    if not values:
        return None
    return round_hours(float(median(values)))


def aggregate_cycle_stats(
    tickets: Iterable[Dict[str, Any]],
    *,
    since: datetime,
) -> Dict[str, Any]:
    """Averages for cards whose PR merge stamp falls in [since, …]."""
    if since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    to_pr: List[float] = []
    to_merge: List[float] = []
    for ticket in tickets:
        if (ticket.get("issue_type") or "") in ("Epic", "Objective"):
            continue
        merged = parse_iso(ticket.get("pr_merged_at"))
        if merged is None or merged < since:
            continue
        metrics = ticket_cycle_metrics(ticket)
        if metrics["hours_to_merge"] is not None:
            to_merge.append(float(metrics["hours_to_merge"]))
        if metrics["hours_to_pr"] is not None:
            to_pr.append(float(metrics["hours_to_pr"]))
    return {
        "avg_hours_to_pr": _stat(to_pr),
        "median_hours_to_pr": _median(to_pr),
        "avg_hours_to_merge": _stat(to_merge),
        "median_hours_to_merge": _median(to_merge),
        "cycle_sample_count": len(to_merge),
        "cycle_pr_sample_count": len(to_pr),
    }
