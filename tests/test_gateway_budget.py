"""Monthly gateway budgets: 80% warn, 100% pause, owner exempt."""
from __future__ import annotations

import pytest
from flask import Flask, jsonify

from app import register_mcp_jsonrpc_routes
from bigas.gateway import budget
from bigas.gateway import service as gw
from bigas.gateway.store import get_gateway_store, reset_gateway_store_for_tests

OWNER_KEY = "owner-key-123"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "on")
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("DISCORD_WEBHOOK_URL_PRODUCT", "https://discord.test/webhook")
    reset_gateway_store_for_tests()
    gw.reset_cache_for_tests()
    posts = []
    monkeypatch.setattr(
        "bigas.discord_webhook.post_to_discord",
        lambda url, msg, **kw: posts.append(msg),
    )
    yield {"posts": posts}
    reset_gateway_store_for_tests()
    gw.reset_cache_for_tests()


def _app():
    app = Flask(__name__)
    app.config["BIGAS_ACCESS_MODE"] = "restricted"
    app.config["BIGAS_ACCESS_KEYS"] = {OWNER_KEY}
    app.config["BIGAS_ACCESS_HEADER"] = "X-Bigas-Access-Key"

    def handler():
        return jsonify({"summary": "ok"})

    handler.__name__ = "h_report"
    app.add_url_rule("/mcp/tools/get_latest_report", view_func=handler, methods=["POST"])

    def deploy():
        return jsonify({"summary": "trigger_deployment ran"})

    deploy.__name__ = "h_deploy"
    app.add_url_rule("/mcp/tools/trigger_deployment", view_func=deploy, methods=["POST"])

    def crawler():
        return jsonify({"summary": "update_cloudflare_crawler_policy ran"})

    crawler.__name__ = "h_crawler"
    app.add_url_rule(
        "/mcp/tools/update_cloudflare_crawler_policy", view_func=crawler, methods=["POST"]
    )

    def manifest():
        return {
            "tools": [
                {
                    "name": "get_latest_report",
                    "description": "x",
                    "path": "/mcp/tools/get_latest_report",
                    "method": "POST",
                    "parameters": {"type": "object", "properties": {}},
                },
                {
                    "name": "trigger_deployment",
                    "description": "x",
                    "path": "/mcp/tools/trigger_deployment",
                    "method": "POST",
                    "parameters": {"type": "object", "properties": {}},
                },
                {
                    "name": "update_cloudflare_crawler_policy",
                    "description": "x",
                    "path": "/mcp/tools/update_cloudflare_crawler_policy",
                    "method": "POST",
                    "parameters": {"type": "object", "properties": {}},
                },
            ]
        }

    register_mcp_jsonrpc_routes(app, manifest)
    return app


def _call(client, token, name="get_latest_report"):
    resp = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": {"project_key": "GPWW"}},
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    return resp.get_json()["result"]


def test_ten_call_cap_pauses_on_eleventh(_env):
    _, token = gw.connect_agent("grok", "look", projects={"GPWW": "look"})
    gw.update_agent("grok", monthly_call_limit=10)
    client = _app().test_client()
    for i in range(10):
        result = _call(client, token)
        assert result["isError"] is False, i
    assert any("80%" in p for p in _env["posts"])
    result = _call(client, token)
    assert result["isError"] is True
    assert "budget" in result["structuredContent"]["error"].lower() or result["structuredContent"].get("code") == "budget_exhausted"
    agent = gw.get_agent("grok")
    assert agent["paused_by_budget"] is True
    assert agent["paused_by_budget_month"] == budget.current_month()
    assert agent["suspended"] is True
    assert any("80%" in p for p in _env["posts"])
    assert any("100%" in p or "paused" in p for p in _env["posts"])
    audit = gw.recent_activity("grok")
    assert any(r.get("decision") == "budget_warning" for r in audit)
    assert any(r.get("decision") == "budget_pause" for r in audit)
    result2 = _call(client, token)
    assert result2["isError"] is True


def test_eighty_percent_warning_once(_env, monkeypatch):
    _, token = gw.connect_agent("grok", "look", projects={"GPWW": "look"})
    gw.update_agent("grok", monthly_call_limit=10)
    client = _app().test_client()
    for _ in range(7):
        _call(client, token)
    assert _env["posts"] == []
    _call(client, token)
    assert any("80%" in p for p in _env["posts"])
    agent = gw.get_agent("grok")
    assert agent["warning_80_sent_month"] == budget.current_month()
    _call(client, token)
    assert len([p for p in _env["posts"] if "80%" in p]) == 1


def test_owner_never_blocked(_env):
    _, token = gw.connect_agent("grok", "look")
    gw.update_agent("grok", monthly_call_limit=2)
    client = _app().test_client()
    for _ in range(5):
        result = _call(client, OWNER_KEY)
        assert result["isError"] is False
    usage = budget.get_monthly_usage(budget.OWNER_STATS_ID)
    assert usage["calls_total"] >= 5
    assert budget.get_monthly_usage("owner-key")["calls_total"] == 0
    summary = budget.gateway_usage_summary()
    owner = next(row for row in summary if row["id"] == budget.OWNER_STATS_ID)
    assert owner["used"]["calls"] >= 5


def test_resume_budget(_env):
    _, token = gw.connect_agent("grok", "look", projects={"GPWW": "look"})
    gw.update_agent("grok", monthly_call_limit=1)
    client = _app().test_client()
    _call(client, token)
    _call(client, token)
    assert gw.get_agent("grok")["paused_by_budget"]
    gw.update_agent("grok", resume_budget=True, suspended=False)
    agent = gw.get_agent("grok")
    assert not agent["paused_by_budget"]
    assert not agent.get("paused_by_budget_month")
    assert not agent["suspended"]


def test_monthly_usage_resets_by_month_key():
    store = get_gateway_store()
    key_a = budget._metric_key("grok", "calls_total", "2025-11")
    store.incr_counter(key_a, 5)
    assert budget.get_monthly_usage("grok", "2025-11")["calls_total"] == 5
    assert budget.get_monthly_usage("grok", "2025-12")["calls_total"] == 0


def test_record_call_tracks_bigas_usd_and_converted_spend(monkeypatch):
    monkeypatch.setenv("BIGAS_BUDGET_USD_SEK", "10")
    agent = {"id": "grok-growth", "kind": "agent", "budget_currency": "SEK"}
    budget.record_call(agent, "get_latest_report", spend=12.5, bigas_usd=1.25)
    usage = budget.get_monthly_usage("grok-growth")
    assert usage["calls_total"] == 1
    assert usage["bigas_cost_usd"] == 1.25
    assert usage["spend_total"] == 12.5
    view = budget.budget_view({**agent, "monthly_spend_limit": 100})
    assert view["used"]["bigas_usd"] == 1.25
    assert view["used"]["spend"] == 12.5


def test_request_cost_context_accumulates_usd():
    from bigas.gateway import request_cost

    with request_cost.track_gateway_agent_cost("grok-growth"):
        assert request_cost.current_gateway_agent_id() == "grok-growth"
        request_cost.add_bigas_cost_usd(0.4)
        request_cost.add_bigas_cost_usd(0.15)
        assert request_cost.take_bigas_cost_usd() == 0.55
        assert request_cost.usd_to_budget_units(0.55, "SEK") == 5.5
        assert request_cost.usd_to_budget_units(0.55, "USD") == 0.55
    assert request_cost.current_gateway_agent_id() is None
    assert request_cost.take_bigas_cost_usd() == 0.0


def test_whoami_includes_budget(_env):
    _, token = gw.connect_agent("grok", "look")
    gw.update_agent("grok", monthly_call_limit=100)
    client = _app().test_client()
    result = _call(client, token, "gateway_whoami")
    data = result["structuredContent"]
    assert data["budget"]["limits"]["calls"] == 100


def test_owner_ids_share_one_usage_total(_env):
    budget.record_call({"id": "owner-key", "kind": "owner"}, "get_latest_report")
    budget.record_call({"id": "owner-oauth:a@b.c", "kind": "owner"}, "trigger_deployment")
    usage = budget.get_monthly_usage(budget.OWNER_STATS_ID)
    assert usage["calls_total"] == 2
    assert usage["calls_operate"] == 1
    assert budget.get_monthly_usage("owner-key")["calls_total"] == 0
    assert budget.get_monthly_usage("owner-oauth:a@b.c")["calls_total"] == 0


def test_owner_record_call_keeps_bigas_usd(monkeypatch):
    monkeypatch.setenv("BIGAS_BUDGET_USD_SEK", "10")
    budget.record_call(
        {"id": "owner-key", "kind": "owner", "budget_currency": "SEK"},
        "get_latest_report",
        spend=10.0,
        bigas_usd=1.0,
    )
    usage = budget.get_monthly_usage(budget.OWNER_STATS_ID)
    assert usage["calls_total"] == 1
    assert usage["bigas_cost_usd"] == 1.0
    assert usage["spend_total"] == 10.0
    summary = budget.gateway_usage_summary()
    owner = next(row for row in summary if row["id"] == budget.OWNER_STATS_ID)
    assert owner["used"]["bigas_usd"] == 1.0
    assert owner["used"]["spend"] == 10.0


def test_owner_without_id_attributes_bigas_usd(_env, monkeypatch):
    from app import _gateway_call
    from bigas.gateway import request_cost

    def dispatch(path, method, args):
        request_cost.add_bigas_cost_usd(1.25)
        return 200, {"ok": True}, "ok"

    monkeypatch.setattr(
        "bigas.gateway.service.dispatch_with_owner_key",
        lambda app, agent=None: dispatch,
    )
    result = _gateway_call(
        _app(),
        {"id": "", "kind": "owner", "name": "You", "budget_currency": "SEK"},
        {"name": "get_latest_report", "path": "/mcp/tools/get_latest_report", "method": "POST"},
        {},
    )
    assert result["isError"] is False
    usage = budget.get_monthly_usage(budget.OWNER_STATS_ID)
    assert usage["bigas_cost_usd"] == 1.25
    assert usage["spend_total"] == 12.5
    assert usage["calls_total"] == 1


def test_approved_operate_call_counts_once(_env):
    app = _app()
    _, token = gw.connect_agent("grok", "operate", projects={"GPWW": "operate"})
    gw.update_agent("grok", monthly_operate_limit=1, monthly_call_limit=10)
    client = app.test_client()
    held = _call(client, token, "update_cloudflare_crawler_policy")
    assert held["isError"] is False
    pending = held["structuredContent"]
    assert pending["status"] == "pending_approval"
    held_usage = budget.get_monthly_usage("grok")
    assert held_usage["calls_total"] == 0
    assert held_usage["calls_operate"] == 0

    with app.app_context():
        done = gw.approve_approval(
            pending["approval_id"], by="me", dispatch=gw.dispatch_with_owner_key(app)
        )
    assert done["status"] == "succeeded"
    usage = budget.get_monthly_usage("grok")
    assert usage["calls_total"] == 1
    assert usage["calls_operate"] == 1

    again = _call(client, token, "update_cloudflare_crawler_policy")
    assert again["isError"] is True
    assert again["structuredContent"].get("code") == "budget_exhausted"


def test_denied_operate_call_does_not_count(_env):
    _, token = gw.connect_agent("grok", "operate", projects={"GPWW": "operate"})
    gw.update_agent("grok", monthly_operate_limit=2)
    pending = _call(_app().test_client(), token, "update_cloudflare_crawler_policy")["structuredContent"]
    gw.deny_approval(pending["approval_id"], by="me", note="no")
    usage = budget.get_monthly_usage("grok")
    assert usage["calls_total"] == 0
    assert usage["calls_operate"] == 0


def test_budget_pause_clears_when_the_month_rolls(_env, monkeypatch):
    _, token = gw.connect_agent("grok", "look", projects={"GPWW": "look"})
    gw.update_agent("grok", monthly_call_limit=1)
    client = _app().test_client()
    assert _call(client, token)["isError"] is False
    blocked = _call(client, token)
    assert blocked["isError"] is True
    agent = gw.get_agent("grok")
    assert agent["paused_by_budget"] is True
    assert agent["paused_by_budget_month"] == budget.current_month()
    assert budget.budget_view(agent)["paused_by_budget"] is True
    assert gw.get_agent("grok")["suspended"] is True

    monkeypatch.setattr(budget, "current_month", lambda now=None: "2099-01")
    view = budget.budget_view(gw.get_agent("grok"))
    assert view["paused_by_budget"] is False
    agent = gw.get_agent("grok")
    assert agent["paused_by_budget"] is False
    assert not agent.get("paused_by_budget_month")
    assert agent["suspended"] is False
    assert _call(client, token)["isError"] is False


def test_cursor_cap_optional(_env, monkeypatch):
    budget.set_cursor_runs_limit(2)
    assert budget.check_cursor_implement_launch() is None
    budget.record_cursor_implement_launch()
    budget.record_cursor_implement_launch()
    assert budget.check_cursor_implement_launch() is not None
