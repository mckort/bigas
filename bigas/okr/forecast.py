"""End-of-cycle KR forecasting and off-pace window detection (BIG-226)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from bigas.okr.model import parse_iso

_OFF_PACE_MAX_REMAINING_DAYS = 30
_OFF_PACE_MAX_REMAINING_FRACTION = 0.25
# 5% maintenance band, but never tighter than this absolute delta.
# A target near zero (0, 0.001, a small negative margin) would otherwise
# turn float noise into a miss via division.
_MAINTAIN_RELATIVE_BAND = 0.05
_MAINTAIN_MIN_ABS_DELTA = 1e-4


@dataclass(frozen=True)
class ForecastResult:
    projected_value: float
    rate_per_day: float
    elapsed_days: float
    remaining_days: float
    total_days: float
    cycle_end: datetime
    misses_target: bool
    in_alert_window: bool


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _forecast_misses_target(
    *,
    projected: float,
    target: float,
    baseline: float,
    direction: str,
) -> bool:
    direction = (direction or "increase").strip().lower()
    if direction == "decrease":
        return projected > target + 1e-9
    if direction == "maintain":
        # Symmetric band, including negative targets. The absolute floor
        # stops a tiny target from flagging a negligible delta.
        delta = abs(projected - target)
        band = max(abs(target) * _MAINTAIN_RELATIVE_BAND, _MAINTAIN_MIN_ABS_DELTA)
        return delta > band
    # increase (default)
    return projected + 1e-9 < target


def _in_alert_window(*, remaining_days: float, total_days: float) -> bool:
    if remaining_days <= 0:
        return False
    if remaining_days <= _OFF_PACE_MAX_REMAINING_DAYS:
        return True
    if total_days <= 0:
        return False
    return (remaining_days / total_days) <= _OFF_PACE_MAX_REMAINING_FRACTION


def calculate_kr_forecast(
    kr: Dict[str, Any],
    *,
    start_date: Any,
    end_date: Any,
    now: Optional[datetime] = None,
) -> Optional[ForecastResult]:
    """Linear run-rate projection to cycle end.

    None when the KR cannot be scored, or when the cycle has not started
    (elapsed time is zero) so a run-rate cannot be determined yet.
    """
    if not kr.get("measurable"):
        return None
    start = parse_iso(start_date)
    end = parse_iso(end_date)
    if start is None or end is None:
        return None
    start = _ensure_utc(start)
    end = _ensure_utc(end)
    current = _ensure_utc(now or datetime.now(timezone.utc))
    if end <= start:
        return None

    baseline = _as_float(kr.get("baseline"))
    current_val = _as_float(kr.get("current"), baseline)
    target = _as_float(kr.get("target"))
    direction = str(kr.get("direction") or "increase")

    elapsed_s = max(0.0, (min(current, end) - start).total_seconds())
    remaining_s = max(0.0, (end - max(current, start)).total_seconds())
    total_s = max(1.0, (end - start).total_seconds())
    elapsed_days = elapsed_s / 86400.0
    remaining_days = remaining_s / 86400.0
    total_days = total_s / 86400.0

    if elapsed_s <= 0:
        # start >= current: dividing by elapsed time is undefined, and a
        # zero rate would project "no progress" into a short cycle's alert
        # window before any work can happen.
        return None
    rate_per_day = (current_val - baseline) / elapsed_days
    projected = current_val + rate_per_day * remaining_days

    misses = _forecast_misses_target(
        projected=projected,
        target=target,
        baseline=baseline,
        direction=direction,
    )
    window = _in_alert_window(remaining_days=remaining_days, total_days=total_days)
    return ForecastResult(
        projected_value=projected,
        rate_per_day=rate_per_day,
        elapsed_days=elapsed_days,
        remaining_days=remaining_days,
        total_days=total_days,
        cycle_end=end,
        misses_target=misses,
        in_alert_window=window,
    )


def is_off_pace(forecast: ForecastResult) -> bool:
    """Alert when the forecast misses the KR target inside the end-of-cycle window."""
    return bool(forecast.misses_target and forecast.in_alert_window)
