"""Per-Objective WIP cap and stale open-card nudges (advisory only — never auto-close)."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

from bigas.okr.model import parse_iso
from bigas.okr.plan import is_mechanical_okr_task, is_open_task
from bigas.resources.product.jira_automation.config import BIGAS_COMMENT_MARKER

DEFAULT_MAX_OPEN_CARDS = 5
DEFAULT_STALE_CARD_DAYS = 21
STALE_NUDGE_MARKER = "**Stale OKR work**"


def _int_from_env(*names: str, default: int, lo: int, hi: int) -> int:
    for name in names:
        raw = (os.environ.get(name) or "").strip()
        if not raw:
            continue
        try:
            value = int(raw)
        except ValueError:
            continue
        return max(lo, min(hi, value))
    return default


def max_open_cards_from_env() -> int:
    return _int_from_env(
        "BIGAS_OKR_MAX_OPEN_CARDS",
        "OKR_MAX_OPEN_CARDS",
        default=DEFAULT_MAX_OPEN_CARDS,
        lo=1,
        hi=50,
    )


def stale_card_days_from_env() -> int:
    return _int_from_env(
        "BIGAS_OKR_STALE_CARD_DAYS",
        "OKR_STALE_CARD_DAYS",
        default=DEFAULT_STALE_CARD_DAYS,
        lo=1,
        hi=180,
    )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def days_untouched(ticket: Dict[str, Any], *, now: Optional[datetime] = None) -> int:
    stamp = parse_iso(ticket.get("updated_at") or ticket.get("created_at"))
    current = now or _utcnow()
    if stamp is None:
        return 9999
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    delta = current - stamp
    return max(0, delta.days)


def open_work_items(
    children: Sequence[Dict[str, Any]],
    key_results: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Open linked child tickets that count toward the per-Objective WIP cap."""
    out: List[Dict[str, Any]] = []
    for child in children:
        if is_mechanical_okr_task(child, key_results):
            continue
        if is_open_task(child):
            out.append(child)
    return out


def is_stale_open_card(
    ticket: Dict[str, Any],
    *,
    stale_days: int,
    now: Optional[datetime] = None,
) -> bool:
    if not is_open_task(ticket):
        return False
    return days_untouched(ticket, now=now) >= stale_days


def format_open_card_line(
    ticket: Dict[str, Any],
    *,
    objective_key: str = "",
    now: Optional[datetime] = None,
) -> str:
    key = str(ticket.get("key") or "?")
    title = str(ticket.get("title") or "").strip()
    status = str(ticket.get("status") or "").strip()
    days = days_untouched(ticket, now=now)
    prefix = f"{objective_key}: " if objective_key else ""
    return f"{prefix}{key} ({status}) — {title} · {days}d without updates"


def finish_these_first_markdown(
    open_cards: Sequence[Dict[str, Any]],
    *,
    objective_key: str,
    cap: int,
) -> str:
    lines = [
        "### Finish these first",
        "",
        (
            f"This Objective already has **{len(open_cards)}** open work item(s). "
            f"The WIP cap is **{cap}** — no new cards until you close, finish, or rewrite "
            "existing work."
        ),
        "",
    ]
    for card in open_cards:
        lines.append(f"- {format_open_card_line(card, objective_key=objective_key)}")
    lines.append("")
    lines.append(
        "_Cards are not closed automatically. Close or narrow scope on stale items, "
        "then drag to Design and plan again._"
    )
    return "\n".join(lines)


def build_at_cap_plan_result(
    *,
    ticket: Dict[str, Any],
    open_cards: Sequence[Dict[str, Any]],
    cap: int,
    evidence: Optional[Dict[str, Any]] = None,
    current_updates: Optional[List[Dict[str, Any]]] = None,
) -> Any:
    from bigas.okr.plan import OkrPlanResult

    obj_key = str(ticket.get("key") or "")
    plan_md = finish_these_first_markdown(open_cards, objective_key=obj_key, cap=cap)
    briefing = (
        f"Finish these first: {len(open_cards)} open card(s) meet the WIP cap of {cap}. "
        "No new work items were proposed."
    )
    return OkrPlanResult(
        tasks=[],
        plan_markdown=plan_md,
        briefing=briefing,
        current_updates=list(current_updates or []),
        model="",
        used_llm=False,
        evidence=dict(evidence or {}),
        at_cap=True,
        open_card_count=len(open_cards),
        cap=cap,
        wip_message=briefing,
    )


def collect_stale_open_cards(
    objectives: Sequence[Dict[str, Any]],
    *,
    stale_days: Optional[int] = None,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Stale open child tickets across Objectives (for pulse and scoreboard)."""
    days = stale_days if stale_days is not None else stale_card_days_from_env()
    current = now or _utcnow()
    stale: List[Dict[str, Any]] = []
    seen: set[str] = set()

    def _consider(
        child: Dict[str, Any],
        objective_key: str,
        key_results: Sequence[Dict[str, Any]],
    ) -> None:
        if is_mechanical_okr_task(child, key_results):
            return
        key = str(child.get("key") or "")
        if not key or key in seen:
            return
        stub = {
            "key": key,
            "title": child.get("title"),
            "status": child.get("status"),
            "updated_at": child.get("updated_at"),
            "created_at": child.get("created_at"),
            "ticket_id": child.get("ticket_id"),
        }
        if not is_stale_open_card(stub, stale_days=days, now=current):
            return
        seen.add(key)
        stale.append(
            {
                "ticket_id": child.get("ticket_id"),
                "key": key,
                "title": str(child.get("title") or ""),
                "status": str(child.get("status") or ""),
                "objective_key": objective_key,
                "days_untouched": days_untouched(stub, now=current),
                "recommendation": "Close if abandoned, or rewrite scope to unblock.",
            }
        )

    for obj in objectives:
        obj_key = str(obj.get("key") or "")
        key_results = obj.get("key_results") or []
        for child in obj.get("unlinked_tickets") or []:
            _consider(child, obj_key, key_results)
        for kr in key_results:
            for child in kr.get("tickets") or []:
                _consider(child, obj_key, key_results)
    stale.sort(key=lambda item: (-int(item.get("days_untouched") or 0), str(item.get("key") or "")))
    return stale


def _has_recent_stale_nudge(
    comments: Sequence[Dict[str, Any]],
    *,
    stale_days: int,
    now: Optional[datetime] = None,
) -> bool:
    current = now or _utcnow()
    cutoff = current - timedelta(days=stale_days)
    for comment in comments:
        body = str(comment.get("body") or "")
        if STALE_NUDGE_MARKER not in body and "open without updates" not in body.lower():
            continue
        if BIGAS_COMMENT_MARKER not in body:
            continue
        stamp = parse_iso(comment.get("created_at"))
        if stamp is None:
            return True
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        if stamp >= cutoff:
            return True
    return False


def stale_nudge_comment_body(*, days_untouched: int) -> str:
    return (
        f"{BIGAS_COMMENT_MARKER} {STALE_NUDGE_MARKER}\n\n"
        f"This card has been open without updates for **{days_untouched} days**. "
        "Consider closing it if it is no longer relevant, or rewrite the scope "
        "so someone can finish it. Bigas will not change status automatically."
    )


def propose_stale_card_review(
    store,
    item: Dict[str, Any],
    *,
    stale_days: Optional[int] = None,
) -> bool:
    """Post one advisory comment if none was posted recently. Returns True if posted."""
    days_cfg = stale_days if stale_days is not None else stale_card_days_from_env()
    ticket_id = str(item.get("ticket_id") or "").strip()
    if not ticket_id:
        key = str(item.get("key") or "").strip()
        if not key:
            return False
        ticket = store.get_ticket_by_key(key)
        ticket_id = str((ticket or {}).get("ticket_id") or "")
    if not ticket_id:
        return False
    comments = store.list_comments(ticket_id)
    if _has_recent_stale_nudge(comments, stale_days=days_cfg):
        return False
    days = int(item.get("days_untouched") or 0)
    if days <= 0:
        ticket = store.get_ticket(ticket_id) or {}
        days = days_untouched(ticket)
    store.add_comment(
        ticket_id,
        stale_nudge_comment_body(days_untouched=days),
        author_name="Bigas",
    )
    return True


def nudge_stale_open_cards(
    stale_cards: Sequence[Dict[str, Any]],
    *,
    stale_days: Optional[int] = None,
) -> int:
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    posted = 0
    for item in stale_cards:
        try:
            if propose_stale_card_review(store, item, stale_days=stale_days):
                posted += 1
        except Exception:
            continue
    return posted


def format_stale_cards_pulse_section(
    stale_cards: Sequence[Dict[str, Any]],
    *,
    stale_days: int,
) -> str:
    if not stale_cards:
        return ""
    lines = [
        "",
        f"**Stale open cards (>{stale_days}d without updates — action needed)**",
    ]
    for item in stale_cards[:12]:
        key = item.get("key") or "?"
        days = item.get("days_untouched")
        title = str(item.get("title") or "").strip()
        obj = str(item.get("objective_key") or "").strip()
        prefix = f"{obj} · " if obj else ""
        lines.append(f"- {prefix}{key} ({days}d): {title}")
    if len(stale_cards) > 12:
        lines.append(f"- … +{len(stale_cards) - 12} more")
    return "\n".join(lines)
