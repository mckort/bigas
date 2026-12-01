"""Weekly AI journey estimates for Key Results with source=ai."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from bigas.okr.model import _as_float, normalize_key_results
from bigas.okr.research import _extract_json_object

logger = logging.getLogger(__name__)

AI_SOURCE = "ai"

# Built-in boards finish on "Done". Other boards use Closed / Resolved, or a
# labelled column such as "Done (AI)".
_COMPLETED_STATUSES = frozenset(
    {"done", "closed", "resolved", "completed", "shipped"}
)

_SYSTEM = (
    "You estimate Key Result progress for an AI-agent-driven company. "
    "Only score KRs listed in the request. Judge how far the journey has come "
    "from baseline toward target using linked board work (Done vs open), "
    "objective context, and the evidence pack. "
    "Do not invent GA4, Stripe, store, or Accounted figures. "
    "When evidence is thin, be conservative (lower current). "
    "Return JSON only — no markdown fences, no preamble.\n"
    "Shape: {\"updates\":[{\"id\":\"kr-…\",\"current\":number,\"ai_note\":\"short why\"}]}\n"
    "Include one update per requested KR id. current is on the KR metric scale "
    "(journey KRs are usually 0→100). ai_note under 40 words."
)


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ai_key_results(key_results: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for kr in normalize_key_results(key_results):
        if not kr.get("measurable"):
            continue
        if str(kr.get("source") or "").strip().lower() != AI_SOURCE:
            continue
        out.append(kr)
    return out


def _clamp_current(kr: Dict[str, Any], current: float) -> float:
    baseline = _as_float(kr.get("baseline"))
    target = _as_float(kr.get("target"))
    lo = min(baseline, target)
    hi = max(baseline, target)
    if abs(hi - lo) < 1e-9:
        return baseline
    return max(lo, min(hi, current))


def _is_completed_status(status: Any) -> bool:
    text = str(status or "").strip().lower()
    if text in _COMPLETED_STATUSES:
        return True
    return text.startswith("done ") or text.startswith("done(")


def _child_summary(
    children: Sequence[Dict[str, Any]],
    *,
    kr_id: str,
) -> Dict[str, Any]:
    rows = [t for t in children if str(t.get("parent_kr_id") or "").strip() == kr_id]
    done = [t for t in rows if _is_completed_status(t.get("status"))]
    open_items = [t for t in rows if not _is_completed_status(t.get("status"))]

    def _line(t: Dict[str, Any]) -> str:
        key = str(t.get("key") or "").strip() or "?"
        title = str(t.get("title") or "").strip() or "(no title)"
        status = str(t.get("status") or "").strip() or "?"
        return f"{key} [{status}] {title}"

    return {
        "done_count": len(done),
        "open_count": len(open_items),
        "done": [_line(t) for t in done[:12]],
        "open": [_line(t) for t in open_items[:12]],
    }


def _evidence_excerpt(evidence: Optional[Dict[str, str]], *, max_chars: int = 3500) -> str:
    if not evidence:
        return "(no evidence pack)"
    parts: List[str] = []
    used = 0
    for key in ("board", "github", "site", "ga4", "revenue", "brand", "cycle"):
        text = str(evidence.get(key) or "").strip()
        if not text:
            continue
        chunk = f"## {key}\n{text}"
        if used + len(chunk) > max_chars:
            remain = max_chars - used
            if remain > 80:
                parts.append(chunk[:remain] + "…")
            break
        parts.append(chunk)
        used += len(chunk)
    return "\n\n".join(parts) if parts else "(no evidence pack)"


def build_ai_estimate_payload(
    ticket: Dict[str, Any],
    key_results: Sequence[Dict[str, Any]],
    evidence: Optional[Dict[str, str]],
    children: Sequence[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Structured prompt payload, or None when there is nothing to estimate."""
    targets = _ai_key_results(key_results)
    if not targets:
        return None
    krs_payload = []
    for kr in targets:
        kr_id = str(kr.get("id") or "")
        krs_payload.append(
            {
                "id": kr_id,
                "title": kr.get("title"),
                "metric": kr.get("metric"),
                "unit": kr.get("unit") or "",
                "baseline": kr.get("baseline"),
                "target": kr.get("target"),
                "current": kr.get("current"),
                "direction": kr.get("direction") or "increase",
                "linked_work": _child_summary(children, kr_id=kr_id),
            }
        )
    return {
        "objective": {
            "key": ticket.get("key") or "",
            "title": ticket.get("title") or "",
            "description": (ticket.get("description") or "")[:2000],
            "cycle": ticket.get("okr_cycle") or "",
        },
        "key_results": krs_payload,
        "evidence": _evidence_excerpt(evidence),
    }


def parse_ai_estimate_response(
    raw: Any,
    *,
    key_results: Sequence[Dict[str, Any]],
    now: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Validate LLM JSON into apply_current_updates-compatible rows."""
    targets = {str(kr.get("id") or ""): kr for kr in _ai_key_results(key_results)}
    if not targets:
        return []
    try:
        if isinstance(raw, dict):
            parsed = raw
        else:
            parsed = _extract_json_object(str(raw or ""))
    except (TypeError, ValueError, json.JSONDecodeError):
        logger.warning("AI KR estimate response was not valid JSON")
        return []
    items = parsed.get("updates")
    if not isinstance(items, list):
        return []
    ts = now or _utcnow_iso()
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        kr_id = str(item.get("id") or "").strip()
        if not kr_id or kr_id not in targets or kr_id in seen:
            continue
        if "current" not in item:
            continue
        # bool is a subclass of int; float(True) would become 1.0.
        if isinstance(item.get("current"), bool):
            continue
        try:
            current = float(item["current"])
        except (TypeError, ValueError):
            continue
        if current != current:  # NaN
            continue
        kr = targets[kr_id]
        current = _clamp_current(kr, current)
        update: Dict[str, Any] = {
            "id": kr_id,
            "current": current,
            "source": AI_SOURCE,
            "updated_at": ts,
        }
        note = str(item.get("ai_note") or "").strip()
        if note:
            update["ai_note"] = note[:400]
        out.append(update)
        seen.add(kr_id)
    return out


def estimate_ai_kr_currents(
    ticket: Dict[str, Any],
    key_results: Sequence[Dict[str, Any]],
    evidence: Optional[Dict[str, str]] = None,
    children: Sequence[Dict[str, Any]] = (),
    *,
    llm: Any = None,
) -> List[Dict[str, Any]]:
    """Ask the LLM for journey currents on source=ai KRs. Empty if none or on failure."""
    payload = build_ai_estimate_payload(ticket, key_results, evidence, children)
    if not payload:
        return []
    client = llm
    model_name = "injected"
    try:
        if client is None:
            from bigas.llm.factory import get_llm_client

            client, model_name = get_llm_client(feature="okr_ai_estimate")
        messages = [
            {"role": "system", "content": _SYSTEM},
            {
                "role": "user",
                "content": (
                    "Estimate current for each Key Result below.\n\n"
                    + json.dumps(payload, ensure_ascii=False, indent=2)
                ),
            },
        ]
        raw = client.complete(messages=messages, max_tokens=1024, temperature=0.2)
        updates = parse_ai_estimate_response(raw, key_results=key_results)
        if updates:
            logger.info(
                "AI KR estimate for %s model=%s updated=%s",
                ticket.get("key") or "?",
                model_name,
                len(updates),
            )
        return updates
    except Exception:
        logger.warning(
            "AI KR estimate failed for %s",
            ticket.get("key") or "?",
            exc_info=True,
        )
        return []
