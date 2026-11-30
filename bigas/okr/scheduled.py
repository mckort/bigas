"""Scheduled OKR batch entry points for Cloud Scheduler (BIG-228)."""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from bigas.chat.activity import resolve_chat_target_user_id
from bigas.okr.engine import (
    _phase_for_status,
    pulse_in_progress_objectives,
    run_okr_in_progress,
)
from bigas.okr.model import is_objective, normalize_key_results
from bigas.okr.research import run_okr_research
from bigas.resources.product.jira_automation.description import upsert_research_section
from bigas.tickets.store import get_ticket_store

logger = logging.getLogger(__name__)


def default_weekly_card_cap() -> int:
    raw = (os.environ.get("BIGAS_OKR_WEEKLY_CARD_CAP") or "3").strip()
    try:
        value = int(raw)
        return value if value >= 0 else 3
    except ValueError:
        return 3


def _project_keys_from_body(data: Dict[str, Any]) -> Optional[Tuple[str, ...]]:
    keys = data.get("project_keys") or data.get("project_key")
    if keys is None:
        return None
    if isinstance(keys, str):
        parts = [p.strip().upper() for p in keys.replace(",", " ").split() if p.strip()]
        return tuple(parts) if parts else None
    if isinstance(keys, (list, tuple)):
        parts = [str(p).strip().upper() for p in keys if str(p).strip()]
        return tuple(parts) if parts else None
    return None


def _matches_project(ticket: Dict[str, Any], project_keys: Optional[Sequence[str]]) -> bool:
    if not project_keys:
        return True
    key = (ticket.get("key") or "").split("-", 1)[0].upper()
    allowed: Set[str] = {str(p).strip().upper() for p in project_keys if str(p).strip()}
    return key in allowed


def _resolve_user_id(data: Dict[str, Any]) -> str:
    return str(data.get("user_id") or "").strip() or (resolve_chat_target_user_id() or "")


def _parse_card_cap(data: Dict[str, Any], *, default: Optional[int] = None) -> int:
    val = data.get("card_cap")
    if val is not None:
        if isinstance(val, bool) or not isinstance(val, (int, str)):
            raise ValueError("card_cap must be a non-negative integer")
        try:
            value = int(val)
            if value < 0:
                raise ValueError
            return value
        except (TypeError, ValueError) as exc:
            raise ValueError("card_cap must be a non-negative integer") from exc
    return default if default is not None else default_weekly_card_cap()


def run_weekly_okr_plan_batch(
    *,
    user_id: str,
    card_cap: int,
    project_keys: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Weekly plan only: in-progress Objective loop with a board-wide card cap."""
    if not user_id:
        return {"ok": False, "error": "user_id could not be resolved"}
    results = pulse_in_progress_objectives(
        user_id=user_id,
        project_keys=project_keys,
        card_cap=card_cap,
        create_tasks=True,
    )
    opened = sum(len(r.get("tasks_created") or []) for r in results)
    return {
        "ok": True,
        "cadence": "weekly",
        "handler": "okr_plan",
        "user_id": user_id,
        "card_cap": card_cap,
        "project_keys": list(project_keys) if project_keys else None,
        "objectives_processed": len(results),
        "cards_opened": opened,
        "results": results,
    }


def run_monthly_okr_impact_review_batch(
    *,
    user_id: str,
    project_keys: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Refresh KR currents and briefings for in-progress Objectives; no new cards."""
    if not user_id:
        return {"ok": False, "error": "user_id could not be resolved"}
    store = get_ticket_store()
    results: List[Dict[str, Any]] = []
    for ticket in store.list_tickets_for_user(user_id):
        if not is_objective(ticket):
            continue
        if not _matches_project(ticket, project_keys):
            continue
        if _phase_for_status(ticket.get("status") or "") != "in_progress":
            continue
        try:
            results.append(
                run_okr_in_progress(ticket, create_tasks=False, card_cap=0)
            )
        except Exception:
            logger.exception("Monthly OKR impact review failed for %s", ticket.get("key"))
            results.append(
                {
                    "ok": False,
                    "issue_key": ticket.get("key") or "",
                    "tasks_created": [],
                    "error": "impact review failed",
                }
            )
    return {
        "ok": True,
        "cadence": "monthly",
        "handler": "okr_impact_review",
        "user_id": user_id,
        "project_keys": list(project_keys) if project_keys else None,
        "objectives_reviewed": len(results),
        "results": results,
    }


def run_monthly_okr_research_batch(
    *,
    user_id: str,
    project_keys: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Re-run OKR research for Objectives still in the research column (no weekly card flood)."""
    if not user_id:
        return {"ok": False, "error": "user_id could not be resolved"}
    store = get_ticket_store()
    results: List[Dict[str, Any]] = []
    for ticket in store.list_tickets_for_user(user_id):
        if not is_objective(ticket):
            continue
        if not _matches_project(ticket, project_keys):
            continue
        if _phase_for_status(ticket.get("status") or "") != "research":
            continue
        ticket_id = ticket.get("ticket_id") or ""
        key = ticket.get("key") or ""
        try:
            research = run_okr_research(ticket)
            key_results = normalize_key_results(research.key_results)
            briefing = research.briefing or (
                f"Monthly OKR research refresh for “{ticket.get('title')}”. "
                f"Review proposed Key Results before approving."
            )
            description = upsert_research_section(
                ticket.get("description") or "",
                research_markdown=research.research_markdown,
                brief_fallback=str(ticket.get("title") or key),
            )
            store.update_ticket(
                ticket_id,
                key_results=key_results,
                okr_phase="research",
                okr_briefing=briefing,
                description=description,
            )
            results.append(
                {
                    "ok": True,
                    "handler": "okr_research",
                    "issue_key": key,
                    "key_results": len(key_results),
                    "model": research.model,
                }
            )
        except Exception:
            logger.exception("Monthly OKR research failed for %s", key)
            results.append(
                {
                    "ok": False,
                    "issue_key": key,
                    "error": "research failed",
                }
            )
    return {
        "ok": True,
        "cadence": "monthly",
        "handler": "okr_research",
        "user_id": user_id,
        "project_keys": list(project_keys) if project_keys else None,
        "objectives_processed": len(results),
        "results": results,
    }


def parse_scheduler_body(data: Dict[str, Any]) -> Dict[str, Any]:
    """Shared JSON validation for OKR scheduler routes."""
    if not isinstance(data, dict):
        data = {}
    return data


def parse_project_keys(data: Dict[str, Any]) -> Optional[Tuple[str, ...]]:
    return _project_keys_from_body(data)
