"""Unit tests for heartbeat cron helpers and store."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_ENABLED", "true")

from bigas.heartbeats import (
    JOB_MANIFEST,
    _cron_matches,
    cron_interval_seconds,
    cron_next_after,
    execute_scheduled_job,
    format_interval,
    missed_heartbeat_needs,
)
from bigas.heartbeats_store import get_heartbeats_store, record_job_run, reset_heartbeats_store_for_tests


@pytest.fixture(autouse=True)
def _memory_store():
    reset_heartbeats_store_for_tests()
    yield
    reset_heartbeats_store_for_tests()


def test_manifest_has_six_scheduler_jobs():
    assert len(JOB_MANIFEST) == 6


def test_weekly_monday_cron_next_run():
    tz = ZoneInfo("Europe/Stockholm")
    after = datetime(2026, 12, 7, 8, 0, tzinfo=tz)  # Monday
    nxt = cron_next_after("0 9 * * 1", tz, after)
    assert nxt.weekday() == 0  # Monday in Python (0=Mon when using weekday())
    assert nxt.hour == 9 and nxt.minute == 0


def test_cron_dom_and_dow_use_or_when_both_restricted():
    tz = ZoneInfo("Europe/Stockholm")
    # Tuesday the 1st: day-of-month matches, Monday does not.
    dec1 = datetime(2026, 12, 1, 9, 0, tzinfo=tz)
    assert dec1.weekday() == 1
    assert _cron_matches("0 9 1 * 1", dec1) is True
    # Monday the 7th: day-of-week matches, the 1st does not.
    dec7 = datetime(2026, 12, 7, 9, 0, tzinfo=tz)
    assert dec7.weekday() == 0
    assert _cron_matches("0 9 1 * 1", dec7) is True
    # Tuesday the 8th: neither field matches.
    dec8 = datetime(2026, 12, 8, 9, 0, tzinfo=tz)
    assert _cron_matches("0 9 1 * 1", dec8) is False
    # A star in either field stays AND.
    assert _cron_matches("0 9 * * 1", dec8) is False
    assert _cron_matches("0 9 * * 1", dec7) is True
    assert _cron_matches("0 9 1 * *", dec1) is True
    assert _cron_matches("0 9 1 * *", dec7) is False
    # Review example: days 1-7 or Monday. Sunday is 0 and 7.
    assert _cron_matches("0 9 1-7 * 1", datetime(2026, 12, 2, 9, 0, tzinfo=tz)) is True
    assert _cron_matches("0 9 1-7 * 1", dec8) is False
    sunday = datetime(2026, 12, 6, 9, 0, tzinfo=tz)
    assert sunday.weekday() == 6
    assert _cron_matches("0 9 15 * 0", sunday) is True
    assert _cron_matches("0 9 15 * 7", sunday) is True
    fifteenth = datetime(2026, 12, 15, 9, 0, tzinfo=tz)
    assert _cron_matches("0 9 15 * 0", fifteenth) is True


def test_cron_next_respects_dom_or_dow():
    tz = ZoneInfo("Europe/Stockholm")
    after = datetime(2026, 12, 8, 9, 0, tzinfo=tz)
    nxt = cron_next_after("0 9 1 * 1", tz, after)
    assert nxt == datetime(2026, 12, 14, 9, 0, tzinfo=tz)


def test_cron_interval_weekly():
    tz = ZoneInfo("Europe/Stockholm")
    gap = cron_interval_seconds("0 9 * * 1", tz)
    assert gap == 7 * 24 * 3600


def test_format_interval_hours():
    assert format_interval(14400) == "Every 4 h"


def test_record_job_and_disabled_skip():
    from app import create_app

    app = create_app()
    with app.app_context():
        record_job_run("bigas-monday-okr-pulse", "success")
        row = get_heartbeats_store().get("bigas-monday-okr-pulse")
        assert row["last_status"] == "success"
        get_heartbeats_store().set_enabled("bigas-monday-okr-pulse", False)

        seen = {"ran": False}

        def view():
            seen["ran"] = True
            return {"ok": True}

        resp = execute_scheduled_job("bigas-monday-okr-pulse", view)
        assert resp[1] == 200
        assert seen["ran"] is False
        row = get_heartbeats_store().get("bigas-monday-okr-pulse")
        assert row["last_status"] == "skipped"


def test_missed_heartbeat_warning(monkeypatch):
    from bigas.gateway import service as gw

    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "on")
    agent, _token = gw.connect_agent("grok-test", "look", created_by="test")
    gw.update_agent(agent["id"], role="Poll Ready", heartbeat_interval_sec=3600)
  # three hours ago
    stale = datetime.now(timezone.utc).timestamp() - 3 * 3600
    from bigas.gateway.store import get_gateway_store

    store = get_gateway_store()
    updated = store.get_agent(agent["id"]) or {}
    updated["last_used_at"] = stale
    store.put_agent(updated)

    items = missed_heartbeat_needs()
    ids = {item["entity_id"] for item in items}
    assert agent["id"] in ids


def test_no_warning_without_prior_run(monkeypatch):
    from bigas.gateway import service as gw

    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "on")
    agent, _token = gw.connect_agent("grok-fresh", "look", created_by="test")
    gw.update_agent(agent["id"], heartbeat_interval_sec=3600)
    items = missed_heartbeat_needs()
    assert agent["id"] not in {item["entity_id"] for item in items}