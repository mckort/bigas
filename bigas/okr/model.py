"""OKR data helpers — Objectives, Key Results, and progress health."""

from __future__ import annotations

import math
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence

GOAL_ISSUE_TYPES = frozenset({"Epic", "Objective"})
OBJECTIVE_LABEL = "objective"
KR_ID_RE = re.compile(r"^kr-[a-z0-9-]{4,}$")

KR_SOURCES = (
    "ga4",
    "github",
    "jira",
    "board",
    "manual",
    "ai",
    "stripe",
    "store",
    "accounted",
    "ads",
    "unknown",
)
KR_DIRECTIONS = ("increase", "decrease", "maintain")
KR_HEALTHS = ("on_track", "at_risk", "off_track", "unmeasured")
KR_PROGRESS_HISTORY_CAP = 200


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_iso(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _label_list(raw: Optional[Iterable[Any]]) -> List[str]:
    out: List[str] = []
    for item in raw or []:
        text = str(item or "").strip().lower().replace(" ", "-")
        if text:
            out.append(text)
    return out


def is_objective(ticket: Optional[Dict[str, Any]]) -> bool:
    """True for Objective issue type or an `objective` label. Epics stay Epics."""
    ticket = ticket or {}
    itype = str(ticket.get("issue_type") or "").strip().title()
    if itype == "Objective":
        return True
    if itype == "Epic":
        return False
    return OBJECTIVE_LABEL in _label_list(ticket.get("labels"))


def promote_objective_type(issue_type: str, labels: Optional[Iterable[Any]]) -> str:
    """Label `objective` on a Task becomes Objective. Epic is never rewritten."""
    itype = (issue_type or "Task").strip().title() or "Task"
    if itype == "Epic":
        return "Epic"
    if itype == "Objective":
        return "Objective"
    if OBJECTIVE_LABEL in _label_list(labels):
        return "Objective"
    return itype


def new_kr_id() -> str:
    return f"kr-{uuid.uuid4().hex[:10]}"


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def normalize_progress_point(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    at = str(raw.get("at") or "").strip()
    if not at:
        return None
    try:
        value = float(raw.get("value"))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    source = str(raw.get("source") or "").strip().lower()
    if source and source not in KR_SOURCES:
        source = "unknown"
    return {"at": at, "value": value, "source": source}


def normalize_progress_history(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw:
        point = normalize_progress_point(item)
        if point:
            out.append(point)
    if len(out) > KR_PROGRESS_HISTORY_CAP:
        out = out[-KR_PROGRESS_HISTORY_CAP:]
    return out


def append_kr_progress(
    kr: Dict[str, Any],
    value: Any,
    *,
    at: Optional[str] = None,
    source: str = "",
) -> Dict[str, Any]:
    """Append one measurement point. Always records, even when value is unchanged."""
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return kr
    if not math.isfinite(numeric):
        return kr
    stamp = str(at or "").strip() or _utcnow().isoformat()
    src = str(source or kr.get("source") or "").strip().lower()
    if src and src not in KR_SOURCES:
        src = "unknown"
    history = normalize_progress_history(kr.get("progress_history"))
    history.append({"at": stamp, "value": numeric, "source": src})
    if len(history) > KR_PROGRESS_HISTORY_CAP:
        history = history[-KR_PROGRESS_HISTORY_CAP:]
    kr["progress_history"] = history
    return kr


def _history_tail_key(
    history: Sequence[Dict[str, Any]],
) -> Optional[tuple[str, float]]:
    if not history:
        return None
    last = history[-1]
    return (last["at"], last["value"])


def _merge_progress_histories(
    old_hist: Sequence[Dict[str, Any]],
    new_hist: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Union two series by measurement time and keep the newest window.

    At KR_PROGRESS_HISTORY_CAP both sides have the same length, so a longer
    list cannot tell which side recorded the newer points.
    """
    seen = {(point["at"], point["value"]) for point in old_hist}
    combined = list(old_hist)
    for point in new_hist:
        key = (point["at"], point["value"])
        if key in seen:
            continue
        seen.add(key)
        combined.append(point)
    combined.sort(key=lambda point: point["at"])
    return normalize_progress_history(combined)


def merge_key_results_progress(
    previous: Sequence[Dict[str, Any]],
    incoming: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Preserve history across saves; append once for manual measurements if needed."""
    by_id = {str(kr.get("id") or ""): kr for kr in previous or []}
    out: List[Dict[str, Any]] = []
    for kr in incoming or []:
        item = dict(kr)
        old = by_id.get(str(item.get("id") or ""))
        old_hist = normalize_progress_history((old or {}).get("progress_history"))
        new_hist = normalize_progress_history(item.get("progress_history"))
        # Longer series wins. At the cap both are the same length, so also
        # merge when the tails differ — a stale client payload must not drop
        # measurements recorded since it was fetched.
        tails_differ = (
            bool(old_hist)
            and bool(new_hist)
            and _history_tail_key(old_hist) != _history_tail_key(new_hist)
        )
        if len(old_hist) > len(new_hist) or tails_differ:
            new_hist = _merge_progress_histories(old_hist, new_hist)
        elif not new_hist and old_hist:
            new_hist = old_hist
        item["progress_history"] = new_hist

        if item.get("measurable") and old is not None:
            signed_changed = str(item.get("signed_off_at") or "").strip() != str(
                old.get("signed_off_at") or ""
            ).strip()
            current_changed = _as_float(item.get("current")) != _as_float(
                old.get("current")
            )
            updated_changed = str(item.get("updated_at") or "").strip() != str(
                old.get("updated_at") or ""
            ).strip()
            # Manual measurement only. Pulse/engine already appended via
            # apply_current_updates — skip when the last point is this
            # stamp and value. An unchanged updated_at is the previous
            # measurement time, not the time of this one.
            if signed_changed or current_changed:
                if signed_changed:
                    stamp = str(item.get("signed_off_at") or "").strip()
                elif updated_changed:
                    stamp = str(item.get("updated_at") or "").strip()
                else:
                    stamp = ""
                stamp = stamp or _utcnow().isoformat()
                current_value = _as_float(item.get("current"))
                last = new_hist[-1] if new_hist else None
                already = (
                    last is not None
                    and last["at"] == stamp
                    and last["value"] == current_value
                )
                if not already:
                    src = (
                        "manual"
                        if signed_changed
                        else str(item.get("source") or "").strip()
                    )
                    append_kr_progress(
                        item,
                        item.get("current"),
                        at=stamp,
                        source=src,
                    )
        out.append(item)
    return out


def normalize_key_result(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or raw.get("summary") or "").strip()
    if not title:
        return None
    kr_id = str(raw.get("id") or "").strip()
    if not kr_id or not KR_ID_RE.match(kr_id):
        kr_id = new_kr_id()
    source = str(raw.get("source") or "unknown").strip().lower()
    if source not in KR_SOURCES:
        source = "unknown"
    direction = str(raw.get("direction") or "increase").strip().lower()
    if direction not in KR_DIRECTIONS:
        direction = "increase"
    measurable = bool(raw.get("measurable", True))
    gap = str(raw.get("measurement_gap") or "").strip()
    if not measurable and not gap:
        gap = "Define a metric source, baseline, and target before this KR can be scored."
    item = {
        "id": kr_id,
        "title": title[:240],
        "metric": str(raw.get("metric") or title).strip()[:240],
        "unit": str(raw.get("unit") or "").strip()[:40],
        "baseline": _as_float(raw.get("baseline")),
        "target": _as_float(raw.get("target")),
        "current": _as_float(raw.get("current"), _as_float(raw.get("baseline"))),
        "source": source,
        "measurable": measurable,
        "measurement_gap": gap,
        "direction": direction,
        "status": str(raw.get("status") or "proposed").strip() or "proposed",
        "updated_at": str(raw.get("updated_at") or "").strip(),
        "signed_off_at": str(raw.get("signed_off_at") or "").strip(),
        "signed_off_by": str(raw.get("signed_off_by") or "").strip(),
        "ai_note": str(raw.get("ai_note") or "").strip(),
        "last_off_pace_alert_at": str(raw.get("last_off_pace_alert_at") or "").strip(),
        "progress_history": normalize_progress_history(raw.get("progress_history")),
    }
    if raw.get("last_off_pace_projected") is not None and raw.get("last_off_pace_projected") != "":
        item["last_off_pace_projected"] = _as_float(raw.get("last_off_pace_projected"))
    return item


def normalize_key_results(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        kr = normalize_key_result(item)
        if not kr:
            continue
        if kr["id"] in seen:
            kr["id"] = new_kr_id()
        seen.add(kr["id"])
        out.append(kr)
    return out


def key_result_by_id(
    key_results: Sequence[Dict[str, Any]], kr_id: str
) -> Optional[Dict[str, Any]]:
    wanted = (kr_id or "").strip()
    if not wanted:
        return None
    for kr in key_results:
        if kr.get("id") == wanted:
            return kr
    return None


def kr_progress(kr: Dict[str, Any]) -> Optional[float]:
    """Fraction 0–1 toward target, or None if unmeasurable."""
    if not kr.get("measurable"):
        return None
    baseline = _as_float(kr.get("baseline"))
    target = _as_float(kr.get("target"))
    current = _as_float(kr.get("current"), baseline)
    direction = kr.get("direction") or "increase"
    if direction == "maintain":
        if target == 0:
            return 1.0 if current == 0 else 0.0
        delta = abs(current - target) / abs(target)
        return max(0.0, min(1.0, 1.0 - delta))
    span = target - baseline
    if abs(span) < 1e-9:
        return None
    if direction == "decrease":
        span = baseline - target
        moved = baseline - current
        if span <= 0:
            return None
        return max(0.0, min(1.0, moved / span))
    return max(0.0, min(1.0, (current - baseline) / span))


def expected_progress(
    *,
    created_at: Any,
    cycle_end: Any = None,
    now: Optional[datetime] = None,
) -> float:
    """Linear expected progress through the cycle (default 90 days)."""
    start = parse_iso(created_at) or _utcnow()
    end = parse_iso(cycle_end)
    if end is None:
        from datetime import timedelta

        end = start + timedelta(days=90)
    current = now or _utcnow()
    total = (end - start).total_seconds()
    if total <= 0:
        return 1.0
    elapsed = (current - start).total_seconds()
    return max(0.0, min(1.0, elapsed / total))


def kr_health(
    kr: Dict[str, Any],
    *,
    expected: float,
) -> str:
    progress = kr_progress(kr)
    if progress is None:
        return "unmeasured"
    if progress + 0.02 >= expected:
        return "on_track"
    if progress + 0.18 >= expected:
        return "at_risk"
    return "off_track"


def objective_progress(key_results: Sequence[Dict[str, Any]]) -> Optional[float]:
    """Unweighted mean of measurable KRs. None if nothing can be scored."""
    scores = [kr_progress(kr) for kr in key_results]
    measured = [s for s in scores if s is not None]
    if not measured:
        return None
    return sum(measured) / len(measured)


OBJECTIVE_TERMINAL_STATUSES = frozenset({"Final approval (manual)", "Done"})


def objective_achieved(key_results: Sequence[Dict[str, Any]]) -> bool:
    """True only when every KR can be scored and has reached its target."""
    krs = normalize_key_results(key_results)
    if not krs:
        return False
    scores = [kr_progress(kr) for kr in krs]
    if any(score is None for score in scores):
        return False
    return all(score >= 0.999 for score in scores)


def objective_terminal_block_reason(
    ticket: Optional[Dict[str, Any]],
    new_status: str,
    *,
    key_results: Any = None,
) -> Optional[str]:
    """Why an Objective may not enter Final approval or Done, or None if allowed."""
    if not is_objective(ticket):
        return None
    status = (new_status or "").strip()
    if status not in OBJECTIVE_TERMINAL_STATUSES:
        return None
    current_status = ((ticket or {}).get("status") or "").strip()
    if current_status == status:
        return None
    krs = (ticket or {}).get("key_results") if key_results is None else key_results
    if objective_achieved(krs):
        return None
    return (
        "This Objective stays in In Progress until every Key Result has reached its target."
    )


def cycle_end_for(cycle: str, *, created_at: Any = None) -> Optional[str]:
    text = (cycle or "").strip().upper()
    match = re.match(r"^(\d{4})-Q([1-4])$", text)
    if match:
        year = int(match.group(1))
        quarter = int(match.group(2))
        month = quarter * 3
        last_day = {3: 31, 6: 30, 9: 30, 12: 31}[month]
        return f"{year}-{month:02d}-{last_day:02d}T23:59:59+00:00"
    start = parse_iso(created_at)
    if start:
        from datetime import timedelta

        return (start + timedelta(days=90)).isoformat()
    return None


def annotate_key_result(
    kr: Dict[str, Any],
    *,
    expected: float,
    child_tickets: Sequence[Dict[str, Any]] = (),
) -> Dict[str, Any]:
    item = dict(kr)
    progress = kr_progress(item)
    health = kr_health(item, expected=expected)
    done = [
        t
        for t in child_tickets
        if str(t.get("status") or "").strip().lower() == "done"
    ]
    open_items = [
        t
        for t in child_tickets
        if str(t.get("status") or "").strip().lower() != "done"
    ]
    activity_without_outcome = (
        health in {"off_track", "at_risk", "unmeasured"}
        and (progress or 0) < 0.12
        and len(done) >= 3
    )
    item["progress"] = None if progress is None else round(progress, 3)
    item["expected_progress"] = round(expected, 3)
    item["health"] = health
    item["linked_open"] = len(open_items)
    item["linked_done"] = len(done)
    item["activity_without_outcome"] = activity_without_outcome
    return item
