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
        "nested": {"password": "x", "ok": 1},
        "items": [{"auth_header": "Bearer abc"}],
    }
    clean = ma.sanitize_payload(raw)
    assert clean["title"] == "Hello"
    assert clean["api_token"] == "[REDACTED]"
    assert clean["nested"]["password"] == "[REDACTED]"
    assert clean["nested"]["ok"] == 1
    assert clean["items"][0]["auth_header"] == "[REDACTED]"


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
    assert "[REDACTED]" not in json.dumps(ev.get("request_headers") or {})


def test_sanitize_headers_redacts_authorization():
    req = _FakeRequest(
        {
            "Authorization": "Bearer ghp_should_not_leak",
            "User-Agent": "test",
            "X-Bigas-Access-Key": "owner-key",
        }
    )
    clean = ma.sanitize_headers(req.headers)
    assert clean["Authorization"] == "[REDACTED]"
    assert clean["X-Bigas-Access-Key"] == "[REDACTED]"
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