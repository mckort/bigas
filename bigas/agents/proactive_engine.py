"""Shim: Epic goal evaluation lives in ``bigas.okr.epic`` (BIG-227)."""

from __future__ import annotations

from typing import Sequence

from bigas.okr.epic import (
    EpicGoalEngine,
    EpicGoalEngineError,
    ProactiveGoalEngine,
    ProactiveGoalEngineError,
    chief_discord_webhook_url,
    evaluate_goals,
    fetch_marketing_snapshot,
    fetch_merged_pull_requests,
    issue_is_epic,
    parse_goal_llm_json,
    run_evaluation_loop,
)
from bigas.okr.phases import (
    GOAL_PHASE_IN_PROGRESS,
    GOAL_PHASE_PLAN,
    GOAL_PHASE_RESEARCH,
    default_goal_timeframe_days,
    goal_epic_statuses,
    goal_phase_for_status,
    in_progress_status_clause,
    in_progress_task_statuses,
)
from bigas.okr.plan import is_duplicate_work


def _parse_llm_json(text: str):
    return parse_goal_llm_json(text)


def _is_duplicate_task(summary: str, open_issues: Sequence[dict]) -> bool:
    titles = {
        (i.get("summary") or "").strip()
        for i in open_issues
        if (i.get("summary") or "").strip()
    }
    return is_duplicate_work(summary, titles)


__all__ = [
    "GOAL_PHASE_IN_PROGRESS",
    "GOAL_PHASE_PLAN",
    "GOAL_PHASE_RESEARCH",
    "EpicGoalEngine",
    "EpicGoalEngineError",
    "ProactiveGoalEngine",
    "ProactiveGoalEngineError",
    "_is_duplicate_task",
    "_parse_llm_json",
    "chief_discord_webhook_url",
    "default_goal_timeframe_days",
    "evaluate_goals",
    "fetch_marketing_snapshot",
    "fetch_merged_pull_requests",
    "goal_epic_statuses",
    "goal_phase_for_status",
    "in_progress_status_clause",
    "in_progress_task_statuses",
    "issue_is_epic",
    "run_evaluation_loop",
]
