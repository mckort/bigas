"""Resolve Objective + Key Result context for board cards."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from bigas.okr.context import resolve_project_key
from bigas.okr.model import is_objective, key_result_by_id, normalize_key_results


def list_active_project_krs(
    store: Any,
    project_key: str,
) -> List[Dict[str, str]]:
    """Active Objectives on a project with at least one KR (id + titles for matching)."""
    proj = (project_key or "").strip().upper()
    if not proj:
        return []
    out: List[Dict[str, str]] = []
    for ticket in store.list_tickets_by_project(proj):
        if not is_objective(ticket):
            continue
        if (ticket.get("status") or "").strip() == "Done":
            continue
        krs = normalize_key_results(ticket.get("key_results"))
        if not krs:
            continue
        obj_key = str(ticket.get("key") or "").strip()
        obj_title = str(ticket.get("title") or "").strip()
        for kr in krs:
            kr_id = str(kr.get("id") or "").strip()
            if not kr_id:
                continue
            out.append(
                {
                    "kr_id": kr_id,
                    "kr_title": str(kr.get("title") or "").strip(),
                    "kr_metric": str(kr.get("metric") or "").strip(),
                    "kr_ai_note": str(kr.get("ai_note") or "").strip()[:240],
                    "objective_key": obj_key,
                    "objective_title": obj_title,
                }
            )
    return out


def _objectives_for_project(
    store: Any,
    project_key: str,
    cache: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> List[Dict[str, Any]]:
    """Objectives on a project. ``cache`` avoids repeating the project scan."""
    if cache is not None and project_key in cache:
        return cache[project_key]
    objectives = [
        row
        for row in store.list_tickets_by_project(project_key)
        if is_objective(row)
    ]
    if cache is not None:
        cache[project_key] = objectives
    return objectives


def resolve_kr_link_context(
    store: Any,
    ticket: Dict[str, Any],
    *,
    objectives_by_project: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Optional[Dict[str, str]]:
    kr_id = str(ticket.get("parent_kr_id") or "").strip()
    if not kr_id:
        return None
    project_key = resolve_project_key(ticket)
    if not project_key:
        return None
    for obj in _objectives_for_project(store, project_key, objectives_by_project):
        kr = key_result_by_id(obj.get("key_results") or [], kr_id)
        if not kr:
            continue
        return {
            "objective_key": str(obj.get("key") or "").strip(),
            "objective_title": str(obj.get("title") or "").strip(),
            "kr_id": kr_id,
            "kr_title": str(kr.get("title") or "").strip(),
        }
    return None


def format_okr_context_block(context: Optional[Dict[str, str]]) -> str:
    if not context:
        return ""
    lines = []
    if context.get("objective_title"):
        lines.append(f"Objective: {context['objective_title']}")
    if context.get("kr_title"):
        lines.append(f"Key Result: {context['kr_title']}")
    return "\n".join(lines)


def okr_context_for_issue_key(issue_key: str) -> str:
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    ticket = store.get_ticket_by_key(issue_key)
    if not ticket:
        return ""
    ctx = resolve_kr_link_context(store, ticket)
    return format_okr_context_block(ctx)