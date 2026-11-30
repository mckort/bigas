"""OKR Cloud Scheduler endpoints and card cap (BIG-228)."""

from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")

from app import create_app
from bigas.okr.engine import pulse_in_progress_objectives, run_okr_in_progress
from bigas.okr.scheduled import (
    _parse_card_cap,
    default_weekly_card_cap,
    run_monthly_okr_research_batch,
)
from bigas.okr.scoreboard import clear_okr_scoreboard_cache
from bigas.tickets import store as ticket_store_module
from tests.test_okr_pulse import USER, _seed_objective


@pytest.fixture(autouse=True)
def _reset_stores(monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("BIGAS_ACCESS_MODE", "open")
    ticket_store_module._store = None
    clear_okr_scoreboard_cache()
    yield
    ticket_store_module._store = None
    clear_okr_scoreboard_cache()


@pytest.fixture
def client():
    app = create_app()
    app.config["TESTING"] = True
    app.config["BIGAS_ACCESS_MODE"] = "open"
    with app.test_client() as c:
        yield c


def test_default_weekly_card_cap_from_env(monkeypatch):
    monkeypatch.delenv("BIGAS_OKR_WEEKLY_CARD_CAP", raising=False)
    assert default_weekly_card_cap() == 3
    monkeypatch.setenv("BIGAS_OKR_WEEKLY_CARD_CAP", "5")
    assert default_weekly_card_cap() == 5
    monkeypatch.setenv("BIGAS_OKR_WEEKLY_CARD_CAP", "0")
    assert default_weekly_card_cap() == 0
    monkeypatch.setenv("BIGAS_OKR_WEEKLY_CARD_CAP", "-1")
    assert default_weekly_card_cap() == 3


def test_parse_card_cap_rejects_bool_and_non_integer():
    assert _parse_card_cap({"card_cap": 0}) == 0
    assert _parse_card_cap({"card_cap": "2"}) == 2
    with pytest.raises(ValueError, match="non-negative integer"):
        _parse_card_cap({"card_cap": True})
    with pytest.raises(ValueError, match="non-negative integer"):
        _parse_card_cap({"card_cap": False})
    with pytest.raises(ValueError, match="non-negative integer"):
        _parse_card_cap({"card_cap": 2.5})


def test_run_okr_in_progress_create_tasks_false_opens_nothing(monkeypatch):
    ticket = {
        "ticket_id": "t1",
        "key": "GPWW-17",
        "board_id": "b1",
        "title": "Grow",
        "created_at": "2026-11-01T00:00:00+00:00",
        "okr_cycle": "2026-Q4",
        "key_results": [
            {
                "id": "kr-sess",
                "title": "Sessions",
                "measurable": True,
                "baseline": 1,
                "target": 10,
                "current": 2,
            }
        ],
        "status": "In Progress (AI)",
    }
    monkeypatch.setattr("bigas.okr.loop.llm_supports_tools", lambda _c: False)
    monkeypatch.setattr("bigas.okr.context.gather_okr_evidence", lambda _t: {"ga4": ""})
    result = run_okr_in_progress(ticket, create_tasks=False, card_cap=0)
    assert result.get("tasks_created") == []


def test_pulse_in_progress_objectives_global_card_cap(monkeypatch):
    _seed_objective()
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    for ticket in store.list_tickets_for_user(USER):
        if ticket.get("issue_type") == "Objective":
            store.update_ticket(ticket["ticket_id"], status="In Progress (AI)")

    calls = []

    def fake_in_progress(ticket, *, create_tasks=True, card_cap=None):
        calls.append(card_cap)
        return {
            "ok": True,
            "issue_key": ticket.get("key"),
            "tasks_created": [{"key": "GPWW-99"}] if card_cap not in (0, None) else [],
        }

    monkeypatch.setattr("bigas.okr.engine.run_okr_in_progress", fake_in_progress)
    pulse_in_progress_objectives(user_id=USER, card_cap=1)
    assert calls == [1]


def test_weekly_okr_plan_endpoint(client, monkeypatch):
    monkeypatch.setattr(
        "bigas.okr.scheduled.run_weekly_okr_plan_batch",
        lambda **kwargs: {
            "ok": True,
            "objectives_processed": 1,
            "cards_opened": 1,
            "results": [{"issue_key": "GPWW-17", "tasks_created": [{"key": "GPWW-40"}]}],
        },
    )
    monkeypatch.setattr(
        "bigas.okr.pulse.publish_weekly_okr_pulse",
        lambda message, **kwargs: {"posted_to_discord": False, "posted_to_chat": False},
    )
    resp = client.post(
        "/mcp/tools/weekly_okr_plan",
        data=json.dumps({"card_cap": 3, "user_id": USER, "post_to_chat": False}),
        content_type="application/json",
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["cards_opened"] == 1
    assert "Weekly OKR plan" in body["message"]


def test_monthly_okr_research_endpoint_skips_wrong_status(client):
    _seed_objective()
    resp = client.post(
        "/mcp/tools/monthly_okr_research",
        data=json.dumps({"user_id": USER}),
        content_type="application/json",
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["objectives_processed"] == 0


def test_weekly_okr_pulse_invalid_card_cap(client):
    resp = client.post(
        "/mcp/tools/weekly_okr_pulse",
        data=json.dumps({"card_cap": -1, "user_id": USER}),
        content_type="application/json",
    )
    assert resp.status_code == 400
    resp = client.post(
        "/mcp/tools/weekly_okr_plan",
        data=json.dumps({"card_cap": True, "user_id": USER}),
        content_type="application/json",
    )
    assert resp.status_code == 400
    assert "non-negative integer" in (resp.get_json() or {}).get("error", "")


def test_weekly_okr_plan_reports_failures_and_safe_keys(client, monkeypatch):
    monkeypatch.setattr(
        "bigas.okr.scheduled.run_weekly_okr_plan_batch",
        lambda **kwargs: {
            "ok": True,
            "objectives_processed": 3,
            "cards_opened": 1,
            "results": [
                {
                    "ok": False,
                    "issue_key": "GPWW-17",
                    "error": "in_progress loop failed",
                    "tasks_created": [],
                },
                {
                    "ok": True,
                    "issue_key": "GPWW-18",
                    "tasks_created": ["GPWW-1", {"key": ""}, {"key": "GPWW-40"}],
                },
                {
                    "ok": True,
                    "issue_key": "GPWW-19",
                    "tasks_created": ["not-a-dict"],
                },
            ],
        },
    )
    monkeypatch.setattr(
        "bigas.okr.pulse.publish_weekly_okr_pulse",
        lambda message, **kwargs: {"posted_to_discord": False, "posted_to_chat": False},
    )
    resp = client.post(
        "/mcp/tools/weekly_okr_plan",
        data=json.dumps({"card_cap": 0, "user_id": USER, "post_to_chat": False}),
        content_type="application/json",
    )
    assert resp.status_code == 200
    message = resp.get_json()["message"]
    assert "GPWW-17: failed (in_progress loop failed)" in message
    assert "GPWW-17: no new cards" not in message
    assert "GPWW-18: opened GPWW-40" in message
    assert "GPWW-19: no new cards" in message
    assert "GPWW-19: opened" not in message


def test_monthly_impact_review_reports_failures(client, monkeypatch):
    monkeypatch.setattr(
        "bigas.okr.scheduled.run_monthly_okr_impact_review_batch",
        lambda **kwargs: {
            "ok": True,
            "objectives_reviewed": 2,
            "results": [
                {
                    "ok": False,
                    "issue_key": "GPWW-17",
                    "error": "impact review failed",
                },
                {"ok": True, "issue_key": "GPWW-18", "briefing": ""},
            ],
        },
    )
    monkeypatch.setattr(
        "bigas.okr.pulse.publish_weekly_okr_pulse",
        lambda message, **kwargs: {"posted_to_discord": False, "posted_to_chat": False},
    )
    resp = client.post(
        "/mcp/tools/monthly_okr_impact_review",
        data=json.dumps(
            {"user_id": USER, "post_to_chat": False, "post_to_discord": False}
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    message = resp.get_json()["message"]
    assert "GPWW-17: failed (impact review failed)" in message
    assert "GPWW-17: refreshed KR currents" not in message
    assert "GPWW-18: refreshed KR currents" in message


def test_monthly_research_matches_research_phase(monkeypatch):
    ticket = {
        "ticket_id": "t-research",
        "key": "GPWW-17",
        "title": "Grow",
        "description": "",
        "status": "Research",
        "issue_type": "Objective",
    }

    class _Store:
        def list_tickets_for_user(self, user_id):
            return [ticket]

        def update_ticket(self, ticket_id, **fields):
            return {**ticket, **fields}

    class _Research:
        key_results: list = []
        briefing = "Refreshed."
        research_markdown = "notes"
        model = "test"

    monkeypatch.setattr("bigas.okr.scheduled.get_ticket_store", lambda: _Store())
    monkeypatch.setattr("bigas.okr.scheduled.run_okr_research", lambda _ticket: _Research())
    result = run_monthly_okr_research_batch(user_id=USER)
    assert result["objectives_processed"] == 1
    assert result["results"][0]["ok"] is True
    assert result["results"][0]["issue_key"] == "GPWW-17"
