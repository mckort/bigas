"""Cockpit Agents dashboard: MCP analytics rollups + API."""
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
from bigas.cockpit_agents_dashboard import summarize_mcp_events
from bigas.gateway import mcp_analytics as ma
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


@pytest.fixture(autouse=True)
def _reset_analytics(monkeypatch):
    monkeypatch.setenv("BIGAS_MCP_ANALYTICS_ENABLED", "on")
    monkeypatch.delenv("BIGAS_MCP_ANALYTICS_PERSIST", raising=False)
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    ma.reset_mcp_analytics_for_tests()
    yield
    ma.reset_mcp_analytics_for_tests()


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


def test_summarize_mcp_events_counts_and_series():
    now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    day0 = (now - timedelta(days=1)).replace(hour=10)
    events = [
        {
            "event_type": "initialize",
            "timestamp": day0.isoformat().replace("+00:00", "Z"),
            "agent_id": "grok",
            "client_harness": {"name": "cursor"},
            "tool_name": "initialize",
            "status": "success",
            "latency_ms": None,
        },
        {
            "event_type": "tool_call",
            "timestamp": now.isoformat().replace("+00:00", "Z"),
            "agent_id": "grok",
            "client_harness": {"name": "cursor"},
            "tool_name": "lookup_ticket",
            "status": "success",
            "latency_ms": 40,
        },
        {
            "event_type": "tool_call",
            "timestamp": now.isoformat().replace("+00:00", "Z"),
            "agent_id": "grok",
            "client_harness": {"name": "cursor"},
            "tool_name": "lookup_ticket",
            "status": "error",
            "latency_ms": 80,
            "error_message": "boom",
        },
        {
            "event_type": "missing_capability",
            "timestamp": now.isoformat().replace("+00:00", "Z"),
            "agent_id": "grok",
            "client_harness": {"name": "claude"},
            "tool_name": "does_not_exist",
            "status": "missing_capability",
            "latency_ms": 5,
        },
    ]
    summary = summarize_mcp_events(events, days=2, now=now)
    assert summary["totals"]["tool_calls"] == 3
    assert summary["totals"]["success"] == 1
    assert summary["totals"]["error"] == 1
    assert summary["totals"]["missing_capability"] == 1
    assert summary["totals"]["initializes"] == 1
    assert summary["totals"]["avg_latency_ms"] == 41.67
    assert summary["by_tool"][0]["name"] == "lookup_ticket"
    assert summary["by_tool"][0]["calls"] == 2
    assert summary["missing_tools"][0]["name"] == "does_not_exist"
    assert {row["name"] for row in summary["by_harness"]} >= {"cursor", "claude"}
    assert len(summary["series"]["days"]) == 2
    assert summary["recent_errors"]


def test_summarize_ignores_non_numeric_latencies():
    now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    stamp = now.isoformat().replace("+00:00", "Z")

    def ev(latency):
        return {
            "event_type": "tool_call",
            "timestamp": stamp,
            "agent_id": "grok",
            "client_harness": {"name": "cursor"},
            "tool_name": "lookup_ticket",
            "status": "success",
            "latency_ms": latency,
        }

    summary = summarize_mcp_events(
        [ev("n/a"), ev(float("nan")), ev(float("inf")), ev({"ms": 1}), ev(True), ev(10)],
        days=1,
        now=now,
    )
    assert summary["totals"]["tool_calls"] == 6
    assert summary["totals"]["avg_latency_ms"] == 10
    assert summary["totals"]["p95_latency_ms"] == 10
    assert summary["by_tool"][0]["avg_latency_ms"] == 10

    empty = summarize_mcp_events([ev("nope")], days=1, now=now)
    assert empty["totals"]["avg_latency_ms"] is None
    assert empty["totals"]["p95_latency_ms"] is None
    assert empty["by_tool"][0]["avg_latency_ms"] is None


def test_memory_store_lists_events_for_dashboard(monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    ma.reset_mcp_analytics_for_tests()
    store = ma.MemoryMcpAnalyticsStore(capacity=10)
    now = datetime.now(timezone.utc)
    store.add_event(
        {
            "event_type": "tool_call",
            "timestamp": now.isoformat().replace("+00:00", "Z"),
            "tool_name": "gateway_whoami",
            "status": "success",
            "latency_ms": 12,
            "agent_id": "a1",
            "client_harness": {"name": "test"},
        }
    )
    rows, truncated = store.list_events(since=now - timedelta(days=1), limit=100)
    assert truncated is False
    assert len(rows) == 1
    assert rows[0]["tool_name"] == "gateway_whoami"


def test_cockpit_agents_api_requires_auth(client):
    denied = client.get("/api/cockpit/agents")
    assert denied.status_code == 401


def test_cockpit_agents_api_returns_mcp_rollup(client, monkeypatch):
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "off")
    # Force an in-memory store and seed one event through the public record path.
    ma.reset_mcp_analytics_for_tests()

    class _Req:
        headers = {"User-Agent": "AgentsDashboardTest/1.0"}

    ma.record_tool_call(
        request=_Req(),
        agent={"id": "dash-agent", "name": "Dash"},
        provided_key=None,
        tool_name="lookup_ticket",
        arguments={"issue_key": "BIG-283"},
        latency_ms=25,
        status="success",
    )

    resp = client.get("/api/cockpit/agents?days=7", headers=_auth())
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["days"] == 7
    assert body["gateway"]["enabled"] is False
    mcp = body["mcp"]
    assert mcp["enabled"] is True
    assert mcp["totals"]["tool_calls"] >= 1
    assert any(row["name"] == "lookup_ticket" for row in mcp["by_tool"])


def test_cockpit_agents_api_rejects_bad_days(client):
    resp = client.get("/api/cockpit/agents?days=0", headers=_auth())
    assert resp.status_code == 400
    resp = client.get("/api/cockpit/agents?days=abc", headers=_auth())
    assert resp.status_code == 400
