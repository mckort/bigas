"""Cockpit Goals strip payload."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")

from bigas.okr.strip import (
    _forecast_at_cycle_end,
    _pick_primary_kr,
    build_goals_strip,
    objective_strip_card,
    reset_goals_strip_cache_for_tests,
)
from bigas.tickets import store as ticket_store_module
from bigas.tickets.store import get_ticket_store

USER = "okr-strip-user"


@pytest.fixture(autouse=True)
def _reset_store(monkeypatch):
    for key in (
        "JIRA_BASE_URL",
        "JIRA_EMAIL",
        "JIRA_API_TOKEN",
        "JIRA_PROJECT_KEY",
        "JIRA_PROJECT_KEYS",
        "USE_INTERNAL_BOARD",
    ):
        monkeypatch.delenv(key, raising=False)
    ticket_store_module._store = None
    reset_goals_strip_cache_for_tests()
    yield
    ticket_store_module._store = None
    reset_goals_strip_cache_for_tests()


def _seed_active_objective(store):
    board = store.create_board(USER, name="Goals board", project_key="GST")
    parent = store.create_ticket(
        board["board_id"],
        title="Grow paying customers",
        issue_type="Objective",
        status="In Progress (AI)",
        labels=["objective"],
        key_results=[
            {
                "id": "kr-primary",
                "title": "Paying customers",
                "metric": "paying customers",
                "unit": "customers",
                "baseline": 0,
                "target": 10,
                "current": 2,
                "source": "stripe",
                "measurable": True,
            },
            {
                "id": "kr-secondary",
                "title": "Weekly signups",
                "metric": "signups",
                "unit": "",
                "baseline": 0,
                "target": 50,
                "current": 5,
                "source": "ga4",
                "measurable": True,
            },
        ],
        okr_cycle="2026-Q4",
    )
    store.create_ticket(
        board["board_id"],
        title="Launch paid ads",
        status="To Do",
        parent_key=parent["key"],
        parent_kr_id="kr-primary",
        labels=["okr"],
    )
    store.create_ticket(
        board["board_id"],
        title="Run founder outreach",
        status="Description approval (manual)",
        parent_key=parent["key"],
        parent_kr_id="kr-primary",
        labels=["okr", "outreach"],
    )
    high = store.create_ticket(
        board["board_id"],
        title="High impact experiment",
        status="In Progress (AI)",
        parent_key=parent["key"],
        parent_kr_id="kr-secondary",
        labels=["okr", "ai-doable"],
    )
    store.update_ticket(high["ticket_id"], impact_score=9, predicted_effect="+3 customers", verdict="keep")
    return parent


def test_pick_primary_kr_prefers_first_measurable():
    krs = [
        {"id": "a", "measurable": False, "title": "Draft"},
        {"id": "b", "measurable": True, "title": "Real"},
    ]
    picked = _pick_primary_kr(krs)
    assert picked["id"] == "b"


def test_build_goals_strip_active_objective():
    store = get_ticket_store()
    parent = _seed_active_objective(store)
    cards = build_goals_strip(store, user_id=USER)
    assert cards and len(cards) == 1
    card = cards[0]
    assert card["key"] == parent["key"]
    assert card["primary_kr"]["current"] == 2
    assert card["primary_kr"]["target"] == 10
    assert len(card["secondary_krs"]) == 1
    assert card["secondary_krs"][0]["id"] == "kr-secondary"
    assert len(card["top_linked_cards"]) <= 3
    assert card["top_linked_cards"][0]["title"] == "High impact experiment"
    assert card["top_linked_cards"][0]["verdict"] == "keep"
    assert any("outreach" in item["title"].lower() or item.get("blocked_reason") for item in card["needs_you_cards"])


def test_build_goals_strip_empty_when_terminal():
    store = get_ticket_store()
    board = store.create_board(USER, name="Done board", project_key="GST")
    store.create_ticket(
        board["board_id"],
        title="Closed goal",
        issue_type="Objective",
        status="Done",
        labels=["objective"],
        key_results=[
            {
                "id": "kr-x",
                "title": "Metric",
                "baseline": 0,
                "target": 1,
                "current": 1,
                "measurable": True,
            }
        ],
    )
    assert build_goals_strip(store, user_id=USER) is None


def test_build_goals_strip_caches_for_a_day(monkeypatch):
    from bigas.okr import strip as strip_mod
    from bigas.okr.dashboard import build_okr_dashboard

    store = get_ticket_store()
    _seed_active_objective(store)
    calls = {"n": 0}

    def spy(store_arg, *, user_id):
        calls["n"] += 1
        return build_okr_dashboard(store_arg, user_id=user_id)

    monkeypatch.setattr(strip_mod, "build_okr_dashboard", spy)
    first = build_goals_strip(store, user_id=USER)
    second = build_goals_strip(store, user_id=USER)
    assert first and second and first[0]["primary_kr"]["current"] == 2
    assert calls["n"] == 1
    refreshed = build_goals_strip(store, user_id=USER, refresh=True)
    assert refreshed and refreshed[0]["primary_kr"]["current"] == 2
    assert calls["n"] == 2


def test_forecast_rejects_unparseable_numbers():
    kr = {
        "measurable": True,
        "progress": "N/A",
        "baseline": "1,000",
        "target": "$500",
        "direction": "increase",
    }
    assert _forecast_at_cycle_end(kr, days_remaining=10, days_total=30) is None


def test_forecast_bad_numbers_do_not_drop_the_card():
    card = objective_strip_card(
        {
            "key": "GST-9",
            "title": "Keep the strip",
            "status": "In Progress (AI)",
            "key_results": [
                {
                    "id": "kr-bad",
                    "title": "Revenue",
                    "measurable": True,
                    "progress": "N/A",
                    "baseline": "1,000",
                    "target": "$500",
                    "current": "N/A",
                }
            ],
        }
    )
    assert card["key"] == "GST-9"
    assert card["primary_kr"]["cycle_forecast"] is None


def test_decrease_forecast_can_pass_the_target():
    # 50 → 5, full progress halfway through the cycle projects past the target.
    value = _forecast_at_cycle_end(
        {
            "measurable": True,
            "progress": 1.0,
            "baseline": 50,
            "target": 5,
            "direction": "decrease",
        },
        days_remaining=15,
        days_total=30,
    )
    assert value == -40.0


def test_primary_kr_without_id_is_not_listed_twice():
    primary = {"title": "Headline", "measurable": False, "id": None}
    other = {"title": "Secondary", "measurable": False}
    card = objective_strip_card(
        {
            "key": "GST-2",
            "title": "Goal",
            "key_results": [primary, other],
        }
    )
    assert card["primary_kr"]["title"] == "Headline"
    assert [kr["title"] for kr in card["secondary_krs"]] == ["Secondary"]


def test_terminal_statuses_stay_off_the_strip():
    children = [
        {"key": "A-1", "title": "Open work", "status": "To Do"},
        {"key": "A-2", "title": "Closed work", "status": "Closed"},
        {"key": "A-3", "title": "Resolved work", "status": "Resolved"},
        {"key": "A-4", "title": "Cancelled work", "status": "Cancelled"},
        {"key": "A-5", "title": "Canceled work", "status": "Canceled"},
        {"key": "A-6", "title": "Shipped work", "status": "Shipped"},
        {"key": "A-7", "title": "Done work", "status": "Done"},
    ]
    card = objective_strip_card(
        {
            "key": "GST-3",
            "title": "Goal",
            "key_results": [{"id": "kr-1", "title": "KR", "measurable": False}],
        },
        children=children,
    )
    assert [item["title"] for item in card["top_linked_cards"]] == ["Open work"]
    assert [item["title"] for item in card["needs_you_cards"]] == ["Open work"]


def test_load_cockpit_includes_goals_when_objectives_on(monkeypatch):
    store = get_ticket_store()
    _seed_active_objective(store)
    monkeypatch.setattr(
        "bigas.cockpit._load_board_tickets",
        lambda service, boards, user_id: {},
    )
    monkeypatch.setattr("bigas.chat.db.get_chat_store", lambda: type("X", (), {"list_threads": lambda self, uid: []})())
    from bigas.cockpit import load_cockpit

    payload = load_cockpit(USER, include_tickets=False, include_freshness=False)
    assert payload.get("goals")
    assert payload["goals"][0]["primary_kr"]["target"] == 10
