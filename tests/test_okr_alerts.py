"""Off-pace OKR alert delivery (BIG-226)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
import pytest

os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")

from bigas.okr.alerts import (
    format_off_pace_question,
    process_off_pace_alerts,
    should_dispatch_channels,
)
from bigas.okr.forecast import calculate_kr_forecast
from bigas.okr.plan import heuristic_revenue_currents
from bigas.tickets import store as ticket_store_module
from bigas.tickets.store import get_ticket_store


@pytest.fixture(autouse=True)
def _reset_store(monkeypatch):
    for key in ("USE_INTERNAL_BOARD",):
        monkeypatch.delenv(key, raising=False)
    ticket_store_module._store = None
    yield
    ticket_store_module._store = None


def test_alert_copy_exact_question():
    end = datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
    text = format_off_pace_question(
        projected_value=4,
        target_value=10,
        cycle_end=end,
        unit="customers",
    )
    assert "At the current rate you reach 4 of target by 31 Dec." in text
    assert "Change strategy or rescope?" in text


def test_dedup_skips_second_dispatch_within_cooldown():
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    kr = {
        "id": "kr-1",
        "measurable": True,
        "baseline": 0,
        "current": 3,
        "target": 10,
        "last_off_pace_alert_at": (now - timedelta(days=2)).isoformat(),
        "last_off_pace_projected": 4.0,
    }
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    end = datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
    forecast = calculate_kr_forecast(
        kr,
        start_date=start.isoformat(),
        end_date=end.isoformat(),
        now=now,
    )
    assert forecast is not None
    assert not should_dispatch_channels(kr, forecast=forecast, now=now)


def test_gpww17_integration_customer_count_and_channels(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL_PRODUCT", "https://discord.test/hook")
    store = get_ticket_store()
    board = store.create_board("dev-user", name="GPWW", project_key="GPWW")
    created = (datetime(2026, 10, 1, tzinfo=timezone.utc)).isoformat()
    objective = store.create_ticket(
        board["board_id"],
        title="10 paying customers before the end of the year",
        issue_type="Objective",
        status="In Progress (AI)",
        okr_cycle="2026-Q4",
        key_results=[
            {
                "id": "kr-pay",
                "title": "Paying customers",
                "metric": "paying customers",
                "unit": "customers",
                "baseline": 0,
                "target": 10,
                "current": 1,
                "source": "store",
                "measurable": True,
            }
        ],
    )
    store.update_ticket(objective["ticket_id"], created_at=created)
    objective = store.get_ticket(objective["ticket_id"]) or objective
    objective["key"] = "GPWW-17"

    revenue_block = {
        "store": {
            "status": "ok",
            "data": {"paying_customers": 3, "paid_orders": 5},
        }
    }
    updates = heuristic_revenue_currents(
        objective["key_results"],
        json.dumps(revenue_block),
    )
    assert updates and updates[0]["current"] == 3.0

    krs = [dict(objective["key_results"][0])]
    krs[0]["current"] = 3

    discord_posts: list[str] = []

    def _fake_discord(msg: str) -> bool:
        discord_posts.append(msg)
        return True

    fixed_now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    result = process_off_pace_alerts(
        objective,
        krs,
        store=store,
        now=fixed_now,
        post_discord_fn=_fake_discord,
    )
    assert result["alerts"]
    assert result["key_results"][0]["last_off_pace_alert_at"] == "2026-12-01T12:00:00Z"
    body = result["alerts"][0]["blocks"][0]["body"]
    assert "At the current rate you reach" in body
    assert "31 Dec" in body
    assert "Change strategy or rescope?" in body
    options = result["alerts"][0]["blocks"][0]["options"]
    assert 1 <= len(options) <= 3
    assert discord_posts
    assert discord_posts[0] == body

    comments = store.list_comments(objective["ticket_id"])
    assert any("Off-pace OKR" in (c.get("body") or "") for c in comments)

    # Objective targets unchanged
    refreshed = store.get_ticket(objective["ticket_id"])
    assert refreshed["key_results"][0]["target"] == 10
    assert refreshed["key_results"][0]["baseline"] == 0

    second = process_off_pace_alerts(
        objective,
        result["key_results"],
        store=store,
        now=fixed_now + timedelta(hours=1),
        post_discord_fn=_fake_discord,
    )
    assert not second["dispatched"]


def test_engine_merges_only_alert_stamps():
    from bigas.okr.engine import _merge_off_pace_stamps

    existing = [
        {
            "id": "kr-pay",
            "title": "Paying customers",
            "current": 3,
            "ai_note": "store refresh",
            "progress": 0.3,
            "health": "at_risk",
        },
        {"id": "kr-other", "title": "Untouched", "custom_flag": True},
    ]
    stamped = [
        {
            "id": "kr-pay",
            "title": "Paying customers",
            "current": 3,
            "progress": 0.99,
            "health": "off_track",
            "linked_open": 4,
            "last_off_pace_alert_at": "2026-12-01T12:00:00Z",
            "last_off_pace_projected": 4.2,
        }
    ]
    merged = _merge_off_pace_stamps(existing, stamped)
    assert merged[0]["last_off_pace_alert_at"] == "2026-12-01T12:00:00Z"
    assert merged[0]["last_off_pace_projected"] == 4.2
    assert merged[0]["ai_note"] == "store refresh"
    assert merged[0]["progress"] == 0.3
    assert merged[0]["health"] == "at_risk"
    assert "linked_open" not in merged[0]
    assert merged[1] == existing[1]
