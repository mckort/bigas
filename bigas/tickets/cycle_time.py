"""Cycle-time stamps: In Progress → PR → merge (Final approval)."""
from __future__ import annotations

from datetime import datetime, timezone
from statistics import mean, median
from typing import Any, Dict, Iterable, List, Optional, Sequence

IN_PROGRESS_STATUSES = frozenset({"In Progress", "In Progress (AI)"})
FINAL_APPROVAL_STATUS = "Final approval (manual)"
RESEARCH_AI_STATUS = "Research and describe (AI)"
DESIGN_AI_STATUS = "Design and plan (AI)"
DESCRIPTION_APPROVAL_STATUS = "Description approval (manual)"
DESIGN_APPROVAL_STATUS = "Design approval (manual)"

# Wall-clock attach at merge often stamps PR open and merge within the same minute.
_COLLAPSED_STAMP_SECONDS = 120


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


def to_iso_utc(value: Optional[str]) -> str:
    """Normalize a GitHub/board timestamp to ISO-8601 UTC, or empty."""
    dt = parse_iso(value)
    if dt is None:
        return ""
    return dt.astimezone(timezone.utc).isoformat()


def hours_between(start: Optional[datetime], end: Optional[datetime]) -> Optional[float]:
    if start is None or end is None or end < start:
        return None
    return (end - start).total_seconds() / 3600.0


def round_hours(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    return round(float(value), 1)


def cycle_stamps_look_collapsed(ticket: Optional[Dict[str, Any]]) -> bool:
    """True when PR and merge stamps still need a GitHub check.

    ``cycle_stamps_verified_at`` means GitHub was already consulted, including a
    PR that really opened and merged within two minutes.
    """
    if not ticket:
        return False
    if str(ticket.get("cycle_stamps_verified_at") or "").strip():
        return False
    created = parse_iso(ticket.get("pr_created_at"))
    merged = parse_iso(ticket.get("pr_merged_at"))
    if merged is not None and created is None:
        return True
    if created is None or merged is None:
        return False
    return abs((merged - created).total_seconds()) < _COLLAPSED_STAMP_SECONDS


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


def _stage_hours(
    ticket: Dict[str, Any],
    *,
    started_key: str,
    finished_key: str,
) -> Optional[float]:
    return round_hours(
        hours_between(parse_iso(ticket.get(started_key)), parse_iso(ticket.get(finished_key)))
    )


def aggregate_cycle_stats(
    tickets: Iterable[Dict[str, Any]],
    *,
    since: datetime,
) -> Dict[str, Any]:
    """Averages for cards whose PR merge / stage finish stamps fall in [since, …]."""
    if since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    to_pr: List[float] = []
    to_merge: List[float] = []
    research: List[float] = []
    design: List[float] = []
    for ticket in tickets:
        if (ticket.get("issue_type") or "") in ("Epic", "Objective"):
            continue
        merged = parse_iso(ticket.get("pr_merged_at"))
        if merged is not None and merged >= since:
            metrics = ticket_cycle_metrics(ticket)
            if metrics["hours_to_merge"] is not None:
                to_merge.append(float(metrics["hours_to_merge"]))
            if metrics["hours_to_pr"] is not None:
                to_pr.append(float(metrics["hours_to_pr"]))
        research_done = parse_iso(ticket.get("research_finished_at"))
        if research_done is not None and research_done >= since:
            hours = _stage_hours(
                ticket,
                started_key="research_started_at",
                finished_key="research_finished_at",
            )
            if hours is not None and hours >= 0:
                research.append(float(hours))
        design_done = parse_iso(ticket.get("design_finished_at"))
        if design_done is not None and design_done >= since:
            hours = _stage_hours(
                ticket,
                started_key="design_started_at",
                finished_key="design_finished_at",
            )
            if hours is not None and hours >= 0:
                design.append(float(hours))
    return {
        "avg_hours_to_pr": _stat(to_pr),
        "median_hours_to_pr": _median(to_pr),
        "avg_hours_to_merge": _stat(to_merge),
        "median_hours_to_merge": _median(to_merge),
        "cycle_sample_count": len(to_merge),
        "cycle_pr_sample_count": len(to_pr),
        "avg_research_hours": _stat(research),
        "research_sample_count": len(research),
        "avg_design_hours": _stat(design),
        "design_sample_count": len(design),
    }
