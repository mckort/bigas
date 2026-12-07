"""Cockpit heartbeats API and toggle."""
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
from bigas.heartbeats_store import get_heartbeats_store, reset_heartbeats_store_for_tests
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


@pytest.fixture(autouse=True)
def _memory_store():
    reset_heartbeats_store_for_tests()
    yield
    reset_heartbeats_store_for_tests()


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


def test_list_heartbeats_includes_manifest_jobs(client):
    denied = client.get("/api/cockpit/heartbeats")
    assert denied.status_code == 401
    resp = client.get("/api/cockpit/heartbeats", headers=_auth())
    assert resp.status_code == 200
    body = resp.get_json()
    rows = body.get("heartbeats") or []
    ids = {row["id"] for row in rows if row.get("type") == "internal_cron"}
    assert "bigas-monday-okr-pulse" in ids
    assert "bigas-evaluate-goals" in ids
    sample = next(r for r in rows if r["id"] == "bigas-monday-okr-pulse")
    assert sample["can_toggle"] is True
    assert sample["interval_sec"] > 0


def test_non_admin_can_read_heartbeats_but_not_toggle(client, monkeypatch):
    from bigas.heartbeats_store import safe_is_job_enabled

    monkeypatch.setenv("CHAT_ADMIN_EMAILS", "admin@example.com")
    resp = client.get("/api/cockpit/heartbeats", headers=_auth())
    assert resp.status_code == 200
    rows = (resp.get_json() or {}).get("heartbeats") or []
    assert any(row.get("id") == "bigas-evaluate-goals" for row in rows)

    denied = client.post(
        "/api/cockpit/heartbeats/bigas-evaluate-goals/toggle",
        headers=_auth(),
        data=json.dumps({"enabled": False}),
    )
    assert denied.status_code == 403
    assert safe_is_job_enabled("bigas-evaluate-goals") is True


def test_toggle_disables_scheduled_job(client):
    from bigas.heartbeats import execute_scheduled_job
    from bigas.heartbeats_store import safe_is_job_enabled

    resp = client.post(
        "/api/cockpit/heartbeats/bigas-evaluate-goals/toggle",
        headers=_auth(),
        data=json.dumps({"enabled": False}),
    )
    assert resp.status_code == 200
    assert resp.get_json()["enabled"] is False
    assert safe_is_job_enabled("bigas-evaluate-goals") is False

    seen = {"ran": False}

    def job():
        seen["ran"] = True
        return {"ok": True}

    with client.application.app_context():
        out = execute_scheduled_job("bigas-evaluate-goals", job)
    assert out[1] == 200
    assert seen["ran"] is False
    row = get_heartbeats_store().get("bigas-evaluate-goals")
    assert row.get("last_status") == "skipped"


def test_cockpit_needs_includes_missed_heartbeat(client, monkeypatch):
    from datetime import datetime, timezone

    from bigas.gateway import service as gw

    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "on")
    agent, _token = gw.connect_agent("poll-agent", "look", created_by="test")
    gw.update_agent(agent["id"], role="Checks Ready", heartbeat_interval_sec=3600)
    from bigas.gateway.store import get_gateway_store

    store = get_gateway_store()
    updated = store.get_agent(agent["id"]) or {}
    updated["last_used_at"] = datetime.now(timezone.utc).timestamp() - 3 * 3600
    store.put_agent(updated)

    resp = client.get("/api/cockpit", headers=_auth())
    assert resp.status_code == 200
    needs = resp.get_json().get("needs") or []
    heartbeat_needs = [n for n in needs if n.get("type") == "heartbeat"]
    assert any(n.get("entity_id") == agent["id"] for n in heartbeat_needs)