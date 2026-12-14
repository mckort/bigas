"""Cockpit Cards shipped dashboard: rollups + API."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")

from app import create_app
from bigas.cockpit_shipped_dashboard import assignee_kind, shipped_dashboard, summarize_shipped_cards
from bigas.tickets import store as ticket_store_module
from bigas.tickets.release_store import reset_release_store_for_tests

_JIRA_ENV_KEYS = (
    "JIRA_BASE_URL",
    "JIRA_EMAIL",
    "JIRA_API_TOKEN",
    "JIRA_PROJECT_KEY",
    "JIRA_PROJECT_KEYS",
    "USE_INTERNAL_BOARD",
)


def _auth():
    return {"Authorization": "Bearer test-dev-token", "Content-Type": "application/json"}


@pytest.fixture
def client(monkeypatch):
    for key in _JIRA_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    ticket_store_module._store = None
    reset_release_store_for_tests()
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c
    ticket_store_module._store = None
    reset_release_store_for_tests()


def test_assignee_kind_buckets():
    assert assignee_kind(None) == "Unassigned"
    assert assignee_kind({"type": "agent", "id": "cursor"}) == "AI"
    assert assignee_kind({"type": "human", "id": "owner"}) == "Human"
    assert assignee_kind({"type": "bot"}) == "Unassigned"


def test_summarize_shipped_cards_projects_kinds_and_series():
    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    day0 = (now - timedelta(days=1)).replace(hour=10)
    day1 = now.replace(hour=9)
    cards = [
        {
            "key": "BIG-1",
            "title": "Docs",
            "project_key": "BIG",
            "status": "Done",
            "shipped_at": day0.isoformat(),
            "updated_at": day0.isoformat(),
            "assignee": {"type": "agent", "id": "cursor", "display_name": "Cursor"},
            "reporter": {"type": "agent", "id": "claude", "display_name": "Claude"},
            "hours_to_pr": 2.0,
            "hours_to_merge": 4.0,
        },
        {
            "key": "VFA-2",
            "title": "KPI fix",
            "project_key": "VFA",
            "status": "Final approval (manual)",
            "shipped_at": day1.isoformat(),
            "updated_at": day1.isoformat(),
            "assignee": None,
            "reporter": {"type": "human", "id": "owner", "display_name": "Owner"},
            "hours_to_merge": 8.0,
        },
        {
            "key": "BIG-3",
            "title": "Human card",
            "project_key": "BIG",
            "status": "Done",
            "shipped_at": day1.isoformat(),
            "updated_at": day1.isoformat(),
            "assignee": {"type": "human", "id": "marcus", "display_name": "Marcus"},
            "reporter": {"type": "human", "id": "marcus", "display_name": "Marcus"},
        },
    ]
    summary = summarize_shipped_cards(cards, days=2, now=now, prior_count=1, releases=[])
    assert summary["shipped"] == 3
    assert summary["shipped_prior"] == 1
    assert summary["change_pct"] == 200.0
    assert summary["shipped_agent"] == 1
    assert summary["shipped_human"] == 1
    assert summary["shipped_unassigned"] == 1
    assert summary["ai_share_pct"] == pytest.approx(33.3)
    assert summary["by_project"][0]["name"] == "BIG"
    assert summary["by_project"][0]["amount"] == 2
    assert {row["name"] for row in summary["by_kind"]} == {"Human", "AI", "Unassigned"}
    assert {row["name"] for row in summary["by_status"]} == {"Done", "Final approval"}
    assert summary["median_hours_to_merge"] == 6.0
    assert summary["cycle_sample_count"] == 2
    assert len(summary["series"]["days"]) == 2
    last_day = summary["series"]["days"][-1]
    assert last_day["by_project"].get("BIG") == 1
    assert last_day["by_project"].get("VFA") == 1
    assert last_day["by_kind"].get("Unassigned") == 1
    assert last_day["by_kind"].get("Human") == 1


def test_cockpit_shipped_requires_auth(client):
    assert client.get("/api/cockpit/shipped").status_code == 401


def test_cockpit_shipped_validates_days(client):
    bad = client.get("/api/cockpit/shipped?days=0", headers=_auth())
    assert bad.status_code == 400
    bad2 = client.get("/api/cockpit/shipped?days=abc", headers=_auth())
    assert bad2.status_code == 400


def test_cockpit_shipped_returns_empty_window(client):
    resp = client.get("/api/cockpit/shipped?days=7", headers=_auth())
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["days"] == 7
    assert body["shipped"] == 0
    assert body["shipped_unassigned"] == 0
    assert body["cards"] == []
    assert len(body["series"]["days"]) == 7
    assert _series_total(body) == body["shipped"]


def _series_total(summary):
    return sum(sum(day["by_project"].values()) for day in summary["series"]["days"])


def _ticket(key, ticket_id, updated, done):
    return {
        "ticket_id": ticket_id,
        "key": key,
        "title": key,
        "issue_type": "Task",
        "status": "Done",
        "updated_at": updated.isoformat(),
        "done_at": done.isoformat(),
    }


def test_series_buckets_updated_at_not_older_shipped_at():
    now = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
    cards = [
        {
            "key": "BIG-9",
            "project_key": "BIG",
            "status": "Done",
            "shipped_at": datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc).isoformat(),
            "updated_at": datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc).isoformat(),
            "assignee": {"type": "bot", "id": "hook"},
        }
    ]
    summary = summarize_shipped_cards(cards, days=7, now=now)
    assert summary["shipped"] == 1
    last = summary["series"]["days"][-1]
    assert last["date"] == "2026-12-14"
    assert last["by_project"].get("BIG") == 1
    assert last["by_kind"].get("Unassigned") == 1
    assert _series_total(summary) == summary["shipped"]


def test_shipped_dashboard_window_matches_series(monkeypatch):
    now = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
    # Rolling 7*24h would start Dec 7 15:00. The series starts Dec 8 00:00 UTC.
    gap = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc)
    in_window = datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc)
    bumped_update = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
    old_done = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
    prior_only = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    boards = [{"board_id": "b1", "project_key": "BIG"}]
    tickets = {
        "b1": [
            _ticket("BIG-1", "t1", gap, gap),
            _ticket("BIG-2", "t2", in_window, in_window),
            _ticket("BIG-3", "t3", bumped_update, old_done),
            _ticket("BIG-4", "t4", prior_only, prior_only),
        ]
    }

    class _Service:
        def list_boards(self, user_id):
            return boards

    monkeypatch.setattr("bigas.tickets.service.TicketService", _Service)
    monkeypatch.setattr(
        "bigas.cockpit._load_board_tickets",
        lambda service, loaded, user_id: tickets,
    )
    monkeypatch.setattr("bigas.tickets.releases.list_releases", lambda key: [])

    summary = shipped_dashboard(user_id="user-1", days=7, now=now)
    assert {card["key"] for card in summary["cards"]} == {"BIG-2", "BIG-3"}
    assert summary["shipped"] == 2
    assert summary["shipped_prior"] == 2
    assert _series_total(summary) == summary["shipped"]
    assert summary["series"]["days"][0]["date"] == "2026-12-08"
    assert summary["series"]["days"][0]["by_project"].get("BIG") == 1
    assert summary["series"]["days"][-1]["date"] == "2026-12-14"
    assert summary["series"]["days"][-1]["by_project"].get("BIG") == 1
    assert summary["start"].startswith("2026-12-08")


def test_cockpit_shipped_reports_board_load_failure(client, monkeypatch):
    class _Boom:
        def list_boards(self, user_id):
            raise RuntimeError("board store down")

    monkeypatch.setattr("bigas.tickets.service.TicketService", _Boom)
    resp = client.get("/api/cockpit/shipped?days=7", headers=_auth())
    assert resp.status_code == 500
    body = resp.get_json()
    assert body["error"] == "Could not load shipped cards"
    assert "shipped" not in body


def test_cockpit_shipped_reports_ticket_load_failure(client, monkeypatch):
    class _Boards:
        def list_boards(self, user_id):
            return [{"board_id": "b1", "project_key": "BIG"}]

    def _boom(service, boards, user_id):
        raise RuntimeError("ticket store down")

    monkeypatch.setattr("bigas.tickets.service.TicketService", _Boards)
    monkeypatch.setattr("bigas.cockpit._load_board_tickets", _boom)
    resp = client.get("/api/cockpit/shipped?days=7", headers=_auth())
    assert resp.status_code == 500
    body = resp.get_json()
    assert body["error"] == "Could not load shipped cards"
    assert "shipped" not in body
