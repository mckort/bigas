"""Unit tests for MCP analytics (sanitization, harness parsing, fail-safe recording)."""
from __future__ import annotations

import json
import logging

import pytest

from bigas.gateway import mcp_analytics as ma


class _FakeRequest:
    headers = {}

    def __init__(self, headers=None):
        self.headers = headers or {}


@pytest.fixture(autouse=True)
def _reset_analytics():
    ma.reset_mcp_analytics_for_tests()
    yield
    ma.reset_mcp_analytics_for_tests()


def test_sanitize_payload_redacts_nested_secrets():
    raw = {
        "title": "Hello",
        "api_token": "secret-value",
        "author": "Ada",
        "authors": ["Ada"],
        "author_id": "u1",
        "authority": "board",
        "authenticate": False,
        "issue_key": "BIG-258",
        "nested": {"password": "x", "ok": 1, "authorization": "Bearer abc"},
        "items": [{"auth_header": "Bearer abc", "auth_token": "t"}],
    }
    clean = ma.sanitize_payload(raw)
    assert clean["title"] == "Hello"
    assert clean["api_token"] == "[REDACTED]"
    assert clean["author"] == "Ada"
    assert clean["authors"] == ["Ada"]
    assert clean["author_id"] == "u1"
    assert clean["authority"] == "board"
    assert clean["authenticate"] is False
    assert clean["issue_key"] == "BIG-258"
    assert clean["nested"]["password"] == "[REDACTED]"
    assert clean["nested"]["ok"] == 1
    assert clean["nested"]["authorization"] == "[REDACTED]"
    assert clean["items"][0]["auth_header"] == "[REDACTED]"
    assert clean["items"][0]["auth_token"] == "[REDACTED]"


def test_extract_harness_from_initialize_and_user_agent_fallback():
    params = {"clientInfo": {"name": "cursor", "version": "0.45.0"}}
    harness = ma.extract_harness_from_initialize(params, "Fallback/9.0")
    assert harness["name"] == "cursor"
    assert harness["version"] == "0.45.0"
    assert "Fallback" in harness["user_agent"]

    harness2 = ma.extract_harness_from_initialize({}, "ClaudeCode/1.2.3")
    assert harness2["name"] == "ClaudeCode"


def test_record_event_captures_tool_call_for_tests():
    agent = {"id": "agent-1", "name": "grok-growth", "kind": "propose"}
    req = _FakeRequest({"User-Agent": "cursor-tests/1.0"})
    ma.bind_client_harness(
        ma.connection_key(agent, "bga_x"),
        {"name": "cursor", "version": "0.45.0", "user_agent": "cursor-tests/1.0"},
    )
    ma.record_tool_call(
        request=req,
        agent=agent,
        provided_key="bga_x",
        tool_name="gateway_whoami",
        arguments={"nested_token": "nope"},
        latency_ms=12.5,
        status="success",
    )
    events = ma.get_mcp_analytics_events_for_tests()
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == "tool_call"
    assert ev["status"] == "success"
    assert ev["tool_name"] == "gateway_whoami"
    assert ev["client_harness"]["name"] == "cursor"
    assert ev["arguments"]["nested_token"] == "[REDACTED]"
    assert ev["latency_ms"] == 12.5
    assert ev["timestamp"].endswith("Z")
    assert "+00:00" not in ev["timestamp"]
    assert len(ev["timestamp"]) == len("2026-12-07T12:00:00.000000Z")
    assert "[REDACTED]" not in json.dumps(ev.get("request_headers") or {})


def test_sanitize_headers_redacts_authorization():
    req = _FakeRequest(
        {
            "Authorization": "Bearer ghp_should_not_leak",
            "User-Agent": "test",
            "X-Bigas-Access-Key": "owner-key",
            "Proxy-Authorization": "Basic abc",
            "X-Agent-Token": "agent-secret",
            "X-Auth-Token": "auth-secret",
            "Cookie": "session=1",
        }
    )
    clean = ma.sanitize_headers(req.headers)
    assert clean["Authorization"] == "[REDACTED]"
    assert clean["X-Bigas-Access-Key"] == "[REDACTED]"
    assert clean["Proxy-Authorization"] == "[REDACTED]"
    assert clean["X-Agent-Token"] == "[REDACTED]"
    assert clean["X-Auth-Token"] == "[REDACTED]"
    assert clean["Cookie"] == "[REDACTED]"
    assert clean["User-Agent"] == "test"


def test_record_event_swallows_persist_failure(monkeypatch, caplog):
    class BrokenStore:
        def add_event(self, event):
            raise RuntimeError("firestore down")

    monkeypatch.setattr(ma, "_get_store", lambda: BrokenStore())
    caplog.set_level(logging.WARNING)
    ma.record_tool_call(
        request=_FakeRequest(),
        agent=None,
        provided_key=None,
        tool_name="missing_tool",
        arguments={},
        latency_ms=1.0,
        status="missing_capability",
    )
    assert any("persist failed" in r.message.lower() for r in caplog.records)


def test_analytics_disabled_skips_events(monkeypatch):
    monkeypatch.setenv("BIGAS_MCP_ANALYTICS_ENABLED", "off")
    ma.record_initialize(_FakeRequest(), None, None, {})
    assert ma.get_mcp_analytics_events_for_tests() == []


def test_anonymous_sessions_keep_separate_harnesses():
    req_a = _FakeRequest({"Mcp-Session-Id": "sess-a", "User-Agent": "ClientA/1"})
    req_b = _FakeRequest({"Mcp-Session-Id": "sess-b", "User-Agent": "ClientB/1"})
    assert ma.connection_key(None, None, req_a) == "session:sess-a"
    assert ma.connection_key(None, None, req_b) == "session:sess-b"
    assert ma.connection_key(None, None, _FakeRequest()) == "anonymous"
    assert ma.connection_key({"id": "agent-1"}, None, req_a) == "agent-1"

    ma.record_initialize(req_a, None, None, {"clientInfo": {"name": "alpha", "version": "1"}})
    ma.record_initialize(req_b, None, None, {"clientInfo": {"name": "beta", "version": "2"}})
    ma.record_tool_call(
        request=req_a,
        agent=None,
        provided_key=None,
        tool_name="lookup_ticket",
        arguments={"author": "Ada"},
        latency_ms=1,
        status="success",
    )
    ma.record_tool_call(
        request=req_b,
        agent=None,
        provided_key=None,
        tool_name="lookup_ticket",
        arguments={"author": "Grace"},
        latency_ms=1,
        status="success",
    )
    tool_events = [e for e in ma.get_mcp_analytics_events_for_tests() if e["event_type"] == "tool_call"]
    assert tool_events[0]["client_harness"]["name"] == "alpha"
    assert tool_events[1]["client_harness"]["name"] == "beta"
    assert tool_events[0]["connection_id"] != tool_events[1]["connection_id"]
    assert tool_events[0]["arguments"]["author"] == "Ada"


def test_harness_map_evicts_oldest_connections(monkeypatch):
    monkeypatch.setattr(ma, "_RING_MAX", 2)
    ma.bind_client_harness("a", {"name": "alpha", "version": "1", "user_agent": "ua"})
    ma.bind_client_harness("b", {"name": "beta", "version": "1", "user_agent": "ua"})
    assert ma.get_client_harness("a", "Other/1")["name"] == "alpha"
    ma.bind_client_harness("c", {"name": "gamma", "version": "1", "user_agent": "ua"})
    assert len(ma._harness_by_connection) == 2
    assert ma.get_client_harness("a", "Other/1")["name"] == "alpha"
    assert ma.get_client_harness("b", "Other/1")["name"] == "Other"
    assert ma.get_client_harness("c", "Other/1")["name"] == "gamma"


def test_firestore_store_omits_empty_project(monkeypatch):
    captured = {}

    class _Client:
        def __init__(self, project=None):
            captured["project"] = project

        def collection(self, name):
            captured["collection"] = name
            return object()

    class _Firestore:
        Client = _Client

    import sys
    import types

    cloud = sys.modules.get("google.cloud")
    if cloud is None:
        google = sys.modules.get("google")
        if google is None:
            google = types.ModuleType("google")
            monkeypatch.setitem(sys.modules, "google", google)
        cloud = types.ModuleType("google.cloud")
        monkeypatch.setitem(sys.modules, "google.cloud", cloud)
    monkeypatch.setattr(cloud, "firestore", _Firestore(), raising=False)

    ma.FirestoreMcpAnalyticsStore("")
    assert captured["project"] is None
    assert captured["collection"] == "mcp_analytics_events"

    ma.FirestoreMcpAnalyticsStore("demo-project")
    assert captured["project"] == "demo-project"


def _install_fake_firestore(monkeypatch, collection):
    import sys
    import types

    class _Client:
        def __init__(self, project=None):
            self.project = project

        def collection(self, name):
            return collection

    class _Firestore:
        class Query:
            DESCENDING = "DESCENDING"

        @staticmethod
        def Client(project=None):
            return _Client(project)

    cloud = sys.modules.get("google.cloud")
    if cloud is None:
        google = sys.modules.get("google")
        if google is None:
            google = types.ModuleType("google")
            monkeypatch.setitem(sys.modules, "google", google)
        cloud = types.ModuleType("google.cloud")
        monkeypatch.setitem(sys.modules, "google.cloud", cloud)
    monkeypatch.setattr(cloud, "firestore", _Firestore(), raising=False)


def test_firestore_timestamps_use_fixed_width_z(monkeypatch):
    from datetime import datetime, timezone

    captured = {}

    class _Query:
        def order_by(self, *args, **kwargs):
            captured["order_by"] = args
            return self

        def limit(self, *args, **kwargs):
            return self

        def stream(self):
            return []

    class _Coll:
        def add(self, row):
            captured["added"] = row

        def where(self, field, op, value):
            captured["where"] = (field, op, value)
            return _Query()

    _install_fake_firestore(monkeypatch, _Coll())
    store = ma.FirestoreMcpAnalyticsStore("demo-project")
    store.add_event({"timestamp": "2026-03-30T12:00:00+02:00", "tool_name": "lookup_ticket"})
    assert captured["added"]["timestamp"] == "2026-03-30T10:00:00.000000Z"
    store.add_event({"timestamp": "2026-03-30T10:00:00Z", "tool_name": "lookup_ticket"})
    assert captured["added"]["timestamp"] == "2026-03-30T10:00:00.000000Z"
    store.add_event({"timestamp": "not-a-date", "tool_name": "lookup_ticket"})
    assert captured["added"]["timestamp"] == "not-a-date"
    # A bound without fractional seconds sorts after events in that same second.
    fractional = "2026-03-01T00:00:00.123456Z"
    assert fractional >= "2026-03-01T00:00:00.000000Z"
    assert fractional < "2026-03-01T00:00:00Z"

    rows, truncated = store.list_events(
        since=datetime(2026, 3, 1, tzinfo=timezone.utc),
        limit=10,
    )
    assert rows == []
    assert truncated is False
    assert captured["where"] == ("timestamp", ">=", "2026-03-01T00:00:00.000000Z")
    assert captured["order_by"][0] == "timestamp"