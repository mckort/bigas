"""Board status names → OKR / Epic goal phases (research, plan, in_progress)."""

from __future__ import annotations

import os
from typing import Optional, Tuple

GOAL_PHASE_RESEARCH = "research"
GOAL_PHASE_PLAN = "plan"
GOAL_PHASE_IN_PROGRESS = "in_progress"

DEFAULT_GOAL_STATUSES = (
    "Research",
    "Plan",
    "In Progress",
    "Research and describe (AI)",
    "Design and plan (AI)",
    "In Progress (AI)",
)
DEFAULT_IN_PROGRESS_TASK_STATUSES = ("In Progress", "In Progress (AI)")
_EXPLICIT_STATUS_PHASES = {
    "research": GOAL_PHASE_RESEARCH,
    "research and describe (ai)": GOAL_PHASE_RESEARCH,
    "plan": GOAL_PHASE_PLAN,
    "design and plan (ai)": GOAL_PHASE_PLAN,
    "in progress": GOAL_PHASE_IN_PROGRESS,
    "in progress (ai)": GOAL_PHASE_IN_PROGRESS,
}


def goal_epic_statuses() -> Tuple[str, ...]:
    raw = (os.environ.get("BIGAS_GOAL_EPIC_STATUSES") or "").strip()
    if not raw:
        return DEFAULT_GOAL_STATUSES
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    return tuple(parts) if parts else DEFAULT_GOAL_STATUSES


def goal_phase_for_status(status: str) -> Optional[str]:
    """Map a Jira status name to research / plan / in_progress."""
    key = (status or "").strip().lower()
    if not key:
        return None
    if key in _EXPLICIT_STATUS_PHASES:
        return _EXPLICIT_STATUS_PHASES[key]
    if "research" in key:
        return GOAL_PHASE_RESEARCH
    if "plan" in key or "design" in key:
        return GOAL_PHASE_PLAN
    if "in progress" in key:
        return GOAL_PHASE_IN_PROGRESS
    return None


def in_progress_task_statuses() -> Tuple[str, ...]:
    raw = (os.environ.get("BIGAS_GOAL_IN_PROGRESS_TASK_STATUSES") or "").strip()
    if not raw:
        return DEFAULT_IN_PROGRESS_TASK_STATUSES
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    return tuple(parts) if parts else DEFAULT_IN_PROGRESS_TASK_STATUSES


def default_goal_timeframe_days() -> int:
    """Default lookback when Jira drag-triggered evaluation has no scheduler body."""
    raw = (os.environ.get("BIGAS_GOAL_DEFAULT_TIMEFRAME_DAYS") or "7").strip()
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 7
    return max(1, min(365, value))


def in_progress_status_clause() -> str:
    quoted = ", ".join(f'"{s}"' for s in in_progress_task_statuses())
    return f"AND status in ({quoted})"
