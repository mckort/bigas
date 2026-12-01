"""Agent run receipts: aggregation, API, and MCP lifecycle."""
from __future__ import annotations

import os
import time

import pytest
from flask import Flask, jsonify, request

os.environ.setdefault("CHAT_STORAGE_MODE", "memory")

from app import register_mcp_jsonrpc_routes
from bigas.gateway import receipts
from bigas.gateway import service as gw
from bigas.gateway.store import reset_gateway_store_for_tests
from bigas.oauth.store import reset_oauth_store_for_tests

OWNER_KEY = "owner-key-123"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "on")
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("BIGAS_ACCESS_MODE", "restricted")
    monkeypatch.setenv("BIGAS_ACCESS_KEYS", OWNER_KEY)
    reset_gateway_store_for_tests()
    reset_oauth_store_for_tests()
    gw.reset_cache_for_tests()
    yield
    reset_gateway_store_for_tests()
    gw.reset_cache_for_tests()


def _mcp_app():
    app = Flask(__name__)
    app.config["BIGAS_ACCESS_MODE"] = "restricted"
    app.config["BIGAS_ACCESS_KEYS"] = {OWNER_KEY}
    app.config["BIGAS_ACCESS_HEADER"] = "X-Bigas-Access-Key"

    @app.post("/mcp/tools/update_ticket")
    def update_ticket():
        body = request.get_json(silent=True) or {}
        return jsonify({"ok": True, "issue_key": body.get("issue_key"), "status": body.get("status")})

    @app.post("/mcp/tools/create_github_pr")
    def create_pr():
        body = request.get_json(silent=True) or {}
        return jsonify(
            {
                "status": "ok",
                "html_url": "https://github.com/mckort/bigas/pull/99",
                "head_branch": body.get("new_branch_name") or "feature/test",
            }
        )

    @app.post("/mcp/tools/get_latest_report")
    def read_tool():
        return jsonify({"summary": "ok"})

    tools = [
        {
            "name": "update_ticket",
            "path": "/mcp/tools/update_ticket",
            "method": "POST",
            "parameters": {"type": "object", "properties": {}},
        },
        {
            "name": "create_github_pr",
            "path": "/mcp/tools/create_github_pr",
            "method": "POST",
            "parameters": {"type": "object", "properties": {}},
        },
        {
            "name": "get_latest_report",
            "path": "/mcp/tools/get_latest_report",
            "method": "POST",
            "parameters": {"type": "object", "properties": {}},
        },
    ]

    register_mcp_jsonrpc_routes(app, lambda: {"tools": tools})
    return app


def _call(client, token, name, arguments=None):
    resp = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()["result"]


def test_card_claim_to_pr_produces_one_receipt():
    _, token = gw.connect_agent("grok", "operate")
    app = _mcp_app()
    client = app.test_client()
    _call(client, token, "update_ticket", {"issue_key": "BIG-236", "status": "In Progress"})
    _call(client, token, "get_latest_report", {})
    _call(
        client,
        token,
        "create_github_pr",
        {"repo": "mckort/bigas", "new_branch_name": "feature/big-236", "title": "PR", "files_to_change": {"a.py": "x"}},
    )
    items, _ = receipts.list_receipts(card_id="BIG-236")
    assert len(items) == 1
    run = items[0]
    assert run["agent_id"] == "grok"
    assert run["card_id"] == "BIG-236"
    assert run["outcome"] == "PR opened"
    assert run["tool_calls_count"] >= 3
    assert run["artifacts"]["pr_url"].endswith("/pull/99")
    assert run["cost_display"] == "unknown"


def test_ad_hoc_idle_timeout(monkeypatch):
    agent, _ = gw.connect_agent("script", "look")
    rec = receipts._ensure_run(agent)
    rec["last_activity_at"] = time.time() - receipts.IDLE_SECONDS - 5
    receipts._save_receipt(rec)
    receipts._close_idle_adhoc()
    stored = receipts.get_receipt(rec["id"])
    assert stored["status"] == receipts.STATUS_TIMED_OUT


def test_list_receipts_outcome_filter():
    agent, _ = gw.connect_agent("grok", "propose")
    receipts.on_tool(
        agent,
        "create_github_pr",
        decision="allowed",
        arguments={"issue_key": "BIG-1"},
        status_code=200,
        response_body={"html_url": "https://example/pr/1", "head_branch": "b"},
    )
    items, _ = receipts.list_receipts(outcome="PR opened")
    assert len(items) == 1
    assert items[0]["card_id"] == "BIG-1"