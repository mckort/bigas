"""Up next queue: gate auto-advance and run_up_next orchestration."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence

from bigas.cockpit import MANUAL_STEPS
from bigas.resources.product.jira_automation.config import BIGAS_COMMENT_MARKER
from bigas.tickets.constants import CREATABLE_ISSUE_TYPES
from bigas.tickets.cycle_time import is_final_approval_status

logger = logging.getLogger(__name__)

DEFAULT_PARALLEL_CAP = 3
MAX_PARALLEL_CAP = 10
RESEARCH_STATUS = "Research and describe (AI)"
_TERMINAL_QUEUE_STATUSES = frozenset({"Done", "Final approval (manual)"})
_OPEN_QUESTION_HEADING = re.compile(
    r"(?im)^#{1,3}\s*(open questions?|blocking questions?|needs? human|human input)\s*$"
)
_QUESTION_LINE = re.compile(r"(?m)^\s*[-*]?\s*.+\?\s*$")
# Lines models write when the Open questions section is empty. "None" is four
# characters, so a length check alone treats it as a blocking question.
_PLACEHOLDER_OPEN_QUESTION = re.compile(
    r"^(none|n/a|no(ne)?\s+(open\s+)?questions?|nothing\s+blocking|tbd)\.?$",
    re.IGNORECASE,
)


@dataclass
class GateJudgment:
    advance: bool
    questions: List[str]
    reason: str = ""


def ticket_eligible_for_up_next(ticket: Dict[str, Any]) -> bool:
    """Creatable work items only — skip Epics/Objectives for v1."""
    itype = str(ticket.get("issue_type") or "Task").strip()
    return itype in CREATABLE_ISSUE_TYPES


def list_up_next_tickets(
    *,
    project_key: str,
    store: Any = None,
) -> List[Dict[str, Any]]:
    from bigas.tickets.store import get_ticket_store

    store = store or get_ticket_store()
    key = (project_key or "").strip().upper()
    rows: List[Dict[str, Any]] = []
    for ticket in store.list_tickets_by_project(key):
        if not ticket.get("up_next"):
            continue
        status = str(ticket.get("status") or "").strip()
        if status in _TERMINAL_QUEUE_STATUSES or is_final_approval_status(status):
            continue
        if not ticket_eligible_for_up_next(ticket):
            continue
        rows.append(ticket)
    rows.sort(key=lambda t: (str(t.get("parent_key") or ""), str(t.get("key") or "")))
    return rows


def heuristic_gate_judgment(artifact_text: str) -> GateJudgment:
    """Decide whether Description/Design approval can auto-advance without an LLM."""
    text = (artifact_text or "").strip()
    if not text:
        return GateJudgment(
            advance=True,
            questions=[],
            reason="No artifact text; nothing blocking.",
        )
    lines = text.splitlines()
    section_qs: List[str] = []
    active = False
    for line in lines:
        stripped = line.strip()
        if _OPEN_QUESTION_HEADING.match(stripped):
            active = True
            continue
        if active:
            if stripped.startswith("#"):
                break
            if stripped and not stripped.startswith("```"):
                section_qs.append(stripped.lstrip("-* ").strip())
    section_qs = [
        q
        for q in section_qs
        if len(q) > 3 and not _PLACEHOLDER_OPEN_QUESTION.match(q)
    ][:12]
    if section_qs:
        return GateJudgment(
            advance=False,
            questions=section_qs,
            reason="Open questions need an agent answer or owner decision.",
        )
    # No dedicated section: only treat decision-like question lines as blocking.
    candidates = [
        m.group(0).strip().lstrip("-* ").strip() for m in _QUESTION_LINE.finditer(text)
    ]
    blocking = [
        q
        for q in candidates
        if len(q) > 3
        and re.search(
            r"\b(confirm|decide|choose|which|should we|need(s)? (you|human|manual)|block|approval)\b",
            q,
            re.IGNORECASE,
        )
    ][:12]
    if blocking:
        return GateJudgment(
            advance=False,
            questions=blocking,
            reason="Open questions need an agent answer or owner decision.",
        )
    return GateJudgment(
        advance=True,
        questions=[],
        reason="No blocking open questions.",
    )


def judge_gate(
    *,
    ticket: Dict[str, Any],
    approval_status: str,
    artifact_text: str = "",
) -> GateJudgment:
    """Return whether Up next should auto-approve this manual gate.

    Heuristic only. ``approval_status`` is part of the judge callable contract
    shared with callers and test doubles.
    """
    return heuristic_gate_judgment(artifact_text or str(ticket.get("description") or ""))


def _most_recent_comment_body(ticket: Dict[str, Any]) -> str:
    """Body of the newest comment, or empty when the ticket has none."""
    comments = ticket.get("comments") or []
    if not isinstance(comments, list) or not comments:
        return ""

    def _sort_key(pair: tuple) -> tuple:
        index, comment = pair
        if isinstance(comment, dict):
            stamp = str(comment.get("created_at") or comment.get("created") or "")
        else:
            stamp = ""
        return (stamp, index)

    _, latest = max(enumerate(comments), key=_sort_key)
    if not isinstance(latest, dict):
        return ""
    return str(latest.get("body") or "").lstrip()


def _bounded_parallel_cap(parallel_cap: int) -> int:
    return max(1, min(int(parallel_cap), MAX_PARALLEL_CAP))


def maybe_auto_advance_gate(
    *,
    issue_key: str,
    approval_status: str,
    artifact_text: str = "",
    judge: Optional[Callable[..., GateJudgment]] = None,
    set_status: Optional[Callable[..., Any]] = None,
    add_comment: Optional[Callable[[str, str], Any]] = None,
) -> Dict[str, Any]:
    """If the ticket is Up next, auto-approve Description/Design when safe."""
    from bigas.tickets.store import get_ticket_store

    key = (issue_key or "").strip().upper()
    step = MANUAL_STEPS.get(approval_status)
    if not key or not step or step.get("kind") == "final":
        return {"ok": True, "skipped": True, "reason": "not an auto-advance gate"}

    store = get_ticket_store()
    ticket = store.get_ticket_by_key(key)
    if not ticket or not ticket.get("up_next"):
        return {"ok": True, "skipped": True, "reason": "not up_next"}
    if not ticket_eligible_for_up_next(ticket):
        return {"ok": True, "skipped": True, "reason": "issue type not eligible"}
    current = str(ticket.get("status") or "").strip()
    if current != approval_status:
        return {
            "ok": True,
            "skipped": True,
            "reason": f"status is {current or 'empty'}, expected {approval_status}",
        }

    body = artifact_text or str(ticket.get("description") or "")
    judgment = (judge or judge_gate)(
        ticket=ticket,
        approval_status=approval_status,
        artifact_text=body,
    )

    def _comment(text: str) -> None:
        if add_comment:
            add_comment(key, text)
            return
        from bigas.tickets.jira_adapter import TicketJiraAdapter

        TicketJiraAdapter().add_comment(key, text)

    if not judgment.advance:
        prefix = f"{BIGAS_COMMENT_MARKER} Up next paused at **{approval_status}**"
        if not _most_recent_comment_body(ticket).startswith(prefix):
            lines = "\n".join(f"- {q}" for q in judgment.questions) or "- (unspecified)"
            _comment(
                f"{prefix}: {judgment.reason or 'needs an agent answer or owner decision'}.\n"
                f"Outside agents: answer what you can (comment + resolve), escalate only "
                f"true owner decisions, then advance the card.\n{lines}"
            )
        return {
            "ok": True,
            "skipped": False,
            "advanced": False,
            "issue_key": key,
            "questions": judgment.questions,
            "reason": judgment.reason,
        }

    next_status = step["approve_status"]
    from bigas.gateway.services import IMPLEMENT_COLUMN, ensure_outside_agent_may_enter_implement

    if next_status == IMPLEMENT_COLUMN:
        ensure_outside_agent_may_enter_implement(issue_key=key)
    _comment(
        f"{BIGAS_COMMENT_MARKER} Up next auto-approved **{approval_status}** → "
        f"**{next_status}** ({judgment.reason or 'no blocking questions'})."
    )
    if set_status:
        set_status(key, next_status)
    else:
        from bigas.tickets.service import TicketService

        TicketService().set_status(key, next_status)
    return {
        "ok": True,
        "skipped": False,
        "advanced": True,
        "issue_key": key,
        "moved_to": next_status,
        "reason": judgment.reason,
    }


def _key_sort(ticket: Dict[str, Any]) -> tuple:
    key = str(ticket.get("key") or "")
    parts = key.split("-", 1)
    num = 0
    if len(parts) == 2 and parts[1].isdigit():
        num = int(parts[1])
    return (str(ticket.get("parent_key") or ""), num, key)


def plan_up_next_batches(
    tickets: Sequence[Dict[str, Any]],
    *,
    parallel_cap: int = DEFAULT_PARALLEL_CAP,
) -> Dict[str, Any]:
    """Heuristic parallel/sequential plan: same parent epic runs in key order."""
    todo = [
        t
        for t in tickets
        if str(t.get("status") or "").strip() == "To Do"
    ]
    mid = [
        t
        for t in tickets
        if str(t.get("status") or "").strip() != "To Do"
    ]
    by_parent: Dict[str, List[Dict[str, Any]]] = {}
    for ticket in sorted(todo, key=_key_sort):
        parent = str(ticket.get("parent_key") or "").strip().upper() or "_standalone"
        by_parent.setdefault(parent, []).append(ticket)

    start_now: List[Dict[str, Any]] = []
    blocked: List[Dict[str, Any]] = []
    for parent, group in by_parent.items():
        if parent == "_standalone":
            for ticket in group:
                if len(start_now) < parallel_cap:
                    start_now.append(ticket)
                else:
                    blocked.append({**ticket, "_blocked_reason": "parallel_cap"})
            continue
        # Same epic: start the first To Do only; rest wait for earlier siblings
        # that are still open (To Do or mid-pipeline with same parent).
        open_siblings = [
            t
            for t in tickets
            if str(t.get("parent_key") or "").strip().upper() == parent
            and str(t.get("status") or "").strip() not in _TERMINAL_QUEUE_STATUSES
        ]
        open_siblings.sort(key=_key_sort)
        first_key = str(open_siblings[0].get("key") or "") if open_siblings else ""
        for ticket in group:
            if str(ticket.get("key") or "") == first_key and len(start_now) < parallel_cap:
                start_now.append(ticket)
            elif str(ticket.get("key") or "") == first_key:
                blocked.append({**ticket, "_blocked_reason": "parallel_cap"})
            else:
                blocked.append(
                    {
                        **ticket,
                        "_blocked_reason": f"waits_on:{first_key}",
                    }
                )

    waiting_human = [
        t
        for t in mid
        if str(t.get("status") or "").strip()
        in {
            "Description approval (manual)",
            "Design approval (manual)",
        }
    ]
    in_ai = [
        t
        for t in mid
        if t not in waiting_human
    ]
    return {
        "start_now": start_now,
        "blocked": blocked,
        "waiting_human": waiting_human,
        "in_progress": in_ai,
    }


def run_up_next(
    *,
    project_key: str,
    dry_run: bool = False,
    parallel_cap: int = DEFAULT_PARALLEL_CAP,
    store: Any = None,
    set_status: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Kick Up next To Do tickets into Research (AI)."""
    from bigas.portfolio import normalize_project_key
    from bigas.tickets.store import get_ticket_store

    key = normalize_project_key(project_key) if project_key else ""
    if not key:
        raise ValueError("project_key is required")
    store = store or get_ticket_store()
    tickets = list_up_next_tickets(project_key=key, store=store)
    plan = plan_up_next_batches(tickets, parallel_cap=_bounded_parallel_cap(parallel_cap))

    started: List[str] = []
    advanced: List[str] = []
    still_waiting: List[str] = []
    errors: List[Dict[str, str]] = []
    if not dry_run:
        mover = set_status
        if mover is None:
            from bigas.tickets.service import TicketService

            svc = TicketService()

            def mover(issue_key: str, status: str) -> Any:
                return svc.set_status(issue_key, status)

        for ticket in plan["start_now"]:
            issue = str(ticket.get("key") or "").strip().upper()
            try:
                mover(issue, RESEARCH_STATUS)
                started.append(issue)
            except Exception as exc:
                logger.warning("run_up_next failed to start %s", issue, exc_info=True)
                errors.append({"key": issue, "error": str(exc)})

        for ticket in plan["waiting_human"]:
            issue = str(ticket.get("key") or "").strip().upper()
            status = str(ticket.get("status") or "").strip()
            try:
                gate = maybe_auto_advance_gate(
                    issue_key=issue,
                    approval_status=status,
                    artifact_text=str(ticket.get("description") or ""),
                    set_status=mover,
                )
                if gate.get("advanced"):
                    advanced.append(issue)
                elif not gate.get("skipped"):
                    still_waiting.append(issue)
            except Exception as exc:
                logger.warning("run_up_next gate failed for %s", issue, exc_info=True)
                errors.append({"key": issue, "error": str(exc)})
                still_waiting.append(issue)

    def _keys(rows: Sequence[Dict[str, Any]]) -> List[str]:
        return [str(t.get("key") or "").strip().upper() for t in rows if t.get("key")]

    started_keys = started if not dry_run else _keys(plan["start_now"])
    blocked_rows = [
        {
            "key": str(t.get("key") or "").strip().upper(),
            "reason": str(t.get("_blocked_reason") or "blocked"),
        }
        for t in plan["blocked"]
    ]
    waiting = still_waiting if not dry_run else _keys(plan["waiting_human"])
    summary_parts = [
        f"{'Would start' if dry_run else 'Started'} {len(started_keys)}: "
        + (", ".join(started_keys) or "none"),
    ]
    if advanced:
        summary_parts.append("Auto-advanced gates: " + ", ".join(advanced))
    if blocked_rows:
        summary_parts.append(
            "Blocked "
            + ", ".join(f"{row['key']} ({row['reason']})" for row in blocked_rows)
        )
    if waiting:
        summary_parts.append("Waiting on human: " + ", ".join(waiting))
    mid = _keys(plan["in_progress"])
    if mid:
        summary_parts.append("Already in pipeline: " + ", ".join(mid))
    if errors:
        summary_parts.append(
            "Errors: " + ", ".join(f"{e['key']}: {e['error']}" for e in errors)
        )
    if not tickets:
        summary_parts = [f"No Up next tickets for {key}."]

    return {
        "ok": True,
        "project_key": key,
        "dry_run": bool(dry_run),
        "summary": " ".join(summary_parts),
        "started": started_keys,
        "advanced": advanced,
        "blocked": blocked_rows,
        "waiting_human": waiting,
        "in_progress": mid,
        "errors": errors,
        "count": len(tickets),
    }
