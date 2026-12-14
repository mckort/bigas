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
from bigas.cockpit_shipped_dashboard import assignee_kind, summarize_shipped_cards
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
