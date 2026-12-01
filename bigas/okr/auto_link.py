"""Conservative auto-link from board cards to a Key Result after research."""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional, Protocol

from bigas.features import feature_enabled
from bigas.okr.kr_context import list_active_project_krs
from bigas.okr.research import _extract_json_object

logger = logging.getLogger(__name__)

KR_LINK_SOURCE_AI = "ai"
KR_LINK_SOURCE_MANUAL = "manual"

AUTO_LINK_SYSTEM = """You map a single board task to at most one Key Result (KR) for an OKR cycle.

Rules:
- Link only when the task clearly and directly moves the KR metric or delivers the KR milestone.
- If uncertain, return null for kr_id. A false link is worse than no link.
- Do not pick the "closest" weak match.
- Return JSON only — no markdown fences.

JSON shape:
{
  "kr_id": "<id>" | null,
  "confidence": 0.0,
  "reason": "one short line"
}
"""


class _LlmClient(Protocol):
    def complete(self, messages: List[Dict[str, str]], **kwargs: Any) -> str: ...


def auto_link_threshold() -> float:
    raw = (os.environ.get("OKR_AUTO_LINK_THRESHOLD") or "0.8").strip()
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = 0.8
    return max(0.0, min(1.0, value))


def _ticket_allows_kr_auto_link(ticket: Dict[str, Any]) -> bool:
    """Ticket preconditions only. Ignores ``BIGAS_FEATURES``."""
    if is_manual_kr_link(ticket):
        return False
    kr_id = str(ticket.get("parent_kr_id") or "").strip()
    source = str(ticket.get("kr_link_source") or "").strip().lower()
    if kr_id and source != KR_LINK_SOURCE_AI:
        return False
    if is_objective_ticket(ticket):
        return False
    return True


def should_attempt_kr_auto_link(ticket: Dict[str, Any]) -> bool:
    if not feature_enabled("objectives"):
        return False
    return _ticket_allows_kr_auto_link(ticket)


def is_manual_kr_link(ticket: Dict[str, Any]) -> bool:
    return str(ticket.get("kr_link_source") or "").strip().lower() == KR_LINK_SOURCE_MANUAL


def is_objective_ticket(ticket: Dict[str, Any]) -> bool:
    from bigas.okr.model import is_objective

    return is_objective(ticket)


def parse_kr_match_response(text: str) -> Dict[str, Any]:
    parsed = _extract_json_object(text)
    kr_id = parsed.get("kr_id")
    if kr_id is not None:
        kr_id = str(kr_id).strip()
        if not kr_id or kr_id.lower() in {"null", "none"}:
            kr_id = None
    try:
        confidence = float(parsed.get("confidence", 0))
    except (TypeError, ValueError):
        confidence = 0.0
    reason = str(parsed.get("reason") or "").strip()
    return {"kr_id": kr_id, "confidence": confidence, "reason": reason}


def _candidate_by_id(
    candidates: List[Dict[str, str]], kr_id: str
) -> Optional[Dict[str, str]]:
    wanted = (kr_id or "").strip()
    if not wanted:
        return None
    for row in candidates:
        if row.get("kr_id") == wanted:
            return row
    return None


def build_kr_match_user_prompt(
    *,
    issue_key: str,
    summary: str,
    brief: str,
    research_body: str,
    candidates: List[Dict[str, str]],
) -> str:
    lines = [
        f"Issue: {issue_key}",
        f"Title: {summary}",
        "",
        "Brief:",
        brief or "(empty)",
        "",
        "AI Research (excerpt):",
        (research_body or "")[:3500],
        "",
        "Candidate Key Results:",
    ]
    for row in candidates:
        lines.append(
            f"- id={row.get('kr_id')} | Objective {row.get('objective_key')}: "
            f"{row.get('objective_title')} | KR: {row.get('kr_title')} | "
            f"metric={row.get('kr_metric') or 'n/a'}"
        )
        note = (row.get("kr_ai_note") or "").strip()
        if note:
            lines.append(f"  note: {note[:200]}")
    lines.append("")
    lines.append("Pick at most one kr_id only if clearly relevant; otherwise kr_id null.")
    return "\n".join(lines)


def classify_kr_match(
    llm: _LlmClient,
    *,
    issue_key: str,
    summary: str,
    brief: str,
    research_body: str,
    candidates: List[Dict[str, str]],
) -> Dict[str, Any]:
    if not candidates:
        return {"kr_id": None, "confidence": 0.0, "reason": "", "skipped": True}
    user_prompt = build_kr_match_user_prompt(
        issue_key=issue_key,
        summary=summary,
        brief=brief,
        research_body=research_body,
        candidates=candidates,
    )
    raw = llm.complete(
        messages=[
            {"role": "system", "content": AUTO_LINK_SYSTEM},
            {"role": "user", "content": user_prompt},
        ],
        max_tokens=400,
        temperature=0.1,
    )
    return parse_kr_match_response(raw)


def apply_confident_kr_link(
    match: Dict[str, Any],
    *,
    candidates: List[Dict[str, str]],
    threshold: float,
) -> Optional[Dict[str, str]]:
    kr_id = match.get("kr_id")
    confidence = float(match.get("confidence") or 0)
    reason = str(match.get("reason") or "").strip()
    if not kr_id or confidence < threshold:
        return None
    row = _candidate_by_id(candidates, str(kr_id))
    if not row:
        return None
    return {
        "kr_id": row["kr_id"],
        "kr_title": row.get("kr_title") or "",
        "objective_title": row.get("objective_title") or "",
        "confidence": confidence,
        "reason": reason,
    }


def research_suffix_for_link(link: Dict[str, str]) -> str:
    title = (link.get("kr_title") or "").strip()
    reason = (link.get("reason") or "").strip()
    if not title:
        return ""
    line = f"Linked to KR: {title}"
    if reason:
        line += f" because {reason}"
    return f"\n\n{line}"


def maybe_auto_link_after_research(
    jira: Any,
    *,
    issue_key: str,
    summary: str,
    brief: str,
    research_body: str,
    llm: _LlmClient,
    project_key: str = "",
) -> Dict[str, Any]:
    """
    Try to link an internal board card to a KR. Never raises; skips external Jira.
    Returns {linked, research_suffix, kr_id, ...}.
    """
    from bigas.tickets.jira_adapter import TicketJiraAdapter

    if not isinstance(jira, TicketJiraAdapter):
        return {"skipped": True, "reason": "not_internal_board"}

    ticket = jira._ticket(issue_key)
    if not ticket:
        return {"skipped": True, "reason": "ticket_missing"}

    if not should_attempt_kr_auto_link(ticket):
        return {"skipped": True, "reason": "preconditions"}

    proj = (project_key or "").strip().upper()
    if not proj:
        board = jira._board(ticket)
        proj = str((board or {}).get("project_key") or ticket.get("project_key") or "").upper()

    store = jira._store
    candidates = list_active_project_krs(store, proj)
    if not candidates:
        return {"skipped": True, "reason": "no_active_krs"}

    try:
        match = classify_kr_match(
            llm,
            issue_key=issue_key,
            summary=summary,
            brief=brief,
            research_body=research_body,
            candidates=candidates,
        )
        link = apply_confident_kr_link(
            match,
            candidates=candidates,
            threshold=auto_link_threshold(),
        )
        if not link:
            return {"linked": False, "confidence": match.get("confidence"), "kr_id": None}

        store.update_ticket(
            ticket["ticket_id"],
            parent_kr_id=link["kr_id"],
            kr_link_source=KR_LINK_SOURCE_AI,
        )
        suffix = research_suffix_for_link(link)
        return {
            "linked": True,
            "kr_id": link["kr_id"],
            "kr_title": link.get("kr_title"),
            "confidence": link.get("confidence"),
            "reason": link.get("reason"),
            "research_suffix": suffix,
        }
    except Exception:
        logger.warning("KR auto-link failed for %s", issue_key, exc_info=True)
        return {"skipped": True, "reason": "error"}


def evaluate_fixture_case(case: Dict[str, Any]) -> Dict[str, Any]:
    """Apply threshold and ticket preconditions to a mocked classifier result.

    Ignores ``BIGAS_FEATURES``. Production auto-link still checks the flag
    in ``should_attempt_kr_auto_link``.
    """
    ticket = dict(case.get("ticket") or {})
    candidates = list(case.get("candidates") or [])
    match = dict(case.get("match") or {})
    threshold = float(case.get("threshold") or auto_link_threshold())
    attempt = _ticket_allows_kr_auto_link(ticket) and bool(candidates)
    applied = None
    if attempt:
        applied = apply_confident_kr_link(match, candidates=candidates, threshold=threshold)
    return {
        "id": case.get("id"),
        "attempt": attempt,
        "linked": bool(applied),
        "kr_id": (applied or {}).get("kr_id"),
        "expected_linked": bool(case.get("expected_linked")),
        "pass": bool(applied) == bool(case.get("expected_linked")),
    }