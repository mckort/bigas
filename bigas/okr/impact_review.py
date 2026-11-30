"""Post-completion OKR card impact review (baseline vs post-done window)."""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from bigas.okr.context import resolve_project_key
from bigas.okr.learning_log import (
    append_objective_learning,
    existing_learning_for_card,
    format_learning_log_for_prompt,
    get_learning_store,
    learning_id_for_card,
    learning_matches_ticket_keys,
    normalize_learning_entry,
    ticket_keys_for_user,
)
from bigas.okr.model import key_result_by_id, normalize_key_results, parse_iso
from bigas.portfolio import ga4_property_for_project

logger = logging.getLogger(__name__)

_VERDICTS = frozenset({"keep", "kill", "unclear"})


def default_days_after_done() -> int:
    raw = (os.environ.get("BIGAS_OKR_IMPACT_REVIEW_DAYS") or "21").strip()
    try:
        value = int(raw)
        return max(1, min(value, 120))
    except ValueError:
        return 21


def normalize_impact_review(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    verdict = str(raw.get("verdict") or "").strip().lower()
    if verdict not in _VERDICTS:
        return None
    reason = str(raw.get("reason") or "").strip()[:500]
    if not reason:
        return None
    out: Dict[str, Any] = {
        "verdict": verdict,
        "reason": reason,
        "reviewed_at": str(raw.get("reviewed_at") or "").strip()
        or datetime.now(timezone.utc).isoformat(),
        "days_window": int(raw.get("days_window") or 0) or default_days_after_done(),
    }
    for key in ("baseline_value", "measured_value"):
        val = raw.get(key)
        if val is not None and val != "":
            try:
                out[key] = float(val)
            except (TypeError, ValueError):
                pass
    metric = str(raw.get("metric") or "").strip()
    if metric:
        out["metric"] = metric[:240]
    return out


def impact_fields_for_card(card: Dict[str, Any], objective: Optional[Dict[str, Any]]) -> Dict[str, str]:
    target_kr = (
        str(card.get("target_kr") or card.get("parent_kr_id") or "").strip()
    )
    metric = str(card.get("okr_metric") or card.get("metric") or "").strip()
    predicted = str(card.get("predicted_effect") or card.get("okr_predicted_effect") or "").strip()
    if not metric and objective and target_kr:
        kr = key_result_by_id(normalize_key_results(objective.get("key_results")), target_kr)
        if kr:
            metric = str(kr.get("metric") or kr.get("title") or "").strip()
            if not predicted:
                baseline = kr.get("baseline")
                target = kr.get("target")
                direction = kr.get("direction") or "increase"
                if baseline is not None and target is not None:
                    predicted = f"{direction} {baseline}→{target}"
    return {
        "target_kr": target_kr,
        "metric": metric,
        "predicted_effect": predicted,
    }


def _metric_totals_ga4(
    project_key: str,
    metric_key: str,
    start: datetime,
    end: datetime,
) -> Optional[float]:
    """Return a single scalar for the metric in [start, end], or None if unavailable."""
    prop = ga4_property_for_project(project_key)
    if not prop or not metric_key:
        return None
    try:
        from bigas.okr.context import _ga4_query
        from bigas.resources.marketing.ga4_service import GA4Service

        service = GA4Service()
        start_s = start.date().isoformat()
        end_s = end.date().isoformat()
        key = metric_key.strip().lower()
        traffic_metrics = {
            "sessions": ["sessions"],
            "totalusers": ["totalUsers"],
            "users": ["totalUsers"],
            "screenpageviews": ["screenPageViews"],
            "pageviews": ["screenPageViews"],
        }
        for alias, metrics in traffic_metrics.items():
            if key == alias or key.endswith(alias):
                rows = _ga4_query(
                    service,
                    property_id=prop,
                    metrics=metrics,
                    dimensions=["date"],
                    start_date=start_s,
                    end_date=end_s,
                )
                total = 0.0
                for row in rows:
                    try:
                        total += float(row.get(metrics[0]) or 0)
                    except (TypeError, ValueError):
                        continue
                return total if rows else None
        rows = _ga4_query(
            service,
            property_id=prop,
            metrics=["keyEvents"],
            dimensions=["eventName"],
            start_date=start_s,
            end_date=end_s,
            limit=50,
            order_field="keyEvents",
        )
        event_name = metric_key.strip()
        for row in rows:
            name = str(row.get("eventName") or row.get("event_name") or "")
            if name.lower() == event_name.lower():
                try:
                    return float(row.get("keyEvents") or 0)
                except (TypeError, ValueError):
                    return None
        if rows:
            return None
        return None
    except Exception:
        logger.warning("GA4 metric fetch failed for %s/%s", project_key, metric_key, exc_info=True)
        return None


def _relative_change(baseline: float, measured: float) -> float:
    if baseline == 0:
        return 1.0 if measured > 0 else 0.0
    return (measured - baseline) / abs(baseline)


def _predicted_improvement(predicted_effect: str) -> Optional[float]:
    """Parse a minimal +N% style prediction; None if not parseable."""
    text = (predicted_effect or "").strip()
    match = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%", text)
    if match:
        try:
            return float(match.group(1)) / 100.0
        except ValueError:
            return None
    return None


def compute_verdict(
    *,
    baseline: Optional[float],
    measured: Optional[float],
    direction: str,
    predicted_effect: str,
    metric: str,
) -> Tuple[str, str]:
    if baseline is None or measured is None:
        return (
            "unclear",
            f"Metric '{metric}' could not be resolved or returned no data.",
        )
    change = _relative_change(baseline, measured)
    flat_eps = 0.02
    want_up = direction != "decrease"
    # Positive when the metric moved in the desired direction.
    signed = change if want_up else -change
    pred = _predicted_improvement(predicted_effect)
    target: Optional[float] = None
    if pred is not None and pred != 0:
        if want_up and pred > 0:
            target = pred
        elif not want_up:
            target = abs(pred)
    pct = round(change * 100, 1)
    if signed <= flat_eps:
        reason = (
            f"Metric flat or moved wrong way: {baseline:.2g}→{measured:.2g} ({pct:+}%)."
        )
        return "kill", reason
    if target is not None and signed >= target:
        reason = (
            f"Metric moved {baseline:.2g}→{measured:.2g} ({pct:+}%); "
            f"meets predicted {predicted_effect}."
        )
        return "keep", reason
    if target is not None and signed >= target * 0.5:
        return "keep", f"Partial gain {pct:+}% toward {predicted_effect}."
    if target is not None:
        return "unclear", f"Change {pct:+}% vs {predicted_effect} was inconclusive."
    reason = (
        f"Metric improved {baseline:.2g}→{measured:.2g} ({pct:+}%) "
        f"after completion."
    )
    return "keep", reason


def review_card(
    card: Dict[str, Any],
    *,
    store: Any,
    days_after_done: Optional[int] = None,
    force: bool = False,
    now: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    window = days_after_done if days_after_done is not None else default_days_after_done()
    status = str(card.get("status") or "").strip()
    if status != "Done":
        return None
    done_at = parse_iso(card.get("done_at") or card.get("updated_at"))
    if done_at is None:
        return None
    current = now or datetime.now(timezone.utc)
    if not force and (current - done_at) < timedelta(days=window):
        return None
    if card.get("impact_review") and not force:
        return normalize_impact_review(card.get("impact_review"))

    parent_key = (card.get("parent_key") or "").strip().upper()
    objective = store.get_ticket_by_key(parent_key) if parent_key else None
    fields = impact_fields_for_card(card, objective)
    metric = fields["metric"]
    if not metric:
        review = {
            "verdict": "unclear",
            "reason": "No metric on card or parent Key Result.",
            "reviewed_at": current.isoformat(),
            "days_window": window,
            "metric": "",
        }
    else:
        project_key = resolve_project_key(card) or resolve_project_key(objective or {})
        direction = "increase"
        if objective and fields["target_kr"]:
            kr = key_result_by_id(
                normalize_key_results(objective.get("key_results")), fields["target_kr"]
            )
            if kr:
                direction = str(kr.get("direction") or "increase").lower()
        # Completion day is measured only, so GA4 does not count it in both windows.
        baseline_end = done_at - timedelta(days=1)
        baseline_start = min(done_at - timedelta(days=window), baseline_end)
        measured_start = done_at
        measured_end = done_at + timedelta(days=window)
        baseline = _metric_totals_ga4(project_key, metric, baseline_start, baseline_end)
        measured = _metric_totals_ga4(project_key, metric, measured_start, measured_end)
        verdict, reason = compute_verdict(
            baseline=baseline,
            measured=measured,
            direction=direction,
            predicted_effect=fields["predicted_effect"],
            metric=metric,
        )
        review = {
            "verdict": verdict,
            "reason": reason,
            "reviewed_at": current.isoformat(),
            "days_window": window,
            "metric": metric,
            "baseline_value": baseline,
            "measured_value": measured,
        }
    norm = normalize_impact_review(review)
    if not norm:
        return None

    ticket_id = card.get("ticket_id") or ""
    store.update_ticket(
        ticket_id,
        impact_review=norm,
        verdict=norm["verdict"],
        target_kr=fields["target_kr"] or None,
        okr_metric=metric or None,
    )
    comment = (
        f"**OKR impact review** — **{norm['verdict']}**\n\n"
        f"{norm['reason']}"
    )
    current_card = store.get_ticket(ticket_id) or card
    if not _has_identical_impact_comment(current_card, comment):
        store.add_comment(ticket_id, comment, author_name="OKR impact review")

    if objective:
        existing = existing_learning_for_card(ticket_id, objective=objective) if ticket_id else None
        payload: Dict[str, Any] = {
            "id": (existing or {}).get("id") or learning_id_for_card(ticket_id),
            "card_id": ticket_id,
            "card_key": card.get("key") or "",
            "card_title": card.get("title") or "",
            "objective_id": objective.get("ticket_id") or "",
            "objective_key": objective.get("key") or "",
            "project_key": resolve_project_key(objective) or resolve_project_key(card),
            "target_kr": fields["target_kr"],
            "metric": metric,
            "predicted_effect": fields["predicted_effect"],
            "verdict": norm["verdict"],
            "reason": norm["reason"],
            "reviewed_at": norm["reviewed_at"],
            "baseline_value": norm.get("baseline_value"),
            "measured_value": norm.get("measured_value"),
            "days_window": window,
        }
        if existing:
            for key in ("override_verdict", "override_reason", "override_at", "override_by"):
                if existing.get(key):
                    payload[key] = existing[key]
        entry = normalize_learning_entry(payload)
        if entry:
            append_objective_learning(store, objective=objective, entry=entry)
    return norm


def _has_identical_impact_comment(card: Dict[str, Any], comment: str) -> bool:
    target = comment.strip()
    for item in card.get("comments") or []:
        if not isinstance(item, dict):
            continue
        if (item.get("author_name") or "") != "OKR impact review":
            continue
        if str(item.get("body") or "").strip() == target:
            return True
    return False


def collect_learning_context(
    ticket: Dict[str, Any],
    *,
    user_id: str,
    store: Any,
) -> str:
    """Merged learnings for this objective's project + keep verdicts elsewhere."""
    from bigas.okr.model import is_objective

    objective = ticket if is_objective(ticket) else None
    if not objective:
        parent = (ticket.get("parent_key") or "").strip().upper()
        if parent:
            objective = store.get_ticket_by_key(parent)
    local = normalize_learning_log_entries(objective)
    global_entries = get_learning_store().list_all()
    project_key = resolve_project_key(ticket) or (
        resolve_project_key(objective) if objective else ""
    )
    keys_for_user = ticket_keys_for_user(store.list_tickets_for_user(user_id))
    filtered_global = [
        e for e in global_entries if learning_matches_ticket_keys(e, keys_for_user)
    ]
    combined = {e["id"]: e for e in filtered_global}
    for e in local:
        combined[e["id"]] = e
    return format_learning_log_for_prompt(
        list(combined.values()),
        project_key=project_key,
        include_other_projects=True,
    )


def normalize_learning_log_entries(objective: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not objective:
        return []
    from bigas.okr.learning_log import normalize_learning_log

    return normalize_learning_log(objective.get("okr_learning_log"))


def _card_belongs_to_user(store: Any, card: Dict[str, Any], user_id: str) -> bool:
    board_id = str(card.get("board_id") or "").strip()
    if not board_id or not user_id:
        return False
    board = store.get_board(board_id)
    if not board:
        return False
    return board.get("user_id") == user_id


def run_impact_review_batch(
    *,
    user_id: str,
    days_after_done: Optional[int] = None,
    project_keys: Optional[Sequence[str]] = None,
    card_id: Optional[str] = None,
    force: bool = False,
) -> Dict[str, Any]:
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    if not user_id:
        return {"ok": False, "error": "user_id could not be resolved"}
    allowed_projects: Optional[set[str]] = None
    if project_keys:
        allowed_projects = {str(p).strip().upper() for p in project_keys if str(p).strip()}

    verdicts: List[Dict[str, Any]] = []
    reviewed = 0
    candidates: List[Dict[str, Any]] = []
    if card_id:
        card = store.get_ticket(card_id)
        if card and _card_belongs_to_user(store, card, user_id):
            candidates = [card]
    else:
        for ticket in store.list_tickets_for_user(user_id):
            if str(ticket.get("status") or "").strip() != "Done":
                continue
            if allowed_projects:
                pk = resolve_project_key(ticket)
                if pk not in allowed_projects:
                    continue
            candidates.append(ticket)

    for card in candidates:
        try:
            result = review_card(
                card,
                store=store,
                days_after_done=days_after_done,
                force=force or bool(card_id),
            )
            if result:
                reviewed += 1
                verdicts.append(
                    {
                        "card_key": card.get("key") or "",
                        "verdict": result.get("verdict"),
                        "reason": result.get("reason"),
                    }
                )
        except Exception:
            logger.exception("Impact review failed for %s", card.get("key"))
    return {
        "ok": True,
        "handler": "okr_impact_review",
        "reviewed_count": reviewed,
        "verdicts": verdicts,
        "days_after_done": days_after_done or default_days_after_done(),
    }