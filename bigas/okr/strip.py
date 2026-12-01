"""Compact objective cards for the cockpit Goals strip.

KR status numbers (sessions, customers, …) move on a daily cadence, so the
assembled strip is cached for ``CACHE_SECONDS``. Force a rebuild with
``refresh=True`` (Refresh numbers on the cockpit).
"""

from __future__ import annotations

import copy
import threading
import time
from typing import Any, Dict, List, Optional, Sequence

from bigas.okr.phases import goal_phase_for_status
from bigas.okr.context import _cycle_window
from bigas.okr.dashboard import build_okr_dashboard
from bigas.okr.model import OBJECTIVE_TERMINAL_STATUSES, kr_progress
from bigas.tickets.labels import resolve_ticket_labels
from bigas.tickets.service import ticket_url

CACHE_SECONDS = 24 * 60 * 60
_cache: Dict[str, tuple] = {}
_lock = threading.Lock()


def reset_goals_strip_cache_for_tests() -> None:
    with _lock:
        _cache.clear()


def invalidate_goals_strip_cache(user_id: Optional[str] = None) -> None:
    """Drop one user's cached strip, or every entry when ``user_id`` is omitted."""
    uid = (user_id or "").strip()
    with _lock:
        if not uid:
            _cache.clear()
            return
        _cache.pop(uid, None)


_VERDICTS = frozenset({"keep", "kill", "unclear"})
_MANUAL_STEPS = {
    "Description approval (manual)": "Description ready",
    "Design approval (manual)": "Plan ready",
}
# Closed work must not show up as linked cards or as "Needs you".
_TERMINAL_CARD_STATUSES = frozenset(
    {"done", "closed", "resolved", "cancelled", "canceled", "shipped"}
)


def _objective_is_active(obj: Dict[str, Any]) -> bool:
    status = (obj.get("status") or "").strip()
    if status in OBJECTIVE_TERMINAL_STATUSES:
        return False
    phase = goal_phase_for_status(status)
    if phase == "in_progress":
        return True
    return bool(obj.get("key_results"))


def _pick_primary_kr(key_results: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not key_results:
        return None
    measurable = [kr for kr in key_results if kr.get("measurable")]
    if measurable:
        return measurable[0]
    return key_results[0]


def _kr_last_updated(kr: Dict[str, Any]) -> str:
    for field in ("signed_off_at", "updated_at"):
        value = str(kr.get(field) or "").strip()
        if value:
            return value
    return ""


def _forecast_at_cycle_end(
    kr: Dict[str, Any], *, days_remaining: int, days_total: int
) -> Optional[float]:
    if not kr.get("measurable") or days_total <= 0:
        return None
    progress = kr.get("progress")
    if progress is None:
        raw = kr_progress(kr)
        progress = raw
    if progress is None:
        return None
    elapsed = max(1, days_total - days_remaining)
    try:
        pace = float(progress) / elapsed
        baseline = float(kr.get("baseline") or 0)
        target = float(kr.get("target") or 0)
    except (TypeError, ValueError):
        return None
    projected = pace * days_total
    span = target - baseline
    if abs(span) < 1e-9:
        return round(target, 3)
    direction = kr.get("direction") or "increase"
    if direction == "decrease":
        span = baseline - target
        moved = projected * span
        return round(baseline - moved, 3)
    return round(baseline + projected * span, 3)


def _card_impact_fields(raw: Dict[str, Any]) -> Dict[str, Any]:
    score = raw.get("impact_score")
    if score is None:
        score = raw.get("okr_impact_score")
    try:
        impact_score = float(score) if score is not None and score != "" else None
    except (TypeError, ValueError):
        impact_score = None
    predicted = str(raw.get("predicted_effect") or raw.get("okr_predicted_effect") or "").strip()
    verdict = str(raw.get("verdict") or raw.get("okr_verdict") or "").strip().lower()
    if verdict not in _VERDICTS:
        verdict = None
    return {
        "impact_score": impact_score,
        "predicted_effect": predicted or None,
        "verdict": verdict,
    }


def _linked_card_summaries(children: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for child in children:
        status = str(child.get("status") or "").strip()
        if status.lower() in _TERMINAL_CARD_STATUSES:
            continue
        extra = _card_impact_fields(child)
        out.append(
            {
                "key": child.get("key"),
                "ticket_id": child.get("ticket_id"),
                "title": child.get("title") or child.get("summary") or "",
                "status": status,
                "url": ticket_url(child.get("key") or ""),
                "parent_kr_id": (child.get("parent_kr_id") or "").strip() or None,
                **extra,
            }
        )
    out.sort(
        key=lambda item: (
            item.get("impact_score") is None,
            -(item.get("impact_score") or 0),
            str(item.get("title") or ""),
        )
    )
    return out


def _needs_you_cards(children: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    blocking: List[Dict[str, Any]] = []
    for child in children:
        status = str(child.get("status") or "").strip()
        if status.lower() in _TERMINAL_CARD_STATUSES:
            continue
        labels = resolve_ticket_labels(child)
        ai_doable = "ai-doable" in labels
        manual = status in _MANUAL_STEPS
        human = (not ai_doable) or manual or "outreach" in labels
        if not human:
            continue
        reason = "Waiting on you"
        if manual:
            reason = _MANUAL_STEPS[status]
        elif "outreach" in labels:
            reason = "Outreach or campaign"
        elif status in {"To Do", "Review"}:
            reason = "Human work in the queue"
        blocking.append(
            {
                "key": child.get("key"),
                "ticket_id": child.get("ticket_id"),
                "title": child.get("title") or child.get("summary") or "",
                "status": status,
                "blocked_reason": reason,
                "url": ticket_url(child.get("key") or ""),
                "due_date": child.get("due_date") or child.get("updated_at") or "",
            }
        )
    blocking.sort(key=lambda item: str(item.get("due_date") or ""))
    return blocking


def _slim_kr(kr: Dict[str, Any], *, primary_id: str) -> Dict[str, Any]:
    if kr.get("id") == primary_id:
        return {}
    return {
        "id": kr.get("id"),
        "title": kr.get("title"),
        "metric": kr.get("metric"),
        "unit": kr.get("unit"),
        "current": kr.get("current"),
        "target": kr.get("target"),
        "measurable": kr.get("measurable"),
        "progress": kr.get("progress"),
        "expected_progress": kr.get("expected_progress"),
        "health": kr.get("health"),
    }


def objective_strip_card(
    obj: Dict[str, Any], *, children: Sequence[Dict[str, Any]] | None = None
) -> Dict[str, Any]:
    key_results = list(obj.get("key_results") or [])
    primary = _pick_primary_kr(key_results)
    primary_id = (primary or {}).get("id") or ""
    window = _cycle_window(obj)
    days_remaining = int(window.get("days_remaining") or 0)
    days_total = int(window.get("days_total") or 1)
    activity = any(kr.get("activity_without_outcome") for kr in key_results)
    if primary and primary.get("activity_without_outcome"):
        activity = True
    secondary = [
        slim
        for kr in key_results
        if kr is not primary and (slim := _slim_kr(kr, primary_id=primary_id))
    ]
    child_list = list(children or [])
    if not child_list:
        for kr in key_results:
            for ticket in kr.get("tickets") or []:
                child_list.append(ticket)

    top_linked = _linked_card_summaries(child_list)[:3]
    needs_you = _needs_you_cards(child_list)
    forecast = None
    if primary:
        forecast = _forecast_at_cycle_end(
            primary, days_remaining=days_remaining, days_total=days_total
        )
    primary_block = None
    if primary:
        unit = str(primary.get("unit") or "").strip()
        metric = str(primary.get("metric") or primary.get("title") or "").strip()
        primary_block = {
            "id": primary.get("id"),
            "title": primary.get("title"),
            "metric": metric,
            "unit": unit,
            "source": primary.get("source") or "unknown",
            "current": primary.get("current"),
            "target": primary.get("target"),
            "measurable": primary.get("measurable"),
            "progress": primary.get("progress"),
            "expected_progress": primary.get("expected_progress"),
            "health": primary.get("health"),
            "last_updated_at": _kr_last_updated(primary),
            "activity_without_outcome": bool(primary.get("activity_without_outcome")),
            "cycle_forecast": forecast,
        }
    return {
        "ticket_id": obj.get("ticket_id"),
        "key": obj.get("key"),
        "title": obj.get("title"),
        "health": obj.get("health"),
        "board_name": obj.get("board_name"),
        "cycle_end": window.get("end"),
        "days_remaining": days_remaining,
        "days_total": days_total,
        "expected_progress": obj.get("expected_progress"),
        "progress": obj.get("progress"),
        "activity_without_outcome": activity,
        "primary_kr": primary_block,
        "secondary_krs": secondary,
        "top_linked_cards": top_linked,
        "needs_you_cards": needs_you,
    }


def build_goals_strip(
    store, *, user_id: str, refresh: bool = False
) -> Optional[List[Dict[str, Any]]]:
    """Active objectives as cockpit strip cards, or None when empty.

    Results are cached per user for ``CACHE_SECONDS`` so cockpit polls do not
    rebuild the strip on every load. Pass ``refresh=True`` to bypass.
    """
    uid = (user_id or "").strip()
    if uid and not refresh:
        with _lock:
            hit = _cache.get(uid)
            if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
                return copy.deepcopy(hit[1])

    payload = build_okr_dashboard(store, user_id=user_id)
    objectives = payload.get("objectives") or []
    tickets = store.list_tickets_for_user(user_id)
    children_by_parent: Dict[str, List[Dict[str, Any]]] = {}
    for ticket in tickets:
        parent = (ticket.get("parent_key") or "").strip().upper()
        if parent:
            children_by_parent.setdefault(parent, []).append(ticket)

    cards: List[Dict[str, Any]] = []
    for obj in objectives:
        if not _objective_is_active(obj):
            continue
        parent_key = (obj.get("key") or "").strip().upper()
        cards.append(
            objective_strip_card(obj, children=children_by_parent.get(parent_key, []))
        )
    value = cards or None
    if uid:
        with _lock:
            _cache[uid] = (time.monotonic(), copy.deepcopy(value))
    return value
