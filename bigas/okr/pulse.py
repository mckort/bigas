"""Mechanical Monday OKR pulse — countable facts, optional LLM comment underneath."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

from bigas.chat.activity import post_to_agent_thread, resolve_chat_target_user_id
from bigas.okr.scoreboard import (
    DEFAULT_LOOKBACK_DAYS,
    format_health_counts,
    load_okr_scoreboard,
    pct_label,
)

logger = logging.getLogger(__name__)

_COMMENT_INSTRUCTIONS = (
    "You are commenting under a mechanical OKR pulse. Do not restate, round, "
    "or contradict the counts. Do not say the week is on track if any KR is "
    "off track, at risk, unmeasured, or if Done sample size is 0. Name at most "
    "one next action. Under 80 words. No preamble."
)


def format_okr_pulse(snapshot: Dict[str, Any]) -> str:
    """Numbers-only pulse. Never omits sample size."""
    n_obj = int(snapshot.get("objective_count") or 0)
    n_kr = int(snapshot.get("key_result_count") or 0)
    stats = snapshot.get("stats") or {}
    lookback = int(snapshot.get("lookback_days") or DEFAULT_LOOKBACK_DAYS)
    done_total = int(snapshot.get("done_total") or 0)
    cycle = snapshot.get("cycle") or "current cycle"
    lines = [
        "**Monday OKR pulse** (mechanical — these numbers cannot flatter)",
        "",
        f"Cycle: {cycle}",
        f"Sample: {n_obj} Objective(s) · {n_kr} Key Result(s).",
        f"KR health: {format_health_counts(stats)}.",
        (
            f"Pace: expected {pct_label(snapshot.get('expected_mean'))} through cycle · "
            f"actual {pct_label(snapshot.get('measurable_mean'))} "
            f"({int(snapshot.get('measurable_count') or 0)} measurable KR(s))."
        ),
    ]
    if n_obj == 0:
        lines.append(
            "No Objectives in sample. Cannot report on track. Open /objectives."
        )
    if int(snapshot.get("measurable_count") or 0) == 0 and n_kr:
        lines.append(
            "Zero measurable KRs: absence of a score is a failure, not a pass."
        )
    lines.append("")
    lines.append(
        f"Done last {lookback} days: {done_total} (sample size {done_total}) · "
        f"linked to a KR {int(snapshot.get('done_linked') or 0)} · "
        f"unlinked {int(snapshot.get('done_unlinked') or 0)}."
    )
    if done_total == 0:
        lines.append("Sample size 0 for Done — not a clean week.")
    lines.append(
        f"Unlinked Done (all-time): {int(snapshot.get('unlinked_done') or 0)} · "
        f"unlinked open: {int(snapshot.get('unlinked_open') or 0)}."
    )
    stale = snapshot.get("stale_krs") or []
    lines.append(
        f"Stale KR currents (>{snapshot.get('stale_days') or 7}d or never verified): "
        f"{len(stale)}."
    )
    for item in stale[:8]:
        lines.append(f"- {item}")
    if len(stale) > 8:
        lines.append(f"- … +{len(stale) - 8} more")
    gates = snapshot.get("pending_gates") or []
    lines.append(f"Pending human gates: {len(gates)}.")
    for gate in gates[:8]:
        lines.append(
            f"- {gate.get('key')}: {gate.get('status')} — {gate.get('title')}"
        )
    if len(gates) > 8:
        lines.append(f"- … +{len(gates) - 8} more")
    stale_cards = snapshot.get("stale_open_cards") or []
    stale_card_days = int(snapshot.get("stale_card_days") or 21)
    if stale_cards:
        from bigas.okr.wip import format_stale_cards_pulse_section

        lines.append(format_stale_cards_pulse_section(stale_cards, stale_days=stale_card_days))
    theater = int(stats.get("activity_without_outcome") or 0)
    lines.append(f"Activity without outcome (shipping while KR stuck): {theater}.")
    lines.append("")
    lines.append(
        "_Derived from the ticket store. Reasoned next steps from the In Progress "
        "loop follow below when present._"
    )
    return "\n".join(lines)


def comment_on_okr_pulse(numbers: str) -> Optional[str]:
    """Best-effort LLM note under the counts. Never required for a valid pulse."""
    try:
        from bigas.llm.factory import get_llm_client

        llm, _model = get_llm_client(feature="okr_pulse")
        text = (
            llm.complete(
                [
                    {"role": "system", "content": _COMMENT_INSTRUCTIONS},
                    {"role": "user", "content": numbers},
                ],
                max_tokens=256,
                temperature=0.2,
            )
            or ""
        ).strip()
        return text or None
    except Exception:
        logger.warning("OKR pulse comment failed", exc_info=True)
        return None


def _format_work_opened(results: List[Dict[str, Any]]) -> str:
    if not results:
        return ""
    lines = ["**Next steps** (In Progress Objectives — To Do only, never auto-start)"]
    opened = 0
    for item in results:
        key = item.get("issue_key") or "?"
        if not item.get("ok"):
            lines.append(f"- {key}: loop failed.")
            continue
        steps = item.get("next_steps") or []
        if steps:
            lines.append(f"**{key}**")
            for step in steps:
                action = (step.get("action") or step.get("title") or "").strip()
                if not action:
                    continue
                suffix = ""
                existing = (step.get("existing_key") or "").strip().upper()
                ticket_key = (step.get("ticket_key") or step.get("key") or "").strip().upper()
                if existing:
                    suffix = f" (human → {existing})"
                elif ticket_key:
                    suffix = f" (→ {ticket_key})"
                lines.append(f"- {action}{suffix}")
        created = [
            (task.get("key") or "").strip()
            for task in (item.get("tasks_created") or [])
            if isinstance(task, dict) and (task.get("key") or "").strip()
        ]
        opened += len(created)
        if not steps:
            if created:
                lines.append(f"- {key}: opened {', '.join(created)}.")
            else:
                lines.append(
                    f"- {key}: no new To Do (steps may reference existing gates or live work)."
                )
    if opened:
        lines.append(f"Opened {opened} new To Do card(s). Humans still drag work into In Progress.")
    return "\n".join(lines)


def _project_prefix(key: str) -> str:
    return str(key or "").split("-", 1)[0].strip().upper()


def _stale_cards_for_projects(
    stale_cards: Sequence[Dict[str, Any]],
    project_keys: Optional[Sequence[str]],
) -> List[Dict[str, Any]]:
    """Keep stale nudges inside a scoped job. An unscoped pulse still nudges every card."""
    if not project_keys:
        return list(stale_cards)
    allowed = {str(item).strip().upper() for item in project_keys if str(item).strip()}
    if not allowed:
        return list(stale_cards)
    scoped: List[Dict[str, Any]] = []
    for card in stale_cards:
        if not isinstance(card, dict):
            continue
        prefix = _project_prefix(str(card.get("key") or card.get("objective_key") or ""))
        if prefix in allowed:
            scoped.append(card)
    return scoped


def build_weekly_okr_pulse(
    *,
    user_id: Optional[str] = None,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    include_comment: bool = False,
    propose_work: bool = True,
    card_cap: Optional[int] = None,
    project_keys: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    uid = (user_id or "").strip() or (resolve_chat_target_user_id() or "")
    snapshot = load_okr_scoreboard(
        user_id=uid,
        lookback_days=lookback_days,
        use_cache=False,
    )
    numbers = format_okr_pulse(snapshot)
    stale_cards = list(snapshot.get("stale_open_cards") or [])
    cards_to_nudge = _stale_cards_for_projects(stale_cards, project_keys)
    if cards_to_nudge:
        from bigas.okr.wip import nudge_stale_open_cards, stale_card_days_from_env

        nudge_stale_open_cards(
            cards_to_nudge,
            stale_days=int(snapshot.get("stale_card_days") or stale_card_days_from_env()),
        )
    comment = comment_on_okr_pulse(numbers) if include_comment else None
    work_results: List[Dict[str, Any]] = []
    work_opened = ""
    if propose_work and uid:
        from bigas.okr.engine import pulse_in_progress_objectives

        work_results = pulse_in_progress_objectives(
            user_id=uid,
            project_keys=project_keys,
            card_cap=card_cap,
            create_tasks=True,
        )
        work_opened = _format_work_opened(work_results)
    off_pace_alerts: List[Dict[str, Any]] = []
    for loop_item in work_results:
        if isinstance(loop_item, dict):
            off_pace_alerts.extend(loop_item.get("off_pace_alerts") or [])
    off_pace_section = ""
    if off_pace_alerts:
        from bigas.okr.alerts import format_off_pace_pulse_section

        off_pace_section = format_off_pace_pulse_section(off_pace_alerts)
    message = numbers
    if off_pace_section:
        message = f"{message}\n{off_pace_section}"
    if work_opened:
        message = f"{message}\n\n{work_opened}"
    if comment:
        message = f"{message}\n\n**Comment (not a substitute for the counts)**\n{comment}"
    return {
        "ok": True,
        "user_id": uid,
        "numbers": numbers,
        "comment": comment,
        "work_opened": work_opened,
        "work_results": [
            {
                "issue_key": item.get("issue_key"),
                "ok": item.get("ok"),
                "tasks_created": item.get("tasks_created") or [],
                "next_steps": item.get("next_steps") or [],
            }
            for item in work_results
        ],
        "message": message,
        "snapshot": {
            "objective_count": snapshot.get("objective_count"),
            "key_result_count": snapshot.get("key_result_count"),
            "stats": snapshot.get("stats"),
            "done_total": snapshot.get("done_total"),
            "done_linked": snapshot.get("done_linked"),
            "done_unlinked": snapshot.get("done_unlinked"),
            "stale_count": len(snapshot.get("stale_krs") or []),
            "stale_open_cards": len(stale_cards),
            "pending_gates": len(snapshot.get("pending_gates") or []),
        },
        "off_pace_alerts": off_pace_alerts,
    }


def publish_weekly_okr_pulse(message: str, *, post_to_discord: bool, post_to_chat: bool) -> Dict[str, bool]:
    posted_discord = False
    posted_chat = False
    if post_to_discord:
        from bigas.okr.epic import chief_discord_webhook_url
        from bigas.discord_webhook import post_long_to_discord

        webhook = chief_discord_webhook_url()
        post_long_to_discord(
            webhook,
            message,
            chat_agent_id="chief",
            chat_metadata={"source": "weekly_okr_pulse"},
            mirror_chat=True,
        )
        posted_discord = bool(webhook)
        posted_chat = True
    elif post_to_chat:
        chat_msg = post_to_agent_thread(
            "chief",
            message,
            metadata={"source": "weekly_okr_pulse"},
        )
        posted_chat = bool(chat_msg)
    return {"posted_to_discord": posted_discord, "posted_to_chat": posted_chat}
