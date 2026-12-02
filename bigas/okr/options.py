"""Strategic option lines for off-pace OKR alerts (BIG-226)."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Sequence

from bigas.okr.forecast import ForecastResult

logger = logging.getLogger(__name__)

_OPTION_MIN = 1
_OPTION_MAX = 3


def _format_number(value: float) -> str:
    if abs(value - round(value)) < 1e-6:
        return str(int(round(value)))
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _heuristic_options(
    *,
    objective_title: str,
    kr: Dict[str, Any],
    forecast: ForecastResult,
) -> List[str]:
    title = str(kr.get("title") or kr.get("metric") or "this KR").strip()
    target = float(kr.get("target") or 0)
    projected = forecast.projected_value
    gap = abs(target - projected)
    unit = str(kr.get("unit") or "").strip()
    unit_suffix = f" {unit}" if unit else ""
    objective = (objective_title or "this Objective").strip()
    return [
        (
            f"**Bigger move:** Run one high-leverage bet for “{title}” on {objective} "
            f"(e.g. wholesale push, founder outreach, or a landing page that converts)."
        ),
        (
            f"**Rescope target:** Set the KR target to ~{_format_number(projected)}{unit_suffix} "
            f"for this cycle (gap ~{_format_number(gap)}{unit_suffix} at current pace)."
        ),
        (
            f"**Next cycle:** Park the remaining gap in a new Objective next quarter "
            f"with baseline {_format_number(projected)}{unit_suffix} and a fresh target."
        ),
    ][: _OPTION_MAX]


def _parse_options_from_llm(text: str) -> List[str]:
    body = (text or "").strip()
    if not body:
        return []
    try:
        data = json.loads(body)
        if isinstance(data, list):
            lines = [str(x).strip() for x in data if str(x).strip()]
            return lines[:_OPTION_MAX]
        if isinstance(data, dict):
            raw = data.get("options") or data.get("items")
            if isinstance(raw, list):
                return [str(x).strip() for x in raw if str(x).strip()][: _OPTION_MAX]
    except json.JSONDecodeError:
        pass
    lines: List[str] = []
    for chunk in re.split(r"\n+", body):
        line = chunk.strip()
        line = re.sub(r"^[-*•\d.)]+\s*", "", line)
        if len(line) < 12:
            continue
        lines.append(line)
        if len(lines) >= _OPTION_MAX:
            break
    return lines


def generate_strategic_options(
    *,
    objective_title: str,
    kr: Dict[str, Any],
    forecast: ForecastResult,
    recent_cards: Sequence[Dict[str, Any]] = (),
) -> List[str]:
    """Return 1–3 concrete options (LLM when available, else heuristics)."""
    fallback = _heuristic_options(
        objective_title=objective_title, kr=kr, forecast=forecast
    )
    try:
        from bigas.llm.factory import get_llm_client

        llm, _model = get_llm_client(feature="okr_plan")
        card_lines = [
            f"- {(c.get('key') or '?')}: {(c.get('title') or c.get('summary') or '')[:120]}"
            for c in list(recent_cards)[:8]
        ]
        prompt = (
            "Return JSON only: {\"options\": [\"...\", \"...\"]}\n"
            "Write exactly 3 short bullet options for a founder whose Key Result will miss at cycle end:\n"
            "1) A bigger move (high leverage)\n"
            "2) Rescope the numeric target for this cycle\n"
            "3) A new Objective next cycle\n"
            f"Objective: {objective_title}\n"
            f"Key Result: {kr.get('title')}\n"
            f"Baseline {kr.get('baseline')} → current {kr.get('current')} → target {kr.get('target')} "
            f"{kr.get('unit') or ''}\n"
            f"Projected at cycle end: {forecast.projected_value}\n"
            f"Days remaining: {int(forecast.remaining_days)}\n"
            + ("Recent cards:\n" + "\n".join(card_lines) if card_lines else "")
        )
        raw = (
            llm.complete(
                [
                    {
                        "role": "system",
                        "content": "You write terse founder-facing OKR advice. No preamble.",
                    },
                    {"role": "user", "content": prompt},
                ],
                max_tokens=400,
                temperature=0.3,
            )
            or ""
        ).strip()
        parsed = _parse_options_from_llm(raw)
        if len(parsed) >= _OPTION_MIN:
            return parsed[:_OPTION_MAX]
    except Exception:
        logger.warning("Off-pace option generation failed", exc_info=True)
    return fallback[:_OPTION_MAX]
