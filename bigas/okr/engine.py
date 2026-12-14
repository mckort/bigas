"""OKR pipeline: research → description approval → plan → in progress."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence, Set

from bigas.okr.model import (
    annotate_key_result,
    cycle_end_for,
    expected_progress,
    is_objective,
    normalize_key_results,
    objective_progress,
    promote_objective_type,
)
from bigas.okr.plan import (
    _normalize_plan_tasks,
    apply_current_updates,
    format_next_step_line,
    heuristic_okr_currents,
    is_duplicate_work,
    is_mechanical_okr_task,
    is_open_task,
    linked_work_titles,
    run_okr_plan,
)
from bigas.okr.research import run_okr_research
from bigas.resources.product.jira_automation.config import BIGAS_COMMENT_MARKER
from bigas.resources.product.jira_automation.description import (
    upsert_plan_section,
    upsert_research_section,
)
from bigas.tickets.labels import resolve_ticket_labels

logger = logging.getLogger(__name__)

DESCRIPTION_APPROVAL_STATUS = "Description approval (manual)"
DESIGN_APPROVAL_STATUS = "Design approval (manual)"


def _phase_for_status(status: str) -> Optional[str]:
    from bigas.okr.phases import goal_phase_for_status

    return goal_phase_for_status(status)


def okr_evaluate_block_reason(ticket: Dict[str, Any]) -> Optional[str]:
    """Why on-demand Evaluate must not run. None when the Objective is in progress with KRs."""
    status = str((ticket or {}).get("status") or "").strip()
    if _phase_for_status(status) != "in_progress":
        shown = status or "unset"
        return f"Evaluate only runs on In Progress Objectives (current status: {shown})."
    if not normalize_key_results((ticket or {}).get("key_results")):
        return "Evaluate needs at least one Key Result."
    return None


def _evaluate_failure(key: str, error: str, *, model: str = "") -> Dict[str, Any]:
    return {
        "ok": False,
        "error": error,
        "handler": "okr_evaluate",
        "issue_key": key,
        "phase": "",
        "started": [],
        "tasks_created": [],
        "next_steps": [],
        "briefing": "",
        "model": model,
    }


def _comment(store, ticket_id: str, body: str) -> None:
    store.add_comment(ticket_id, f"{BIGAS_COMMENT_MARKER} {body}", author_name="Bigas")


def propose_key_results(ticket: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Propose KRs from live brand evidence + LLM. Never returns SaaS template KRs."""
    return run_okr_research(ticket).key_results


def _format_kr_comment(key_results: List[Dict[str, Any]], *, heading: str) -> str:
    lines = [heading, ""]
    for i, kr in enumerate(key_results, start=1):
        measurable = "measurable" if kr.get("measurable") else "not measurable yet"
        source = kr.get("source") or "unknown"
        lines.append(
            f"{i}. **{kr['title']}** ({measurable}, source: `{source}`)"
        )
        if kr.get("measurable"):
            lines.append(
                f"   Baseline {kr.get('baseline')} → target {kr.get('target')} {kr.get('unit') or ''}".rstrip()
            )
        if kr.get("measurement_gap"):
            lines.append(f"   Gap: {kr['measurement_gap']}")
        if kr.get("ai_note"):
            lines.append(f"   {kr['ai_note']}")
    lines.append("")
    lines.append("KRs are scored independently. Objective % is only a hint — a red KR still fails the objective.")
    return "\n".join(lines)


def _retire_mechanical_children(store, children: List[Dict[str, Any]], key_results: List[Dict[str, Any]]) -> List[str]:
    """Close KR-clone and analytics-wiring tickets left by the old plan step."""
    closed: List[str] = []
    for child in children:
        if not is_open_task(child) or not is_mechanical_okr_task(child, key_results):
            continue
        ticket_id = child.get("ticket_id") or ""
        if not ticket_id:
            continue
        store.update_ticket(ticket_id, status="Done")
        _comment(
            store,
            ticket_id,
            "Closed: this was a Key Result copy or a GA4/wiring ticket. "
            "Design and plan now reads live status itself and opens real work items instead.",
        )
        closed.append(str(child.get("key") or ticket_id))
    return closed


def _merge_off_pace_stamps(
    key_results: Sequence[Dict[str, Any]],
    stamped: Sequence[Any],
) -> List[Dict[str, Any]]:
    """Copy only dedup stamps onto the existing KR rows.

    Off-pace evaluation runs on annotated copies. Replacing the saved rows
    with a fresh normalization of those copies drops fields that are not
    part of the KR model.
    """
    by_id: Dict[str, Dict[str, Any]] = {}
    for item in stamped or []:
        if not isinstance(item, dict):
            continue
        kr_id = str(item.get("id") or "").strip()
        if kr_id:
            by_id[kr_id] = item
    merged: List[Dict[str, Any]] = []
    for kr in key_results:
        stamp = by_id.get(str(kr.get("id") or "").strip())
        if stamp is None:
            merged.append(kr)
            continue
        out = dict(kr)
        if "last_off_pace_alert_at" in stamp:
            out["last_off_pace_alert_at"] = stamp.get("last_off_pace_alert_at") or ""
        if "last_off_pace_projected" in stamp:
            projected = stamp.get("last_off_pace_projected")
            if projected is not None and projected != "":
                out["last_off_pace_projected"] = projected
        merged.append(out)
    return merged


def run_okr_in_progress(
    ticket: Dict[str, Any],
    *,
    create_tasks: bool = True,
    card_cap: Optional[int] = None,
    llm_feature: str = "okr_plan",
) -> Dict[str, Any]:
    """Refresh KR currents and optionally open To Do for gaps. Never moves the Objective."""
    from bigas.okr.context import gather_okr_evidence
    from bigas.okr.loop import llm_supports_tools, run_goal_loop, snapshot_from_okr
    from bigas.tickets.service import TicketService
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    ticket_id = ticket.get("ticket_id") or ""
    key = ticket.get("key") or ""
    feature = (llm_feature or "okr_plan").strip() or "okr_plan"
    is_evaluate = feature == "okr_evaluate"
    if is_evaluate:
        blocked = okr_evaluate_block_reason(ticket)
        if blocked:
            return _evaluate_failure(key, blocked)
    key_results = normalize_key_results(ticket.get("key_results"))
    children = store.list_tickets_for_parent(key)
    linked = [t for t in children if not is_mechanical_okr_task(t, key_results)]
    from bigas.okr.wip import max_open_cards_from_env, open_work_items

    objective_wip_cap = max_open_cards_from_env()
    objective_open = open_work_items(linked, key_results)
    objective_slots = max(0, objective_wip_cap - len(objective_open))
    wip_at_cap = objective_slots <= 0
    evidence: Dict[str, str] = {}
    heuristic_updates: List[Dict[str, Any]] = []
    ai_updates: List[Dict[str, Any]] = []
    try:
        evidence = gather_okr_evidence(ticket)
        heuristic_updates = heuristic_okr_currents(key_results, evidence)
    except Exception:
        logger.warning("OKR pulse could not refresh KR currents for %s", key, exc_info=True)
    try:
        from bigas.okr.ai_estimate import estimate_ai_kr_currents

        ai_updates = estimate_ai_kr_currents(
            ticket,
            key_results,
            evidence,
            children,
        )
    except Exception:
        logger.warning("OKR pulse could not AI-estimate KR currents for %s", key, exc_info=True)
    refresh_updates = heuristic_updates + ai_updates
    created: List[Dict[str, str]] = []
    next_steps: List[Dict[str, Any]] = []
    extra_briefing = ""
    expected = expected_progress(
        created_at=ticket.get("created_at"),
        cycle_end=cycle_end_for(ticket.get("okr_cycle") or "", created_at=ticket.get("created_at")),
    )
    pre_annotated = [
        annotate_key_result(
            kr,
            expected=expected,
            child_tickets=[c for c in children if (c.get("parent_kr_id") or "") == kr.get("id")],
        )
        for kr in apply_current_updates([dict(kr) for kr in key_results], refresh_updates)
    ]
    at_risk_krs = [
        {
            "id": kr.get("id"),
            "title": kr.get("title"),
            "health": kr.get("health"),
        }
        for kr in pre_annotated
        if kr.get("health") in {"at_risk", "off_track", "unmeasured"}
    ]
    scoreboard = {"at_risk_krs": at_risk_krs}
    model_name = ""
    try:
        from bigas.llm.factory import get_llm_client

        client, model_name = get_llm_client(feature=feature)
        if llm_supports_tools(client):
            snapshot_krs = apply_current_updates(
                [dict(kr) for kr in key_results],
                refresh_updates,
            )
            from bigas.llm.limits import uses_gemini_thinking_level

            loop_kwargs: Dict[str, Any] = {"model": model_name}
            if is_evaluate:
                loop_kwargs["raise_llm_errors"] = True
                if uses_gemini_thinking_level(model_name):
                    loop_kwargs["thinking_level"] = "HIGH"
            looped = run_goal_loop(
                client,
                snapshot=snapshot_from_okr(
                    ticket,
                    phase="in_progress",
                    evidence=evidence,
                    open_work=linked,
                    key_results=snapshot_krs,
                    scoreboard=scoreboard,
                ),
                **loop_kwargs,
            )
            key_results = apply_current_updates(
                key_results,
                refresh_updates + list(looped.current_updates),
            )
            existing_titles = linked_work_titles(linked, key_results)
            service = TicketService()
            for spec in _normalize_plan_tasks(
                looped.tasks,
                key_results=key_results,
                existing_titles=existing_titles,
                evidence=evidence,
            ):
                title = (spec.get("title") or "").strip()
                action = title
                step: Dict[str, Any] = {
                    "kr_id": spec.get("kr_id") or "",
                    "action": action,
                    "ai_doable": bool(spec.get("ai_doable")),
                }
                existing_key = (spec.get("existing_key") or "").strip().upper()
                if existing_key:
                    step["existing_key"] = existing_key
                    next_steps.append(step)
                    continue
                if not title:
                    continue
                if not create_tasks:
                    next_steps.append(step)
                    continue
                if wip_at_cap:
                    next_steps.append({**step, "skipped": "objective_wip_cap"})
                    continue
                if card_cap is not None and len(created) >= card_cap:
                    next_steps.append({**step, "skipped": "card_cap"})
                    continue
                if len(created) >= objective_slots:
                    next_steps.append({**step, "skipped": "objective_wip_cap"})
                    continue
                labels = ["okr"]
                if spec.get("ai_doable"):
                    labels.append("ai-doable")
                child = service.create_ticket(
                    ticket.get("board_id"),
                    user_id=None,
                    title=title,
                    description=spec.get("description") or "",
                    status="To Do",
                    issue_type="Task",
                    labels=labels,
                    parent_key=key,
                    parent_kr_id=spec.get("kr_id"),
                )
                child_key = child.get("key") or ""
                created.append({"key": child_key, "kr_id": spec.get("kr_id") or ""})
                step["ticket_key"] = child_key
                next_steps.append(step)
                existing_titles.add(title)
            extra_briefing = looped.briefing or ""
        else:
            key_results = apply_current_updates(key_results, refresh_updates)
    except Exception as exc:
        logger.warning("OKR in-progress goal loop failed for %s", key, exc_info=True)
        if is_evaluate:
            return _evaluate_failure(
                key,
                str(exc) or "OKR evaluate failed",
                model=model_name,
            )
        extra_briefing = ""
        key_results = apply_current_updates(key_results, refresh_updates)
    expected = expected_progress(
        created_at=ticket.get("created_at"),
        cycle_end=cycle_end_for(ticket.get("okr_cycle") or "", created_at=ticket.get("created_at")),
    )
    annotated = [
        annotate_key_result(
            kr,
            expected=expected,
            child_tickets=[c for c in children if (c.get("parent_kr_id") or "") == kr.get("id")],
        )
        for kr in key_results
    ]
    risks = [kr for kr in annotated if kr.get("health") in {"at_risk", "off_track", "unmeasured"}]
    activity = [kr for kr in annotated if kr.get("activity_without_outcome")]
    briefing_bits = [
        (f"Evaluate for {key}." if is_evaluate else f"Weekly pulse for {key}."),
        f"{len(annotated) - len(risks)}/{len(annotated) or 1} KRs on track vs expected {round(expected * 100)}% of cycle.",
        "No In Progress cards were started — a human moves work from To Do.",
    ]
    if wip_at_cap and objective_open:
        briefing_bits.append(
            f"Finish these first: {len(objective_open)} open card(s) (WIP cap {objective_wip_cap}). "
            + ", ".join(str(c.get("key") or "?") for c in objective_open[:6])
            + ("…" if len(objective_open) > 6 else "")
            + "."
        )
    if next_steps:
        briefing_bits.append(
            "Next steps: "
            + "; ".join(
                format_next_step_line(objective_key=key, step=step)
                for step in next_steps
                if format_next_step_line(objective_key=key, step=step)
            )
            + "."
        )
    elif created:
        briefing_bits.append(
            "Opened To Do: " + ", ".join(item["key"] for item in created if item["key"]) + "."
        )
    if extra_briefing:
        briefing_bits.append(extra_briefing)
    if risks:
        briefing_bits.append(
            "Watch: " + "; ".join(f"{kr['title']} ({kr['health']})" for kr in risks[:3])
        )
    if activity:
        briefing_bits.append(
            "Activity without outcome on: "
            + ", ".join(kr["title"] for kr in activity[:2])
            + ". Stop opening tasks; change the work."
        )
    off_pace_payload: Dict[str, Any] = {"alerts": [], "dispatched": []}
    try:
        from bigas.okr.alerts import process_off_pace_alerts

        off_pace_payload = process_off_pace_alerts(
            ticket,
            annotated,
            store=store,
            children=children,
        )
        stamped = off_pace_payload.get("key_results")
        if isinstance(stamped, list) and stamped:
            key_results = _merge_off_pace_stamps(key_results, stamped)
    except Exception:
        logger.warning("OKR off-pace alert failed for %s", key, exc_info=True)
    briefing = " ".join(briefing_bits)
    if ticket_id:
        store.update_ticket(
            ticket_id,
            key_results=key_results,
            okr_phase="in_progress",
            okr_briefing=briefing,
            okr_next_steps=next_steps,
        )
        comment_heading = "**OKR evaluate**" if is_evaluate else "**OKR weekly pulse**"
        _comment(store, ticket_id, f"{comment_heading}\n\n{briefing}")
    return {
        "ok": True,
        "handler": "okr_evaluate" if is_evaluate else "okr_in_progress",
        "issue_key": key,
        "phase": "in_progress",
        "started": [],
        "tasks_created": created,
        "next_steps": next_steps,
        "progress": objective_progress(key_results),
        "briefing": briefing,
        "model": model_name,
        "off_pace_alerts": off_pace_payload.get("alerts") or [],
        "off_pace_dispatched": off_pace_payload.get("dispatched") or [],
    }


def pulse_in_progress_objectives(
    *,
    user_id: str,
    project_keys: Optional[Sequence[str]] = None,
    card_cap: Optional[int] = None,
    create_tasks: bool = True,
) -> List[Dict[str, Any]]:
    """Run the in-progress OKR loop for every Objective still in In Progress."""
    from bigas.tickets.store import get_ticket_store

    allowed: Optional[Set[str]] = None
    if project_keys:
        allowed = {str(p).strip().upper() for p in project_keys if str(p).strip()}

    store = get_ticket_store()
    results: List[Dict[str, Any]] = []
    opened_total = 0
    for ticket in store.list_tickets_for_user(user_id):
        if not is_objective(ticket):
            continue
        if allowed is not None:
            prefix = (ticket.get("key") or "").split("-", 1)[0].upper()
            if prefix not in allowed:
                continue
        if _phase_for_status(ticket.get("status") or "") != "in_progress":
            continue
        if card_cap is not None and opened_total >= card_cap:
            results.append(
                {
                    "ok": True,
                    "skipped": True,
                    "issue_key": ticket.get("key") or "",
                    "reason": "card_cap_reached",
                    "tasks_created": [],
                }
            )
            continue
        remaining: Optional[int] = None
        if card_cap is not None:
            remaining = max(0, card_cap - opened_total)
        try:
            result = run_okr_in_progress(
                ticket,
                create_tasks=create_tasks,
                card_cap=remaining if create_tasks else 0,
            )
            results.append(result)
            opened_total += len(result.get("tasks_created") or [])
        except Exception:
            logger.exception("Weekly OKR loop failed for %s", ticket.get("key"))
            results.append(
                {
                    "ok": False,
                    "issue_key": ticket.get("key") or "",
                    "tasks_created": [],
                    "error": "loop failed",
                }
            )
    return results


def handle_objective_status_change(
    ticket: Dict[str, Any],
    *,
    to_status: str,
    from_status: str = "",
) -> Dict[str, Any]:
    """Run the OKR prototype pipeline. Does not launch Cursor implement agents."""
    from bigas.tickets.store import get_ticket_store

    if not is_objective(ticket):
        return {"ok": True, "skipped": True, "reason": "not an objective"}

    phase = _phase_for_status(to_status)
    if not phase:
        return {"ok": True, "skipped": True, "reason": "no okr phase for status"}

    store = get_ticket_store()
    ticket_id = ticket.get("ticket_id") or ""
    key = ticket.get("key") or ""
    logger.info("OKR pipeline %s %s → %s (%s)", key, from_status, to_status, phase)

    if phase == "research":
        from bigas.resources.product.jira_automation.config import JiraAutomationConfig

        research = run_okr_research(ticket)
        key_results = research.key_results
        approval = (
            JiraAutomationConfig.from_env().status_description_approval
            or DESCRIPTION_APPROVAL_STATUS
        )
        briefing = research.briefing or (
            f"Proposed {len(key_results)} Key Results for “{ticket.get('title')}”. "
            f"{sum(1 for kr in key_results if not kr.get('measurable'))} KR(s) still need instrumentation. "
            f"Review in {approval}. If you keep these KRs, drag to Design and plan "
            f"to open concrete work toward each KR (status is read from GA4 there, not as tickets)."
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
            status=approval,
            issue_type=promote_objective_type(ticket.get("issue_type") or "", resolve_ticket_labels(ticket)),
        )
        _comment(
            store,
            ticket_id,
            _format_kr_comment(
                key_results,
                heading=(
                    f"**OKR research** for {key}: proposed Key Results "
                    f"(not committed yet; model={research.model or 'n/a'}). "
                    f"Moved to {approval} for review."
                ),
            ),
        )
        return {
            "ok": True,
            "handler": "okr_research",
            "issue_key": key,
            "phase": phase,
            "key_results": len(key_results),
            "moved_to": approval,
            "summary": ticket.get("title") or key,
            "model": research.model,
            "used_llm": research.used_llm,
        }

    if phase == "plan":
        from bigas.resources.product.jira_automation.config import JiraAutomationConfig
        from bigas.tickets.service import TicketService

        key_results = normalize_key_results(ticket.get("key_results")) or propose_key_results(ticket)
        for kr in key_results:
            kr["status"] = "committed"
        existing = store.list_tickets_for_parent(key)
        closed = _retire_mechanical_children(store, existing, key_results)
        linked = [
            t
            for t in store.list_tickets_for_parent(key)
            if not is_mechanical_okr_task(t, key_results)
        ]
        planned = run_okr_plan(ticket, key_results=key_results, existing_tasks=linked)
        key_results = apply_current_updates(key_results, planned.current_updates)
        created: List[Dict[str, str]] = []
        existing_titles = linked_work_titles(linked, key_results)
        from bigas.okr.wip import max_open_cards_from_env, open_work_items

        wip_cap = max_open_cards_from_env()
        slots_left = max(0, wip_cap - len(open_work_items(linked, key_results)))
        service = TicketService()
        for spec in planned.tasks:
            if len(created) >= slots_left:
                break
            title = (spec.get("title") or "").strip()
            if not title or is_duplicate_work(title, existing_titles):
                continue
            labels = ["okr"]
            if spec.get("ai_doable"):
                labels.append("ai-doable")
            child = service.create_ticket(
                ticket.get("board_id"),
                user_id=None,
                title=title,
                description=spec.get("description") or "",
                status="To Do",
                issue_type="Task",
                labels=labels,
                parent_key=key,
                parent_kr_id=spec.get("kr_id"),
            )
            created.append({"key": child.get("key") or "", "kr_id": spec.get("kr_id") or ""})
            existing_titles.add(title.lower())
        approval = (
            JiraAutomationConfig.from_env().status_design_approval or DESIGN_APPROVAL_STATUS
        )
        created_txt = ", ".join(item["key"] for item in created if item["key"]) or "none"
        closed_txt = ", ".join(closed) if closed else "none"
        if planned.at_cap:
            briefing = planned.briefing
            description = upsert_plan_section(
                ticket.get("description") or "",
                plan_markdown=planned.plan_markdown,
                brief_fallback=str(ticket.get("title") or key),
            )
            store.update_ticket(
                ticket_id,
                key_results=key_results,
                okr_phase="plan",
                okr_briefing=briefing,
                description=description,
                status=approval,
            )
            _comment(
                store,
                ticket_id,
                f"**OKR plan** for {key}: WIP cap reached ({planned.open_card_count}/{planned.cap} open). "
                f"No new work items (closed mechanical tickets: {closed_txt}). "
                "Finish or close open cards, then retry Design and plan.",
            )
            return {
                "ok": True,
                "handler": "okr_plan",
                "issue_key": key,
                "phase": phase,
                "tasks_created": [],
                "mechanical_closed": closed,
                "at_cap": True,
                "moved_to": approval,
                "open_card_count": planned.open_card_count,
                "cap": planned.cap,
                "summary": ticket.get("title") or key,
                "model": planned.model,
                "used_llm": planned.used_llm,
            }

        if created:
            briefing = planned.briefing or (
                f"Committed {len(key_results)} Key Results and opened {len(created)} work items. "
                f"Review in {approval}. Tasks stay in To Do until a human moves them."
            )
            description = upsert_plan_section(
                ticket.get("description") or "",
                plan_markdown=planned.plan_markdown,
                brief_fallback=str(ticket.get("title") or key),
            )
            store.update_ticket(
                ticket_id,
                key_results=key_results,
                okr_phase="plan",
                okr_briefing=briefing,
                description=description,
                status=approval,
            )
            _comment(
                store,
                ticket_id,
                f"**OKR plan** for {key}: opened {created_txt} "
                f"(closed mechanical tickets: {closed_txt}; model={planned.model or 'n/a'}). "
                f"Moved to {approval} for review.",
            )
            return {
                "ok": True,
                "handler": "okr_plan",
                "issue_key": key,
                "phase": phase,
                "tasks_created": created,
                "mechanical_closed": closed,
                "moved_to": approval,
                "summary": ticket.get("title") or key,
                "model": planned.model,
                "used_llm": planned.used_llm,
            }

        briefing = planned.briefing or (
            "Planning did not open new work items. Left in Design and plan so you can retry."
        )
        description = upsert_plan_section(
            ticket.get("description") or "",
            plan_markdown=planned.plan_markdown,
            brief_fallback=str(ticket.get("title") or key),
        )
        store.update_ticket(
            ticket_id,
            key_results=key_results,
            okr_phase="plan",
            okr_briefing=briefing,
            description=description,
        )
        _comment(
            store,
            ticket_id,
            f"**OKR plan** for {key}: no new work items "
            f"(closed mechanical tickets: {closed_txt}; model={planned.model or 'n/a'}). "
            "Left in Design and plan (AI) so you can retry.",
        )
        return {
            "ok": True,
            "handler": "okr_plan",
            "issue_key": key,
            "phase": phase,
            "tasks_created": created,
            "mechanical_closed": closed,
            "summary": ticket.get("title") or key,
            "model": planned.model,
            "used_llm": planned.used_llm,
        }

    result = run_okr_in_progress(ticket)
    result["phase"] = phase
    return result


def evaluate_goals(**kwargs: Any) -> Dict[str, Any]:
    """Epic evaluation for Cloud Scheduler (``POST /api/agents/evaluate-goals``)."""
    from bigas.okr.epic import evaluate_goals as run_epic_evaluation

    return run_epic_evaluation(**kwargs)
