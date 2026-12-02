"""Unit tests for OKR run-rate forecasting (BIG-226)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bigas.okr.forecast import _forecast_misses_target, calculate_kr_forecast, is_off_pace


def _kr(**overrides):
    base = {
        "id": "kr-test",
        "title": "Paying customers",
        "measurable": True,
        "baseline": 0,
        "target": 10,
        "current": 5,
        "direction": "increase",
    }
    base.update(overrides)
    return base


def _dates(*, total_days: int = 120, remaining_days: int = 20):
    end = datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
    start = end - timedelta(days=total_days)
    now = end - timedelta(days=remaining_days)
    return start.isoformat(), end.isoformat(), now


def test_on_pace_no_alert():
    start, end, now = _dates(total_days=100, remaining_days=40)
    kr = _kr(baseline=0, current=8, target=10)
    forecast = calculate_kr_forecast(kr, start_date=start, end_date=end, now=now)
    assert forecast is not None
    assert forecast.projected_value >= 10
    assert not is_off_pace(forecast)


def test_off_pace_early_cycle_no_alert():
    start, end, now = _dates(total_days=120, remaining_days=60)
    kr = _kr(baseline=0, current=2, target=10)
    forecast = calculate_kr_forecast(kr, start_date=start, end_date=end, now=now)
    assert forecast is not None
    assert forecast.misses_target
    assert not forecast.in_alert_window
    assert not is_off_pace(forecast)


def test_off_pace_within_thirty_days():
    start, end, now = _dates(total_days=120, remaining_days=25)
    kr = _kr(baseline=0, current=3, target=10)
    forecast = calculate_kr_forecast(kr, start_date=start, end_date=end, now=now)
    assert forecast is not None
    assert forecast.misses_target
    assert forecast.in_alert_window
    assert is_off_pace(forecast)


def test_off_pace_within_twenty_five_percent():
    start, end, now = _dates(total_days=100, remaining_days=24)
    kr = _kr(baseline=0, current=1, target=10)
    forecast = calculate_kr_forecast(kr, start_date=start, end_date=end, now=now)
    assert forecast is not None
    assert forecast.remaining_days <= 30 or forecast.remaining_days / forecast.total_days <= 0.25
    assert is_off_pace(forecast)


def test_boundary_exactly_thirty_days_remaining():
    start, end, now = _dates(total_days=90, remaining_days=30)
    kr = _kr(baseline=0, current=2, target=10)
    forecast = calculate_kr_forecast(kr, start_date=start, end_date=end, now=now)
    assert forecast is not None
    assert forecast.in_alert_window


def test_decrease_metric_misses_when_projected_above_target():
    start, end, now = _dates(total_days=90, remaining_days=10)
    kr = _kr(
        baseline=100,
        current=40,
        target=10,
        direction="decrease",
        title="P95 latency (ms)",
    )
    forecast = calculate_kr_forecast(kr, start_date=start, end_date=end, now=now)
    assert forecast is not None
    assert forecast.projected_value > 10
    assert forecast.misses_target
    assert is_off_pace(forecast)


def test_unstarted_cycle_has_no_forecast():
    """Velocity is undefined at or before cycle start, including a short cycle."""
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    end = datetime(2026, 12, 15, tzinfo=timezone.utc)
    kr = _kr(baseline=0, current=0, target=10)
    at_start = calculate_kr_forecast(
        kr,
        start_date=start.isoformat(),
        end_date=end.isoformat(),
        now=start,
    )
    before_start = calculate_kr_forecast(
        kr,
        start_date=start.isoformat(),
        end_date=end.isoformat(),
        now=start - timedelta(days=1),
    )
    assert at_start is None
    assert before_start is None


def test_maintain_band_is_symmetric_and_has_absolute_floor():
    assert not _forecast_misses_target(
        projected=10.4, target=10, baseline=10, direction="maintain"
    )
    assert _forecast_misses_target(
        projected=10.6, target=10, baseline=10, direction="maintain"
    )
    assert not _forecast_misses_target(
        projected=-10.4, target=-10, baseline=-10, direction="maintain"
    )
    assert _forecast_misses_target(
        projected=-11, target=-10, baseline=-10, direction="maintain"
    )
    # 5% of 0.001 is 5e-5, under the absolute floor, so this is not a miss.
    assert not _forecast_misses_target(
        projected=0.00105, target=0.001, baseline=0.001, direction="maintain"
    )
    assert _forecast_misses_target(
        projected=0.01, target=0.001, baseline=0.001, direction="maintain"
    )
    assert not _forecast_misses_target(
        projected=0.0, target=0, baseline=0, direction="maintain"
    )
    assert _forecast_misses_target(
        projected=1.0, target=0, baseline=0, direction="maintain"
    )
