"""Off-pace OKR alert formatting, deduplication, and delivery (BIG-226)."""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

from bigas.okr.context import _cycle_window
from bigas.okr.forecast import ForecastResult, calculate_kr_forecast, is_off_pace
from bigas.okr.model import parse_iso
from bigas.okr.options import generate_strategic_options
from bigas.resources.product.jira_automation.config import BIGAS_COMMENT_MARKER

logger = logging.getLogger(__name__)

_COOLDOWN_DAYS = 7
_PROJECTION_DELTA_FRACTION = 0.10


def _format_number(value: float) -> str:
    if abs(value - round(value)) < 1e-6:
        return str(int(round(value)))
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _format_cycle_end(dt: datetime) -> str:
    dt = dt.astimezone(timezone.utc)
    return f"{dt.day} {dt.strftime('%b')}"


def format_off_pace_question(
    *,
    projected_value: float,
    target_value: float,
    cycle_end: datetime,
    unit: str = "",
) -> str:
    _ = target_value, unit  # signature kept for callers / tests
    projected_text = _format_number(projected_value)
    end_label = _format_cycle_end(cycle_end)
    return (
        f"At the current rate you reach {projected_text} of target by {end_label}. "
        "Change strategy or rescope?"
    )


def format_off_pace_alert(
    *,
    objective_key: str,
    kr: Dict[str, Any],
    forecast: ForecastResult,
    options: Sequence[str],
) -> str:
    unit = str(kr.get("unit") or "").strip()
    target = float(kr.get("target") or 0)
    headline = format_off_pace_question(
        projected_value=forecast.projected_value,
        target_value=target,
        cycle_end=forecast.cycle_end,
        unit=unit,
    )
    lines = [
        f"**Off-pace OKR** — {objective_key} · {kr.get('title') or kr.get('metric')}",
        "",
        headline,
        "",
        "**Options (advisory — nothing changes automatically):**",
    ]
    for opt in options:
        lines.append(f"- {opt}")
    return "\n".join(lines)


def _projection_delta_significant(
    *,
    previous: Optional[float],
    current: float,
    target: float,
) -> bool:
    if previous is None:
        return True
    span = abs(target) if abs(target) > 1e-9 else max(abs(current), 1.0)
    return abs(current - previous) / span >= _PROJECTION_DELTA_FRACTION


def should_dispatch_channels(
    kr: Dict[str, Any],
    *,
    forecast: ForecastResult,
    now: Optional[datetime] = None,
) -> bool:
    """Discord + Objective comment: respect cooldown unless projection moved materially."""
    current = _ensure_utc(now or datetime.now(timezone.utc))
    last_at = parse_iso(kr.get("last_off_pace_alert_at"))
    try:
        last_projected = float(kr.get("last_off_pace_projected"))
    except (TypeError, ValueError):
        last_projected = None
    target = float(kr.get("target") or 0)
    if last_at is None:
        return True
    last_at = _ensure_utc(last_at)
    days_since = (current - last_at).total_seconds() / 86400.0
    if days_since >= _COOLDOWN_DAYS:
        return True
    return _projection_delta_significant(
        previous=last_projected,
        current=forecast.projected_value,
        target=target,
    )


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _mark_kr_alerted(
    kr: Dict[str, Any],
    forecast: ForecastResult,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    out = dict(kr)
    stamp = _ensure_utc(now or datetime.now(timezone.utc)).replace(microsecond=0)
    out["last_off_pace_alert_at"] = stamp.isoformat().replace("+00:00", "Z")
    out["last_off_pace_projected"] = round(forecast.projected_value, 4)
    return out


def collect_off_pace_krs(
    ticket: Dict[str, Any],
    key_results: Sequence[Dict[str, Any]],
    *,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    window = _cycle_window(ticket)
    start = window.get("start")
    end = window.get("end")
    out: List[Dict[str, Any]] = []
    for kr in key_results:
        forecast = calculate_kr_forecast(
            kr,
            start_date=start,
            end_date=end,
            now=now,
        )
        if forecast is None or not is_off_pace(forecast):
            continue
        out.append({"kr": kr, "forecast": forecast})
    return out


def post_off_pace_to_objective(
    store,
    ticket_id: str,
    body: str,
) -> None:
    store.add_comment(
        ticket_id,
        f"{BIGAS_COMMENT_MARKER} {body}",
        author_name="Bigas",
    )


def post_off_pace_to_discord(message: str) -> bool:
    from bigas.discord_webhook import post_long_to_discord
    from bigas.resources.product.jira_automation.config import JiraAutomationConfig

    url = (os.environ.get(JiraAutomationConfig.from_env().discord_pm_env) or "").strip()
    if not url:
        logger.info("Off-pace alert skipped Discord (no PM webhook)")
        return False
    post_long_to_discord(
        url,
        message,
        chat_agent_id="product",
        chat_metadata={"source": "okr_off_pace"},
        mirror_chat=True,
    )
    return True


def format_off_pace_pulse_section(alerts: Sequence[Dict[str, Any]]) -> str:
    if not alerts:
        return ""
    lines = [
        "",
        "**Off-pace OKR warnings** (forecast misses target; cycle nearly over)",
        "",
    ]
    for item in alerts:
        ticket = item.get("ticket") or {}
        key = ticket.get("key") or "?"
        for block in item.get("blocks") or []:
            kr = block.get("kr") or {}
            forecast: ForecastResult = block["forecast"]
            options = block.get("options") or []
            unit = str(kr.get("unit") or "").strip()
            headline = format_off_pace_question(
                projected_value=forecast.projected_value,
                target_value=float(kr.get("target") or 0),
                cycle_end=forecast.cycle_end,
                unit=unit,
            )
            lines.append(f"- **{key}** · {kr.get('title')}: {headline}")
            for opt in options[:3]:
                lines.append(f"  - {opt}")
    return "\n".join(lines)


def process_off_pace_alerts(
    ticket: Dict[str, Any],
    key_results: Sequence[Dict[str, Any]],
    *,
    store,
    children: Optional[Sequence[Dict[str, Any]]] = None,
    now: Optional[datetime] = None,
    post_comment: bool = True,
    post_discord: bool = True,
    post_discord_fn: Optional[Callable[[str], bool]] = None,
) -> Dict[str, Any]:
    """Evaluate measurable KRs; advisory alerts only (no Objective field mutations except dedup stamps on KRs)."""
    ticket_id = str(ticket.get("ticket_id") or "").strip()
    objective_key = str(ticket.get("key") or "").strip()
    hits = collect_off_pace_krs(ticket, key_results, now=now)
    if not hits:
        return {"alerts": [], "key_results": list(key_results), "dispatched": []}

    krs = [dict(kr) for kr in key_results]
    by_id = {kr.get("id"): kr for kr in krs}
    dispatched: List[str] = []
    blocks: List[Dict[str, Any]] = []
    discord_fn = post_discord_fn or post_off_pace_to_discord

    for hit in hits:
        kr = dict(hit["kr"])
        kr_id = kr.get("id")
        forecast: ForecastResult = hit["forecast"]
        options = generate_strategic_options(
            objective_title=str(ticket.get("title") or ""),
            kr=kr,
            forecast=forecast,
            recent_cards=list(children or []),
        )
        body = format_off_pace_alert(
            objective_key=objective_key,
            kr=kr,
            forecast=forecast,
            options=options,
        )
        blocks.append({"kr": kr, "forecast": forecast, "options": options, "body": body})
        if should_dispatch_channels(kr, forecast=forecast, now=now):
            if post_comment and ticket_id:
                post_off_pace_to_objective(store, ticket_id, body)
            if post_discord:
                try:
                    if discord_fn(body):
                        dispatched.append("discord")
                except Exception:
                    logger.warning("Off-pace Discord post failed for %s", objective_key, exc_info=True)
            dispatched.append(f"kr:{kr_id}")
            if kr_id and kr_id in by_id:
                by_id[kr_id] = _mark_kr_alerted(by_id[kr_id], forecast, now)

    updated = [by_id.get(k.get("id"), k) for k in krs]
    alert_payload = {
        "ticket": {
            "key": objective_key,
            "title": ticket.get("title"),
            "ticket_id": ticket_id,
        },
        "blocks": blocks,
    }
    return {
        "alerts": [alert_payload] if blocks else [],
        "key_results": updated,
        "dispatched": dispatched,
    }
