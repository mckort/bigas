"""
BIG-252: External MCP agent completes a goal-linked board task via the gateway.

Deterministic mock client (not Bigas's chat agents): JSON-RPC over POST /mcp with a
gateway-issued bearer token, no direct vendor credentials.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple, Union

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")

from app import create_app
from bigas.gateway import mcp_analytics
from bigas.gateway import service as gw
from bigas.gateway.store import get_gateway_store, reset_gateway_store_for_tests
from bigas.oauth.store import reset_oauth_store_for_tests
from bigas.tickets import store as ticket_store_module
from bigas.tickets.attachments import reset_attachment_blob_store_for_tests, set_image_describer
from bigas.tickets.store import get_ticket_store

OWNER_KEY = "owner-gateway-e2e-key"
KR_ID = "kr-telemetry-q1"
AGENT_NAME = "external-test-agent"

_JIRA_ENV_KEYS = (
    "JIRA_BASE_URL",
    "JIRA_EMAIL",
    "JIRA_API_TOKEN",
    "JIRA_PROJECT_KEY",
    "JIRA_PROJECT_KEYS",
    "USE_INTERNAL_BOARD",
)

CREDENTIAL_PATTERNS = [
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"gho_[A-Za-z0-9]{20,}"),
    re.compile(r"ghu_[A-Za-z0-9]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r'"type"\s*:\s*"service_account"'),
    re.compile(r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----"),
    re.compile(r"AIza[0-9A-Za-z\-_]{30,}"),
]


class ExternalMcpClient:
    """Minimal JSON-RPC client acting as an outside agent on POST /mcp."""

    def __init__(self, flask_client, token: str):
        self._client = flask_client
        self._token = token
        self.trace: List[str] = []

    def post(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        rpc_id: int = 1,
        token: Optional[Union[str, bool]] = None,
    ):
        body = {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params or {}}
        self.trace.append(json.dumps(body, ensure_ascii=False))
        headers = {}
        if token is not False:
            headers["Authorization"] = f"Bearer {token if token is not None else self._token}"
        resp = self._client.post("/mcp", json=body, headers=headers)
        text = resp.get_data(as_text=True)
        self.trace.append(text)
        return resp

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None, **kwargs) -> Dict[str, Any]:
        resp = self.post(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            **kwargs,
        )
        assert resp.status_code == 200, resp.get_data(as_text=True)
        body = resp.get_json()
        assert body and "result" in body, body
        return body["result"]


def assert_no_credential_leaks(trace: List[str], *, ignore_substrings: Tuple[str, ...] = ()) -> None:
    joined = "\n".join(trace)
    for fragment in ignore_substrings:
        joined = joined.replace(fragment, "")
    for pattern in CREDENTIAL_PATTERNS:
        match = pattern.search(joined)
        assert match is None, f"Credential pattern {pattern.pattern!r} matched: {match.group()[:40]}..."


@pytest.fixture(autouse=True)
def _e2e_env(monkeypatch):
    for key in _JIRA_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "on")
    monkeypatch.setenv("BIGAS_ACCESS_MODE", "restricted")
    monkeypatch.setenv("BIGAS_ACCESS_KEYS", OWNER_KEY)
    monkeypatch.setenv("SERVER_URL", "https://bigas-e2e.test")
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("DISCORD_WEBHOOK_URL_GATEWAY", raising=False)
    monkeypatch.delenv("DISCORD_WEBHOOK_URL_CHIEF", raising=False)
    monkeypatch.delenv("DISCORD_WEBHOOK_URL_PRODUCT", raising=False)
    reset_gateway_store_for_tests()
    reset_oauth_store_for_tests()
    mcp_analytics.reset_mcp_analytics_for_tests()
    gw.reset_cache_for_tests()
    ticket_store_module._store = None
    reset_attachment_blob_store_for_tests()
    set_image_describer(None)
    yield
    reset_gateway_store_for_tests()
    gw.reset_cache_for_tests()
    ticket_store_module._store = None
    reset_attachment_blob_store_for_tests()
    set_image_describer(None)


@pytest.fixture
def app():
    application = create_app()
    application.config["TESTING"] = True
    return application


def _seed_goal_linked_task() -> Tuple[str, str]:
    store = get_ticket_store()
    boards = store.ensure_default_boards("dev-user")
    board = next(b for b in boards if (b.get("project_key") or "").upper() == "BIG")
    objective = store.create_ticket(
        board["board_id"],
        title="Q1 telemetry reliability",
        issue_type="Objective",
        key_results=[
            {
                "id": KR_ID,
                "title": "Export core metrics to OTLP",
                "metric": "Exporters live",
                "unit": "count",
                "baseline": 0,
                "target": 1,
                "current": 0,
                "measurable": True,
            }
        ],
    )
    task = store.create_ticket(
        board["board_id"],
        title="Implement telemetry exporter for KR-1",
        parent_key=objective["key"],
        parent_kr_id=KR_ID,
        status="To Do",
    )
    return task["key"], task["ticket_id"]


def test_external_agent_completes_goal_linked_task_via_mcp(app):
    issue_key, ticket_id = _seed_goal_linked_task()
    _, token = gw.connect_agent(AGENT_NAME, "propose", projects={"BIG": "propose"})
    client = app.test_client()
    agent = ExternalMcpClient(client, token)

    init = agent.post(
        "initialize",
        {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "external-mock", "version": "1.0"},
        },
        rpc_id=0,
    )
    assert init.status_code == 200

    init_events = [e for e in mcp_analytics.get_mcp_analytics_events_for_tests() if e["event_type"] == "initialize"]
    assert init_events
    assert init_events[0]["client_harness"]["name"] == "external-mock"

    whoami = agent.call_tool("gateway_whoami")
    assert whoami.get("isError") is False
    identity = whoami["structuredContent"]
    assert identity["level"] == "propose"
    assert "search_tickets" in identity["runs_directly"]
    assert "lookup_ticket" in identity["runs_directly"]
    assert "update_ticket" in identity["runs_directly"]

    before = get_ticket_store().get_ticket(ticket_id)
    assert before is not None and before.get("parent_kr_id") == KR_ID

    found = agent.call_tool("lookup_ticket", {"issue_key": issue_key})
    assert found.get("isError") is False
    issue = found["structuredContent"]["issue"]
    assert issue["key"] == issue_key
    assert "telemetry" in (issue.get("summary") or "").lower()

    search = agent.call_tool(
        "search_tickets",
        {"project_key": "BIG", "jql": f'key = {issue_key} AND text ~ "telemetry"'},
    )
    assert search.get("isError") is False
    issues = search["structuredContent"].get("issues") or []
    assert any(i.get("key") == issue_key for i in issues)

    updated = agent.call_tool("update_ticket", {"issue_key": issue_key, "status": "Done"})
    assert updated.get("isError") is False
    assert updated["structuredContent"].get("status") == "Done"

    live = get_ticket_store().get_ticket(ticket_id)
    assert live is not None
    assert live.get("status") == "Done"
    assert live.get("parent_kr_id") == KR_ID

    assert_no_credential_leaks(agent.trace, ignore_substrings=(token, OWNER_KEY))

    agent_id = gw.get_agent("external-test-agent")["id"]
    audited_tools = {row["tool"] for row in gw.recent_activity(agent_id, limit=50)}
    for name in ("gateway_whoami", "lookup_ticket", "search_tickets", "update_ticket"):
        assert name in audited_tools, f"missing audit row for {name}"

    analytics_tools = {
        e["tool_name"]
        for e in mcp_analytics.get_mcp_analytics_events_for_tests()
        if e.get("event_type") == "tool_call" and e.get("status") == "success"
    }
    for name in ("gateway_whoami", "lookup_ticket", "search_tickets", "update_ticket"):
        assert name in analytics_tools, f"missing analytics for {name}"
    whoami_events = [
        e for e in mcp_analytics.get_mcp_analytics_events_for_tests() if e.get("tool_name") == "gateway_whoami"
    ]
    assert whoami_events[0].get("latency_ms") is not None
    assert whoami_events[0]["latency_ms"] >= 0

    missing_resp = agent.post(
        "tools/call",
        {"name": "totally_unknown_mcp_tool_xyz", "arguments": {}},
        rpc_id=99,
    )
    assert missing_resp.status_code == 200
    missing_body = missing_resp.get_json()
    assert missing_body and "error" in missing_body
    gap_events = [
        e
        for e in mcp_analytics.get_mcp_analytics_events_for_tests()
        if e.get("status") == "missing_capability" and e.get("tool_name") == "totally_unknown_mcp_tool_xyz"
    ]
    assert gap_events

    joined_analytics = json.dumps(mcp_analytics.get_mcp_analytics_events_for_tests())
    assert token not in joined_analytics
    assert "Bearer" not in joined_analytics
    assert OWNER_KEY not in joined_analytics


def test_invalid_agent_token_rejected(app):
    _seed_goal_linked_task()
    resp = app.test_client().post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={"Authorization": "Bearer bga_invalid_token"},
    )
    assert resp.status_code == 401


def test_operate_project_trigger_deployment_runs_without_approval(app, monkeypatch):
    """Operate + Deploy Write runs trigger_deployment directly (BIG-352)."""
    _seed_goal_linked_task()

    def _fake_trigger(**kwargs):
        return {"summary": "deploy dispatched", "project_key": kwargs.get("project_key")}

    monkeypatch.setattr(
        "bigas.resources.devops.endpoints.trigger_deployment",
        _fake_trigger,
    )
    _, token = gw.connect_agent(AGENT_NAME, "operate", projects={"BIG": "operate"})
    agent = ExternalMcpClient(app.test_client(), token)
    list_resp = agent.post("tools/list")
    tool_names = {t["name"] for t in (list_resp.get_json() or {}).get("result", {}).get("tools", [])}
    assert "trigger_deployment" in tool_names

    result = agent.call_tool("trigger_deployment", {"project_key": "BIG"})
    assert result.get("isError") is False
    structured = result.get("structuredContent") or {}
    assert structured.get("status") != "pending_approval"
    assert not structured.get("approval_id")

    agent_id = gw.get_agent(AGENT_NAME)["id"]
    allowed_rows = [
        r
        for r in gw.recent_activity(agent_id, limit=20)
        if r.get("tool") == "trigger_deployment" and r.get("decision") == "allowed"
    ]
    assert allowed_rows
    assert not get_gateway_store().list_approvals(agent_id=agent_id, status="pending", limit=5)

    assert_no_credential_leaks(agent.trace, ignore_substrings=(token, OWNER_KEY))


def test_propose_irreversible_autofix_held_with_safety_code(app):
    """Irreversible Propose tools still wait for safety approval at every level."""
    _seed_goal_linked_task()
    _, token = gw.connect_agent(AGENT_NAME, "propose", projects={"BIG": "propose"})
    agent = ExternalMcpClient(app.test_client(), token)
    result = agent.call_tool(
        "autofix_pr",
        {"project_key": "BIG", "repo": "mckort/bigas", "pr_number": 1},
    )
    assert result.get("isError") is False
    structured = result.get("structuredContent") or {}
    assert structured.get("status") == "pending_approval"

    agent_id = gw.get_agent(AGENT_NAME)["id"]
    held_rows = [
        r for r in gw.recent_activity(agent_id, limit=20) if r.get("tool") == "autofix_pr" and r.get("decision") == "held"
    ]
    assert held_rows
    assert held_rows[0].get("code") == "approval_required_safety_tier"
