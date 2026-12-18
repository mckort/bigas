"""Agent gateway: access levels, approvals, limits and the /mcp integration."""
from __future__ import annotations

import pytest
from flask import Flask, jsonify, request

from app import register_mcp_jsonrpc_routes
from bigas.gateway import policy
from bigas.gateway import service as gw
from bigas.gateway import services as gw_services
from bigas.gateway.store import reset_gateway_store_for_tests
from bigas.gateway import tiers
from bigas.gateway.tiers import (
    ACT,
    FINANCIAL_TOOLS,
    IRREVERSIBLE_TOOLS,
    LOOK,
    NEVER,
    PROPOSE,
    TOOL_TIERS,
    tool_tier,
)
from bigas.oauth.store import reset_oauth_store_for_tests

OWNER_KEY = "owner-key-123"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "on")
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("SERVER_URL", "https://bigas.example.test")
    monkeypatch.delenv("DISCORD_WEBHOOK_URL_GATEWAY", raising=False)
    monkeypatch.delenv("DISCORD_WEBHOOK_URL_CHIEF", raising=False)
    monkeypatch.delenv("DISCORD_WEBHOOK_URL_PRODUCT", raising=False)
    reset_gateway_store_for_tests()
    reset_oauth_store_for_tests()
    gw.reset_cache_for_tests()
    yield
    reset_gateway_store_for_tests()
    gw.reset_cache_for_tests()


TOOLS = [
    "get_latest_report",
    "create_ticket",
    "trigger_deployment",
    "update_cloudflare_crawler_policy",
    "prepare_deploy",
    "get_deploy_risk_report",
    "confirm_deploy",
    "cancel_deploy",
    "cherry_pick_hotfix",
    "cleanup_old_reports",
]


def _agent(level: str, **extra):
    row = {
        "id": "g",
        "name": "grok",
        "kind": "agent",
        "level": level,
        "projects": {k: level for k in gw_services.portfolio_keys_for_ui()},
        "services": gw_services.preset_services_for_level(level),
    }
    row.update(extra)
    return row


def _connect(name: str = "grok", level: str = "look"):
    """Connect an agent with every portfolio project enabled at ``level`` (test helper)."""
    agent, token = gw.connect_agent(name, level)
    gw.update_agent(
        agent["id"],
        projects={k: level for k in gw_services.portfolio_keys_for_ui()},
    )
    return gw.get_agent(agent["id"]), token


def _app():
    app = Flask(__name__)
    app.config["BIGAS_ACCESS_MODE"] = "restricted"
    app.config["BIGAS_ACCESS_KEYS"] = {OWNER_KEY}
    app.config["BIGAS_ACCESS_HEADER"] = "X-Bigas-Access-Key"
    calls = []
    app.config["CALLS"] = calls

    def make(name):
        def handler():
            calls.append((name, request.get_json(silent=True), request.headers.get("X-Bigas-Access-Key")))
            return jsonify({"summary": f"{name} ran", "args": request.get_json(silent=True)})

        handler.__name__ = f"h_{name}"
        app.add_url_rule(f"/mcp/tools/{name}", view_func=handler, methods=["POST"])

    for name in TOOLS:
        make(name)

    def manifest():
        return {
            "tools": [
                {"name": n, "description": n, "path": f"/mcp/tools/{n}", "method": "POST",
                 "parameters": {"type": "object", "properties": {}}}
                for n in TOOLS
            ]
        }

    register_mcp_jsonrpc_routes(app, manifest)
    return app


def _rpc(client, token, method, params=None):
    resp = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers={"Authorization": f"Bearer {token}"},
    )
    return resp


def _call(client, token, name, arguments=None):
    resp = _rpc(client, token, "tools/call", {"name": name, "arguments": arguments or {}})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()["result"]


# ------------------------------------------------------------------ tiers and policy


def test_all_catalog_tools_explicitly_tiered():
    catalog = gw_services.catalog_tool_names()
    missing = sorted(t for t in catalog if t not in TOOL_TIERS)
    assert not missing, f"Add explicit TOOL_TIERS entries: {missing}"


def test_google_ads_health_check_tier():
    assert tool_tier("google_ads_health_check") == LOOK


def test_irreversible_and_financial_tools_are_cataloged():
    catalog = gw_services.catalog_tool_names()
    for name in IRREVERSIBLE_TOOLS | FINANCIAL_TOOLS:
        assert name in catalog, name
        assert name in TOOL_TIERS, name


_OPERATE_DIRECT = frozenset(
    {
        "trigger_deployment",
        "fix_failed_deployment",
        "create_release_notes",
        "ship_project_release",
        "mark_project_release_released",
        "cherry_pick_hotfix",
        "prepare_deploy",
        "confirm_deploy",
        "cancel_deploy",
        "get_deploy_risk_report",
    }
)


@pytest.mark.parametrize(
    "tool",
    sorted((IRREVERSIBLE_TOOLS | FINANCIAL_TOOLS) - _OPERATE_DIRECT),
)
def test_safety_tagged_tools_hold_at_operate_with_write(tool):
    agent = _agent("operate")
    defn = gw_services.service_for_tool(tool)
    assert defn is not None, tool
    agent["services"] = {**agent["services"], defn.id: gw_services.SERVICE_WRITE}
    d = policy.decide(agent, tool, arguments={"project_key": "BIG"})
    assert d.outcome == policy.HOLD, (tool, d.code, d.reason)
    assert d.code == "approval_required_safety_tier"


@pytest.mark.parametrize("tool", sorted(_OPERATE_DIRECT))
def test_operate_direct_tools_allow_on_operate_project(tool):
    agent = _agent("operate")
    defn = gw_services.service_for_tool(tool)
    assert defn is not None, tool
    agent["services"] = {**agent["services"], defn.id: gw_services.SERVICE_WRITE}
    d = policy.decide(agent, tool, arguments={"project_key": "BIG"})
    assert d.outcome == policy.ALLOW, (tool, d.code, d.reason)


def test_social_post_tools_visible_with_x_twitter_write():
    agent = _agent("propose", projects={"MYL": "propose"})
    agent["services"] = {
        **gw_services.preset_services_for_level("propose"),
        "x_twitter": gw_services.SERVICE_WRITE,
    }
    assert policy.tool_visible(agent, "list_social_posts")
    assert policy.tool_visible(agent, "get_social_posting_brief")
    assert policy.tool_visible(agent, "create_social_post")
    assert policy.tool_visible(agent, "update_social_post")
    assert not policy.tool_visible(agent, "seed_social_posts")

    look = _agent("look", projects={"MYL": "look"})
    look["services"] = {
        **gw_services.preset_services_for_level("look"),
        "x_twitter": gw_services.SERVICE_READ,
    }
    assert policy.tool_visible(look, "list_social_posts")
    assert policy.tool_visible(look, "get_social_posting_brief")
    assert not policy.tool_visible(look, "create_social_post")
    d = policy.decide(look, "create_social_post", arguments={"project_key": "MYL"})
    assert d.outcome == policy.DENY


def test_ads_write_tools_require_financial_tag():
    for sid, defn in gw_services.CATALOG.items():
        if not sid.endswith("_ads"):
            continue
        for tool in defn.write_tools:
            assert tool in FINANCIAL_TOOLS, (
                f"{tool} is a write tool on {sid}; add it to FINANCIAL_TOOLS in tiers.py"
            )


def test_unknown_tools_need_approval_and_reads_are_look():
    assert tool_tier("brand_new_tool") == ACT
    assert tool_tier("fetch_something_new") == LOOK
    assert tool_tier("create_ticket") == PROPOSE
    assert tool_tier("heal_base_conflicts") == LOOK
    assert tool_tier("run_up_next") == PROPOSE
    assert tool_tier("cleanup_old_reports") == NEVER
    assert tool_tier("draft_external_publish") == PROPOSE
    assert tool_tier("publish_external_channel") == ACT
    assert "publish_external_channel" not in IRREVERSIBLE_TOOLS
    assert "update_cloudflare_crawler_policy" in IRREVERSIBLE_TOOLS


def test_levels_decide_in_plain_words():
    look = _agent("look")
    d = policy.decide(look, "create_ticket", arguments={"project_key": "BIG"})
    assert d.outcome == policy.DENY
    assert "Propose" in d.reason and "cockpit" in d.reason

    operate = _agent("operate")
    assert policy.decide(operate, "create_ticket").outcome == policy.ALLOW
    assert (
        policy.decide(operate, "trigger_deployment", arguments={"project_key": "BIG"}).outcome
        == policy.ALLOW
    )
    assert policy.decide(operate, "cleanup_old_reports").outcome == policy.DENY


def test_owner_always_allowed_even_when_paused():
    owner = gw.owner_agent("owner-key", "You")
    assert policy.decide(owner, "trigger_deployment", paused=True).outcome == policy.ALLOW


def test_limits_deny_with_reset_hint():
    agent = _agent("propose")
    d = policy.decide(agent, "create_ticket", used={"proposals_per_day": 20})
    assert d.outcome == policy.DENY and d.code == "limit_reached"
    assert "resets" in d.reason


def test_agent_limit_override_raises_cap():
    agent = _agent("propose", limits={"proposals_per_day": 40})
    assert policy.level_limits(agent)["proposals_per_day"] == 40
    assert policy.decide(agent, "create_ticket", used={"proposals_per_day": 20}).outcome == policy.ALLOW
    d = policy.decide(agent, "create_ticket", used={"proposals_per_day": 40})
    assert d.outcome == policy.DENY and d.code == "limit_reached"


def test_update_agent_limits_and_agent_view():
    gw.connect_agent("grok", "propose")
    agent = gw.update_agent("grok", limits={"proposals_per_day": 40})
    view = gw.agent_view(agent)
    proposals = next(l for l in view["limits"] if l["key"] == "proposals_per_day")
    assert proposals == {
        "key": "proposals_per_day",
        "label": "proposals per day",
        "used": 0,
        "max": 40,
        "default": 20,
        "permanent_max": 40,
        "overridden": True,
        "boosted": False,
        "boost_until": None,
    }
    cleared = gw.agent_view(gw.update_agent("grok", limits={}))
    proposals = next(l for l in cleared["limits"] if l["key"] == "proposals_per_day")
    assert proposals["max"] == 20 and proposals["overridden"] is False
    assert proposals["boosted"] is False and proposals["permanent_max"] == 20


def test_limit_boost_raises_for_24h_then_reverts(monkeypatch):
    gw.connect_agent("grok", "propose")
    gw.update_agent("grok", limits={"proposals_per_day": 40})
    fixed_now = 1_700_000_000.0
    monkeypatch.setattr(gw.time, "time", lambda: fixed_now)
    monkeypatch.setattr(policy.time, "time", lambda: fixed_now)

    agent = gw.apply_limit_boosts("grok", {"proposals_per_day": 200})
    assert agent["limits"] == {"proposals_per_day": 40}
    boost = agent["limit_boosts"]["proposals_per_day"]
    assert boost["max"] == 200
    assert boost["until"] == fixed_now + policy.LIMIT_BOOST_HOURS * 3600
    assert policy.level_limits(agent)["proposals_per_day"] == 200
    assert policy.permanent_level_limits(agent)["proposals_per_day"] == 40
    assert policy.decide(agent, "create_ticket", used={"proposals_per_day": 150}).outcome == policy.ALLOW

    view = gw.agent_view(agent)
    proposals = next(l for l in view["limits"] if l["key"] == "proposals_per_day")
    assert proposals["max"] == 200
    assert proposals["permanent_max"] == 40
    assert proposals["overridden"] is True
    assert proposals["boosted"] is True
    assert proposals["boost_until"] == boost["until"]

    after = fixed_now + policy.LIMIT_BOOST_HOURS * 3600 + 1
    monkeypatch.setattr(gw.time, "time", lambda: after)
    monkeypatch.setattr(policy.time, "time", lambda: after)
    agent = gw.get_agent("grok")
    assert policy.level_limits(agent)["proposals_per_day"] == 40
    assert policy.decide(agent, "create_ticket", used={"proposals_per_day": 40}).code == "limit_reached"
    view = gw.agent_view(agent)
    proposals = next(l for l in view["limits"] if l["key"] == "proposals_per_day")
    assert proposals["max"] == 40 and proposals["boosted"] is False
    assert gw.get_agent("grok").get("limit_boosts") == {}


def test_active_limit_boost_rejects_non_finite_and_bool():
    now = 1_700_000_000.0
    future = now + 3600
    assert policy.active_limit_boost({"max": 10, "until": future}, now) == {
        "max": 10,
        "until": float(future),
    }
    for until in (float("nan"), float("inf"), float("-inf")):
        assert policy.active_limit_boost({"max": 10, "until": until}, now) is None
    assert policy.active_limit_boost({"max": True, "until": future}, now) is None
    assert policy.active_limit_boost({"max": False, "until": future}, now) is None
    assert policy.active_limit_boost({"max": 10, "until": True}, now) is None
    assert policy.active_limit_boost({"max": 10, "until": False}, now) is None
    agent = _agent(
        "propose",
        limit_boosts={"proposals_per_day": {"max": 200, "until": float("inf")}},
    )
    assert policy.level_limits(agent, now)["proposals_per_day"] == 20


def test_limit_boost_rejects_fractional_max_and_bad_until(monkeypatch):
    gw.connect_agent("grok", "propose")
    fixed_now = 1_700_000_000.0
    monkeypatch.setattr(gw.time, "time", lambda: fixed_now)
    gw.apply_limit_boosts("grok", {"proposals_per_day": 200, "calls_per_hour": 50})
    before = gw.get_agent("grok")["limit_boosts"]

    for bad in (20.5, {"max": 20.5}):
        with pytest.raises(gw.GatewayError, match="whole number"):
            gw.apply_limit_boosts("grok", {"proposals_per_day": bad})

    kept = gw.apply_limit_boosts("grok", {"proposals_per_day": 200.0})
    assert kept["limit_boosts"]["proposals_per_day"]["max"] == 200

    for bad in ("nan", "inf", "-inf", float("nan"), float("inf"), float("-inf"), True, False):
        with pytest.raises(gw.GatewayError, match="until"):
            gw.update_agent(
                "grok",
                limit_boosts={"calls_per_hour": {"max": 80, "until": bad}},
            )
    after = gw.get_agent("grok")["limit_boosts"]
    assert after["proposals_per_day"]["max"] == 200
    assert after["calls_per_hour"] == before["calls_per_hour"]


def test_expired_boost_until_clears_that_key_only(monkeypatch):
    gw.connect_agent("grok", "propose")
    fixed_now = 1_700_000_000.0
    monkeypatch.setattr(gw.time, "time", lambda: fixed_now)
    monkeypatch.setattr(policy.time, "time", lambda: fixed_now)
    gw.apply_limit_boosts("grok", {"proposals_per_day": 200, "calls_per_hour": 50})
    agent = gw.update_agent(
        "grok",
        limit_boosts={"proposals_per_day": {"max": 200, "until": fixed_now - 1}},
    )
    assert "proposals_per_day" not in agent["limit_boosts"]
    assert agent["limit_boosts"]["calls_per_hour"]["max"] == 50
    assert policy.level_limits(agent)["proposals_per_day"] == 20
    assert policy.level_limits(agent)["calls_per_hour"] == 50

    cleared = gw.update_agent("grok", limit_boosts={"calls_per_hour": None})
    assert cleared["limit_boosts"] == {}


def test_permanent_limit_save_clears_all_boosts(monkeypatch):
    gw.connect_agent("grok", "propose")
    fixed_now = 1_700_000_000.0
    monkeypatch.setattr(gw.time, "time", lambda: fixed_now)
    monkeypatch.setattr(policy.time, "time", lambda: fixed_now)
    gw.apply_limit_boosts("grok", {"proposals_per_day": 200, "calls_per_hour": 50})
    agent = gw.update_agent("grok", limits={"proposals_per_day": 60})
    assert agent["limits"] == {"proposals_per_day": 60}
    assert agent.get("limit_boosts") == {}
    assert policy.level_limits(agent)["proposals_per_day"] == 60
    assert policy.level_limits(agent)["calls_per_hour"] == 300


def test_cli_limit_for_24h(capsys, monkeypatch):
    gw.connect_agent("grok", "propose")
    gw.update_agent("grok", limits={"proposals_per_day": 40})
    fixed_now = 1_700_000_000.0
    monkeypatch.setattr(gw.time, "time", lambda: fixed_now)
    monkeypatch.setattr(policy.time, "time", lambda: fixed_now)
    from bigas.gateway.__main__ import main

    assert main(["limit", "grok", "proposals_per_day", "200", "--for", "24h"]) == 0
    out = capsys.readouterr().out
    assert "200" in out and "40" in out
    agent = gw.get_agent("grok")
    assert agent["limits"] == {"proposals_per_day": 40}
    assert agent["limit_boosts"]["proposals_per_day"]["max"] == 200


def test_update_agent_limits_null_clears_overrides():
    gw.connect_agent("grok", "propose")
    gw.update_agent("grok", limits={"proposals_per_day": 40, "calls_per_hour": 10})
    cleared = gw.update_agent("grok", limits=None)
    assert cleared["limits"] == {}
    view = gw.agent_view(cleared)
    proposals = next(l for l in view["limits"] if l["key"] == "proposals_per_day")
    calls = next(l for l in view["limits"] if l["key"] == "calls_per_hour")
    assert proposals["max"] == 20 and proposals["overridden"] is False
    assert calls["max"] == 300 and calls["overridden"] is False


def test_update_agent_limits_reject_booleans_and_non_integers():
    gw.connect_agent("grok", "propose")
    gw.update_agent("grok", limits={"proposals_per_day": 40})
    for bad in (True, False, "abc", -1):
        with pytest.raises(gw.GatewayError, match="proposals_per_day"):
            gw.update_agent("grok", limits={"proposals_per_day": bad})
    assert gw.get_agent("grok")["limits"] == {"proposals_per_day": 40}


def test_cli_limit_sets_number_and_rejects_text(capsys):
    gw.connect_agent("grok", "propose")
    from bigas.gateway.__main__ import main

    assert main(["limit", "grok", "proposals_per_day", "40"]) == 0
    assert "40" in capsys.readouterr().out
    assert gw.get_agent("grok")["limits"]["proposals_per_day"] == 40

    assert main(["limit", "grok", "proposals_per_day", "abc"]) == 1
    err = capsys.readouterr().err
    assert "whole number" in err
    assert "Traceback" not in err
    assert gw.get_agent("grok")["limits"]["proposals_per_day"] == 40


def test_deny_list_and_allow_list_only_narrow():
    agent = _agent("operate", deny_tools=["create_*"])
    assert policy.decide(agent, "create_ticket").code == "denied_tool"
    agent = _agent("look", allow_tools=["*"])
    agent["services"] = {**agent["services"], "deploy_sites": gw_services.SERVICE_WRITE}
    assert policy.decide(agent, "trigger_deployment").outcome == policy.HOLD
    assert policy.decide(agent, "trigger_deployment").code == "approval_required_safety_tier"


def test_safety_tags_classify_irreversible_tools():
    assert "trigger_deployment" in IRREVERSIBLE_TOOLS
    assert tiers.is_irreversible("trigger_deployment")
    assert not tiers.is_financial("trigger_deployment")
    assert not tiers.requires_safety_approval("create_ticket")
    assert "create_github_pr" not in IRREVERSIBLE_TOOLS
    assert not tiers.requires_safety_approval("create_github_pr")
    assert "ship_project_release" in IRREVERSIBLE_TOOLS
    assert "mark_project_release_released" in IRREVERSIBLE_TOOLS
    assert tiers.tool_tier("ship_project_release") == tiers.ACT
    assert tiers.tool_tier("mark_project_release_released") == tiers.ACT


def test_create_github_pr_is_a_propose_action():
    agent = _agent("propose")
    d = policy.decide(agent, "create_github_pr")
    assert d.outcome == policy.ALLOW
    assert d.counters == ["calls_per_hour", "proposals_per_day"]
    capped = policy.decide(agent, "create_github_pr", used={"proposals_per_day": 20})
    assert capped.outcome == policy.DENY and capped.code == "limit_reached"
    look = _agent("look")
    assert policy.decide(look, "create_github_pr", arguments={"project_key": "BIG"}).code == "level_too_low"


@pytest.mark.parametrize("level", ["look", "propose"])
def test_safety_approval_requests_capped_at_every_level(level):
    agent = _agent(level)
    agent["services"] = {**agent["services"], "deploy_sites": gw_services.SERVICE_WRITE}
    assert policy.level_limits(agent)["approval_requests_per_day"] == 10
    held = policy.decide(agent, "trigger_deployment", used={"approval_requests_per_day": 9})
    assert held.outcome == policy.HOLD
    assert held.counters == ["calls_per_hour", "approval_requests_per_day"]
    denied = policy.decide(agent, "trigger_deployment", used={"approval_requests_per_day": 10})
    assert denied.outcome == policy.DENY and denied.code == "limit_reached"


def test_operate_trigger_deployment_runs_without_approval_quota():
    agent = _agent("operate")
    agent["services"] = {**agent["services"], "deploy_sites": gw_services.SERVICE_WRITE}
    d = policy.decide(
        agent, "trigger_deployment", arguments={"project_key": "BIG"}, used={"approval_requests_per_day": 99}
    )
    assert d.outcome == policy.ALLOW
    assert d.counters == ["calls_per_hour"]


def test_safety_counters_skip_limits_the_level_does_not_set(monkeypatch):
    custom = {
        **policy.LEVELS,
        "look": {**policy.LEVELS["look"], "limits": {"calls_per_hour": 300}},
    }
    monkeypatch.setattr(policy, "LEVELS", custom)
    agent = _agent("look")
    agent["services"] = {**agent["services"], "deploy_sites": gw_services.SERVICE_WRITE}
    d = policy.decide(agent, "trigger_deployment")
    assert d.outcome == policy.HOLD
    assert d.counters == ["calls_per_hour"]


def test_higher_tier_safety_tools_stay_hidden_unless_allowed():
    look = _agent("look")
    assert policy.tool_visible(look, "get_latest_report")
    assert not policy.tool_visible(look, "trigger_deployment")
    assert not policy.tool_visible(look, "update_cloudflare_crawler_policy")
    assert not policy.tool_visible(look, "create_github_pr")
    granted = dict(look, allow_tools=["trigger_deployment"])
    assert policy.tool_visible(granted, "trigger_deployment")
    assert not policy.tool_visible(granted, "update_cloudflare_crawler_policy")
    propose = _agent("propose")
    assert policy.tool_visible(propose, "create_github_pr")
    assert policy.tool_visible(propose, "fix_failed_deployment")
    assert not policy.tool_visible(propose, "trigger_deployment")
    operate = _agent("operate")
    assert policy.tool_visible(operate, "trigger_deployment")


@pytest.mark.parametrize("level", ["look", "operate"])
def test_irreversible_deploy_retry_held_or_denied_by_level(level):
    agent = _agent(level)
    if level == "look":
        agent["services"] = {**agent["services"], "deploy_sites": gw_services.SERVICE_WRITE}
    d = policy.decide(agent, "fix_failed_deployment", arguments={"project_key": "BIG"})
    if level == "look":
        assert d.outcome == policy.DENY
    else:
        assert d.outcome == policy.ALLOW


@pytest.mark.parametrize("level", ["look", "propose"])
def test_trigger_deployment_denied_without_operate_project(level):
    agent = _agent(level)
    if level == "look":
        denied = policy.decide(agent, "trigger_deployment")
        assert denied.outcome == policy.DENY
        assert denied.code == "service_read_only"
        agent = _agent(level)
    agent["services"] = {**agent["services"], "deploy_sites": gw_services.SERVICE_WRITE}
    d = policy.decide(agent, "trigger_deployment", arguments={"project_key": "BIG"})
    assert d.outcome == policy.DENY
    assert d.code == "level_too_low"


def test_operate_trigger_deployment_direct_on_operate_project():
    agent = _agent("operate")
    agent["services"] = {**agent["services"], "deploy_sites": gw_services.SERVICE_WRITE}
    d = policy.decide(agent, "trigger_deployment", arguments={"project_key": "BIG"})
    assert d.outcome == policy.ALLOW


def test_propose_global_operate_project_trigger_deployment_direct():
    agent = _agent("propose", projects={k: "propose" for k in gw_services.portfolio_keys_for_ui()})
    agent["projects"]["MYL"] = "operate"
    agent["services"] = {**agent["services"], "deploy_sites": gw_services.SERVICE_WRITE}
    assert policy.tool_visible(agent, "trigger_deployment")
    d = policy.decide(agent, "trigger_deployment", arguments={"project_key": "MYL"})
    assert d.outcome == policy.ALLOW
    held = policy.decide(agent, "trigger_deployment", arguments={"project_key": "BIG"})
    assert held.outcome == policy.DENY
    assert held.code == "level_too_low"


def test_propose_irreversible_held_not_allowed_at_propose_level():
    agent = _agent("propose")
    d = policy.decide(agent, "fix_failed_deployment")
    assert d.outcome == policy.HOLD
    assert d.code == "approval_required_safety_tier"


def test_financial_tool_always_held(monkeypatch):
    monkeypatch.setattr(tiers, "FINANCIAL_TOOLS", frozenset({"trigger_deployment"}))
    agent = _agent("operate")
    d = policy.decide(agent, "trigger_deployment")
    assert d.outcome == policy.HOLD
    assert d.code == "approval_required_safety_tier"
    assert "financial" in d.reason


def test_operate_email_recipients_follow_outbound_matrix():
    agent = _agent("operate")
    assert "list_board_recipients" not in IRREVERSIBLE_TOOLS
    denied = policy.decide(
        agent, "list_board_recipients", arguments={"project_key": "BIG"}
    )
    assert denied.outcome == policy.DENY
    assert denied.code == "outbound_off"
    agent["outbound"] = {"BIG": {"email": "approve"}}
    held = policy.decide(
        agent, "list_board_recipients", arguments={"project_key": "BIG"}
    )
    assert held.outcome == policy.HOLD
    assert held.code == "outbound_approve"


# ------------------------------------------------------------------ /mcp integration


def test_owner_key_works_as_today():
    app = _app()
    client = app.test_client()
    result = _call(client, OWNER_KEY, "trigger_deployment", {"x": 1})
    assert result["isError"] is False
    assert app.config["CALLS"][-1][0] == "trigger_deployment"


def test_unknown_token_is_rejected():
    resp = _rpc(_app().test_client(), "bga_nope_nope", "tools/list")
    assert resp.status_code == 401


def test_agent_sees_only_its_tools_plus_gateway_tools():
    _, token = _connect("Grok growth", "look")
    resp = _rpc(_app().test_client(), token, "tools/list")
    names = {t["name"] for t in resp.get_json()["result"]["tools"]}
    assert "get_latest_report" in names
    assert "create_ticket" not in names
    assert "trigger_deployment" not in names
    assert {"gateway_whoami", "get_approval_status", "list_my_approvals"} <= names


def test_operate_agent_lists_trigger_deployment():
    _, token = _connect("grok", "operate")
    names = {t["name"] for t in _rpc(_app().test_client(), token, "tools/list").get_json()["result"]["tools"]}
    assert "trigger_deployment" in names


def test_propose_global_myl_operate_lists_trigger_deployment():
    agent, token = gw.connect_agent(
        "scoped",
        "propose",
        projects={k: "propose" for k in gw_services.portfolio_keys_for_ui()},
    )
    gw.update_agent(agent["id"], projects={**agent["projects"], "MYL": "operate"})
    names = {t["name"] for t in _rpc(_app().test_client(), token, "tools/list").get_json()["result"]["tools"]}
    assert "trigger_deployment" in names


def test_agent_deny_explains_why():
    _, token = _connect("grok", "look")
    result = _call(
        _app().test_client(),
        token,
        "create_ticket",
        {"project_key": "BIG", "summary": "x", "description": "y"},
    )
    assert result["isError"] is True
    assert "Look access" in result["content"][0]["text"]


def test_gateway_whoami_writes_audit_row():
    _, token = _connect("grok", "operate")
    _call(_app().test_client(), token, "gateway_whoami")
    rows = gw.recent_activity("grok")
    assert any(r["tool"] == "gateway_whoami" and r["decision"] == "allowed" for r in rows)
    assert rows[0].get("exec_status") == "success"
    assert rows[0].get("agent_id") == "grok"


def test_approve_recheck_deny_writes_audit(monkeypatch):
    app = _app()
    _, token = _connect("grok", "operate")
    pending = _call(app.test_client(), token, "update_cloudflare_crawler_policy", {"project_key": "BIG"})[
        "structuredContent"
    ]
    real_check = gw.check

    def deny_hotfix(agent, tool, arguments=None):
        if tool == "update_cloudflare_crawler_policy":
            return policy.Decision(policy.DENY, ACT, "Paused now", "paused")
        return real_check(agent, tool, arguments=arguments)

    monkeypatch.setattr(gw, "check", deny_hotfix)
    with pytest.raises(gw.GatewayError, match="Can't run"):
        gw.approve_approval(pending["approval_id"], dispatch=gw.dispatch_with_owner_key(app))
    rows = gw.recent_activity("grok")
    assert any(r["decision"] == "denied" and r["tool"] == "update_cloudflare_crawler_policy" for r in rows)


def test_mutating_tool_aborts_when_pre_audit_fails(monkeypatch):
    from bigas.gateway.store import get_gateway_store

    store = get_gateway_store()
    original = store.add_audit

    def fail_pre_exec(agent_id, entry):
        if entry.get("exec_status") == "pending":
            raise RuntimeError("storage down")
        return original(agent_id, entry)

    monkeypatch.setattr(store, "add_audit", fail_pre_exec)
    app = _app()
    _, token = _connect("grok", "propose")
    result = _call(app.test_client(), token, "create_ticket", {"project_key": "BIG", "summary": "x", "description": "y"})
    assert result["isError"] is True
    assert "audit" in result["content"][0]["text"].lower()
    assert not any(c[0] == "create_ticket" for c in app.config["CALLS"])


def test_look_tool_still_runs_when_audit_write_fails(monkeypatch):
    from bigas.gateway.store import get_gateway_store

    store = get_gateway_store()

    def fail_all(agent_id, entry):
        raise RuntimeError("storage down")

    monkeypatch.setattr(store, "add_audit", fail_all)
    app = _app()
    _, token = _connect("grok", "look")
    result = _call(app.test_client(), token, "get_latest_report", {"project_key": "BIG"})
    assert result["isError"] is False
    assert app.config["CALLS"][-1][0] == "get_latest_report"


def test_mutating_completion_replaces_pre_exec_code():
    app = _app()
    _, token = _connect("grok", "propose")
    result = _call(app.test_client(), token, "create_ticket", {"project_key": "BIG", "summary": "x", "description": "y"})
    assert result["isError"] is False
    row = gw.recent_activity("grok")[0]
    assert row["tool"] == "create_ticket"
    assert row["exec_status"] == "success"
    assert row["code"] == "ok"


def test_mutating_http_failure_sets_error_code(monkeypatch):
    app = _app()

    def fail(path, method, args):
        return 422, {"error": "nope"}, "nope"

    monkeypatch.setattr(gw, "dispatch_with_owner_key", lambda app, agent=None: fail)
    _, token = _connect("grok", "propose")
    result = _call(app.test_client(), token, "create_ticket", {"project_key": "BIG", "summary": "x", "description": "y"})
    assert result["isError"] is True
    row = next(r for r in gw.recent_activity("grok") if r["tool"] == "create_ticket")
    assert row["exec_status"] == "failure"
    assert row["status"] == 422
    assert row["code"] == "error"


def test_mutating_dispatch_exception_completes_audit(monkeypatch):
    app = _app()

    def explode(path, method, args):
        raise RuntimeError("handler exploded")

    monkeypatch.setattr(gw, "dispatch_with_owner_key", lambda app, agent=None: explode)
    _, token = _connect("grok", "propose")
    result = _call(app.test_client(), token, "create_ticket", {"project_key": "BIG", "summary": "x", "description": "y"})
    assert result["isError"] is True
    assert "failed" in result["content"][0]["text"].lower()
    rows = [r for r in gw.recent_activity("grok") if r["tool"] == "create_ticket"]
    assert len(rows) == 1
    assert rows[0]["exec_status"] == "failure"
    assert rows[0]["status"] == 500
    assert rows[0]["code"] == "error"
    assert not any(c[0] == "create_ticket" for c in app.config["CALLS"])


def test_last_used_failure_does_not_abort_mutating_tool(monkeypatch):
    app = _app()
    _, token = _connect("grok", "propose")

    def boom(agent):
        raise RuntimeError("firestore conflict")

    monkeypatch.setattr(gw, "_save_agent", boom)
    result = _call(app.test_client(), token, "create_ticket", {"project_key": "BIG", "summary": "x", "description": "y"})
    assert result["isError"] is False
    row = next(r for r in gw.recent_activity("grok") if r["tool"] == "create_ticket")
    assert row["exec_status"] == "success"
    assert row["code"] == "ok"


def test_touch_updates_caller_last_used_at(monkeypatch):
    agent, _token = _connect("grok", "look")
    store = gw.get_gateway_store()
    saves = {"n": 0}
    real_put = store.put_agent

    def counting_put(row):
        saves["n"] += 1
        return real_put(row)

    monkeypatch.setattr(store, "put_agent", counting_put)
    gw.audit(agent, "get_latest_report", "allowed", exec_status="success")
    assert agent.get("last_used_at")
    after_first = saves["n"]
    assert after_first == 1
    gw.audit(agent, "get_latest_report", "allowed", exec_status="success")
    assert saves["n"] == after_first


def test_list_audit_filters_by_timestamp_range():
    import time as _time

    app = _app()
    client = app.test_client()
    _, token = _connect("grok2", "look")
    _call(client, token, "get_latest_report", {"project_key": "BIG"})
    mid = _time.time()
    _time.sleep(0.01)
    _call(client, token, "get_latest_report", {"project_key": "BIG"})
    from bigas.gateway.store import get_gateway_store

    rows = get_gateway_store().list_audit("grok2", limit=10, since=mid)
    assert len(rows) == 1


def test_agent_allowed_call_runs_with_owner_credential_and_strips_intent():
    app = _app()
    _, token = _connect("grok", "propose")
    result = _call(app.test_client(), token, "create_ticket", {"project_key": "BIG", "summary": "x", "description": "y", "_intent": "track an idea"})
    assert result["isError"] is False
    name, args, key = app.config["CALLS"][-1]
    assert name == "create_ticket" and args == {"project_key": "BIG", "summary": "x", "description": "y"} and key == OWNER_KEY
    rows = gw.recent_activity("grok")
    assert rows[0]["decision"] == "allowed"
    assert set(rows[0]["args"]) == {"project_key", "summary", "description"}


def test_operate_trigger_deployment_runs_directly_via_mcp():
    app = _app()
    client = app.test_client()
    _, token = _connect("grok", "operate")
    result = _call(
        client, token, "trigger_deployment", {"project_key": "BIG", "_intent": "ship the fix"}
    )
    assert result["isError"] is False
    assert result["structuredContent"]["summary"] == "trigger_deployment ran"
    assert app.config["CALLS"][-1][:2] == ("trigger_deployment", {"project_key": "BIG"})
    assert not gw.pending_approvals()


def test_act_tool_is_held_then_runs_exactly_as_sent_after_approval():
    app = _app()
    client = app.test_client()
    _, token = _connect("grok", "operate")
    result = _call(client, token, "update_cloudflare_crawler_policy", {"project_key": "BIG", "_intent": "hotfix"})
    assert result["isError"] is False
    pending = result["structuredContent"]
    assert pending["status"] == "pending_approval"
    assert not any(c[0] == "update_cloudflare_crawler_policy" for c in app.config["CALLS"])

    queue = gw.pending_approvals()
    assert len(queue) == 1 and queue[0]["intent"] == "hotfix"

    with app.app_context():
        done = gw.approve_approval(pending["approval_id"], by="me", dispatch=gw.dispatch_with_owner_key(app))
    assert done["status"] == "succeeded"
    assert app.config["CALLS"][-1][:2] == ("update_cloudflare_crawler_policy", {"project_key": "BIG"})

    status = _call(client, token, "get_approval_status", {"approval_id": pending["approval_id"]})
    assert status["structuredContent"]["status"] == "succeeded"
    assert "update_cloudflare_crawler_policy ran" in status["structuredContent"]["result"]


def test_denied_request_tells_agent_the_note():
    app = _app()
    client = app.test_client()
    _, token = _connect("grok", "operate")
    pending = _call(client, token, "update_cloudflare_crawler_policy", {"project_key": "BIG"})["structuredContent"]
    gw.deny_approval(pending["approval_id"], by="me", note="not on a Friday")
    status = _call(client, token, "get_approval_status", {"approval_id": pending["approval_id"]})
    assert status["structuredContent"]["status"] == "denied"
    assert "not on a Friday" in status["structuredContent"]["message"]


def test_tampered_approval_cannot_run():
    app = _app()
    _, token = _connect("grok", "operate")
    pending = _call(app.test_client(), token, "update_cloudflare_crawler_policy", {"project_key": "BIG"})[
        "structuredContent"
    ]
    store_approval = gw.get_approval(pending["approval_id"])
    store_approval["arguments"] = {"project_key": "EVIL"}
    from bigas.gateway.store import get_gateway_store

    get_gateway_store().put_approval(store_approval)
    with pytest.raises(gw.GatewayError):
        gw.approve_approval(pending["approval_id"], dispatch=gw.dispatch_with_owner_key(app))


def test_expired_request_cannot_be_approved(monkeypatch):
    app = _app()
    _, token = _connect("grok", "operate")
    pending = _call(app.test_client(), token, "update_cloudflare_crawler_policy", {"project_key": "BIG"})[
        "structuredContent"
    ]
    real = gw.time.time
    # Cloudflare Act holds expire after 24h (deploy/hotfix holds are 2h).
    monkeypatch.setattr(gw.time, "time", lambda: real() + 25 * 3600)
    with pytest.raises(gw.GatewayError, match="expired"):
        gw.approve_approval(pending["approval_id"], dispatch=gw.dispatch_with_owner_key(app))


def test_pause_all_stops_agents_and_cancels_pending_but_not_owner():
    app = _app()
    client = app.test_client()
    _, token = _connect("grok", "operate")
    pending = _call(client, token, "update_cloudflare_crawler_policy", {"project_key": "BIG"})["structuredContent"]
    gw.set_paused(True, by="me")
    assert gw.get_approval(pending["approval_id"])["status"] == "cancelled"
    assert _call(client, token, "get_latest_report")["isError"] is True
    assert _call(client, OWNER_KEY, "get_latest_report")["isError"] is False


def test_new_token_revokes_old_one_immediately():
    app = _app()
    client = app.test_client()
    _, token = _connect("grok", "look")
    new = gw.new_token("grok")
    assert _rpc(client, token, "tools/list").status_code == 401
    assert _rpc(client, new, "tools/list").status_code == 200


def test_tool_errors_include_message_in_analytics():
    from bigas.gateway import mcp_analytics

    mcp_analytics.reset_mcp_analytics_for_tests()
    app = _app()
    client = app.test_client()
    _, token = gw.connect_agent("grok", "look")

    denied = _call(client, token, "create_ticket", {"author": "Ada"})
    assert denied["isError"] is True
    missing = _call(client, token, "get_approval_status", {"approval_id": "nope"})
    assert missing["isError"] is True

    by_tool = {
        e["tool_name"]: e
        for e in mcp_analytics.get_mcp_analytics_events_for_tests()
        if e.get("event_type") == "tool_call"
    }
    assert by_tool["create_ticket"]["status"] == "error"
    assert by_tool["create_ticket"]["error_message"]
    assert by_tool["create_ticket"]["arguments"]["author"] == "Ada"
    assert by_tool["get_approval_status"]["status"] == "error"
    assert "approval" in (by_tool["get_approval_status"]["error_message"] or "").lower()
    mcp_analytics.reset_mcp_analytics_for_tests()


def test_whoami_explains_level_and_limits():
    _, token = _connect("grok", "operate")
    result = _call(_app().test_client(), token, "gateway_whoami")
    data = result["structuredContent"]
    assert data["level"] == "operate"
    assert "trigger_deployment" in data["runs_directly"]
    assert "trigger_deployment" not in data["needs_owner_approval"]
    assert "trigger_deployment" in data["irreversible_tools"]
    assert data["financial_tools"] == []
    assert data["safety_tags"]["trigger_deployment"]["irreversible"] is True
    assert "get_latest_report" in data["runs_directly"]
    assert "calls per hour" in data["limits"]
    tips = " ".join(data.get("tips") or [])
    assert "open questions" in tips.lower()
    assert "ready to merge" in tips.lower()
    assert "claim_ticket" in tips
    assert "Deploy, release, and hotfix" in tips
    assert "trigger_deployment" in tips and "run directly" in tips
    assert "outbound matrix" in tips.lower()


def test_whoami_omits_direct_deploy_tip_when_trigger_deployment_is_denied():
    agent, token = _connect("grok", "operate")
    gw.update_agent(
        agent["id"],
        deny_tools=[
            "trigger_deployment",
            "prepare_deploy",
            "get_deploy_risk_report",
            "confirm_deploy",
            "cancel_deploy",
        ],
    )
    result = _call(_app().test_client(), token, "gateway_whoami")
    data = result["structuredContent"]
    assert "trigger_deployment" not in data["runs_directly"]
    assert "prepare_deploy" not in data["runs_directly"]
    tips = " ".join(data.get("tips") or [])
    assert "Deploy, release, and hotfix tools run directly" not in tips
    assert "runs directly on Operate projects" not in tips
    assert "Irreversible and financial tools need owner approval" in tips
    assert "outbound matrix" in tips.lower()


def test_initialize_returns_working_agreement_for_outside_agents():
    from bigas.gateway.working_agreement import mcp_server_instructions

    app = _app()
    client = app.test_client()
    _, token = _connect("grok", "propose")
    resp = _rpc(
        client,
        token,
        "initialize",
        {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test"}},
    )
    assert resp.status_code == 200
    result = resp.get_json()["result"]
    assert result["instructions"] == mcp_server_instructions()
    assert "open questions" in result["instructions"].lower()
    assert "ready to merge" in result["instructions"].lower()
    assert "SHARED" in result["instructions"]
    assert "project_key" in result["instructions"]
    assert "mark_project_release_released" in result["instructions"]
    assert "needs_mark_released" in result["instructions"]

    owner_resp = _rpc(
        client,
        OWNER_KEY,
        "initialize",
        {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "owner"}},
    )
    assert owner_resp.status_code == 200
    assert "instructions" not in owner_resp.get_json()["result"]


def test_look_project_cannot_ask_to_deploy():
    app = _app()
    client = app.test_client()
    agent, token = _connect("grok", "look")
    gw.update_agent(agent["id"], allow_tools=["*"])
    result = _call(client, token, "trigger_deployment", {"project_key": "BIG"})
    assert result["isError"] is True
    assert "Look access" in result["content"][0]["text"]
    assert not any(c[0] == "trigger_deployment" for c in app.config["CALLS"])


def test_propose_project_cannot_ask_to_deploy():
    app = _app()
    client = app.test_client()
    agent, token = _connect("grok", "propose")
    gw.update_agent(agent["id"], allow_tools=["trigger_deployment"])
    result = _call(client, token, "trigger_deployment", {"project_key": "BIG"})
    assert result["isError"] is True
    assert "Propose access" in result["content"][0]["text"]


def test_agent_cannot_read_other_agents_approvals():
    app = _app()
    client = app.test_client()
    _, a = gw.connect_agent("grok", "operate", projects={"BIG": "operate"})
    _, b = gw.connect_agent("other", "operate")
    pending = _call(client, a, "update_cloudflare_crawler_policy", {"project_key": "BIG"})["structuredContent"]
    result = _call(client, b, "get_approval_status", {"approval_id": pending["approval_id"]})
    assert result["isError"] is True


def test_agent_token_in_url_is_refused():
    _, token = _connect("grok", "look")
    resp = _app().test_client().post(
        f"/mcp?access_key={token}", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    )
    assert resp.status_code == 401


def test_gateway_requires_restricted_mode():
    with pytest.raises(ValueError, match="restricted"):
        gw.validate_gateway_config("open")
    gw.validate_gateway_config("restricted")


def test_gateway_off_changes_nothing(monkeypatch):
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "off")
    gw.validate_gateway_config("open")
    resp = _rpc(_app().test_client(), OWNER_KEY, "tools/list")
    names = {t["name"] for t in resp.get_json()["result"]["tools"]}
    assert names == set(TOOLS)


def test_get_agent_mutation_does_not_poison_the_cache():
    gw.connect_agent("grok", "look", projects={"BIG": "look"})
    first = gw.get_agent("grok")
    first["services"]["board_tickets"] = "off"
    first["projects"]["BIG"] = "off"
    again = gw.get_agent("grok")
    assert again["services"]["board_tickets"] != "off"
    assert again["projects"]["BIG"] == "look"


def test_save_agent_forgets_id_and_token_cache():
    _, token = gw.connect_agent("grok", "look")
    assert gw.resolve_agent(token)["level"] == "look"
    assert any(key.startswith("tok:") for key in gw._cache)
    assert any(key.startswith("agent:") for key in gw._cache)
    gw.update_agent("grok", level="propose")
    assert not any(key.startswith("tok:") for key in gw._cache)
    assert not any(key.startswith("agent:") for key in gw._cache)
    assert gw.resolve_agent(token)["level"] == "propose"


def test_connect_names_are_unique_and_levels_checked():
    gw.connect_agent("grok", "look")
    with pytest.raises(gw.GatewayError, match="already exists"):
        gw.connect_agent("Grok", "look")
    with pytest.raises(gw.GatewayError, match="Level"):
        gw.connect_agent("x", "admin")


def test_connect_instructions_cover_common_clients():
    import json

    items = gw.connect_instructions("bga_t", "https://bigas.example.test")
    ids = {i["id"] for i in items}
    assert {"grok-api", "grok-build", "claude-code", "cursor", "curl"} <= ids
    assert all("https://bigas.example.test/mcp" in i["code"] for i in items)
    cursor = next(item for item in items if item["id"] == "cursor")
    assert not cursor["code"].lstrip().startswith("//")
    parsed = json.loads(cursor["code"])
    assert parsed["mcpServers"]["bigas"]["url"] == "https://bigas.example.test/mcp"
    assert parsed["mcpServers"]["bigas"]["headers"]["Authorization"] == "Bearer bga_t"
    note = cursor.get("note") or ""
    assert "owner Desktop Cursor" in note
    assert "access key" in note


# ------------------------------------------------------------------ cockpit API and bypasses


@pytest.fixture
def full_app(monkeypatch):
    monkeypatch.setenv("GA4_PROPERTY_ID", "123")
    monkeypatch.setenv("BIGAS_ACCESS_MODE", "restricted")
    monkeypatch.setenv("BIGAS_ACCESS_KEYS", OWNER_KEY)
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "on")
    monkeypatch.setenv("CHAT_AUTH_MODE", "dev")
    monkeypatch.setenv("CHAT_DEV_TOKEN", "dev-token")
    # Empty admin list = any signed-in cockpit user may manage agents.
    monkeypatch.setenv("CHAT_ADMIN_EMAILS", "")
    from app import create_app

    return create_app()


def test_agent_token_cannot_use_direct_tool_endpoints(full_app):
    _, token = _connect("grok", "operate")
    resp = full_app.test_client().post(
        "/mcp/tools/get_latest_report", json={}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_cockpit_api_connect_approve_flow(full_app):
    client = full_app.test_client()
    auth = {"Authorization": "Bearer dev-token"}
    resp = client.post("/api/gateway/agents", json={"name": "grok-growth", "level": "operate"}, headers=auth)
    assert resp.status_code == 201, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["token"].startswith("bga_")
    assert any(i["id"] == "grok-api" for i in body["instructions"])

    overview = client.get("/api/gateway", headers=auth).get_json()
    assert overview["enabled"] is True
    assert [a["id"] for a in overview["agents"]] == ["grok-growth"]
    assert [lvl["id"] for lvl in overview["levels"]] == ["look", "propose", "operate"]

    resp = client.patch(
        "/api/gateway/agents/grok-growth",
        json={"level": "propose", "limits": {"proposals_per_day": 40}},
        headers=auth,
    )
    body = resp.get_json()["agent"]
    assert body["level"] == "propose"
    proposals = next(l for l in body["limits"] if l["key"] == "proposals_per_day")
    assert proposals["max"] == 40 and proposals["default"] == 20 and proposals["overridden"] is True

    resp = client.patch("/api/gateway/agents/grok-growth", json={"limits": {}}, headers=auth)
    proposals = next(l for l in resp.get_json()["agent"]["limits"] if l["key"] == "proposals_per_day")
    assert proposals["max"] == 20 and proposals["overridden"] is False

    resp = client.patch(
        "/api/gateway/agents/grok-growth",
        json={"limits": {"proposals_per_day": 40}},
        headers=auth,
    )
    assert resp.status_code == 200
    resp = client.patch("/api/gateway/agents/grok-growth", json={"limits": None}, headers=auth)
    assert resp.status_code == 200
    proposals = next(l for l in resp.get_json()["agent"]["limits"] if l["key"] == "proposals_per_day")
    assert proposals["max"] == 20 and proposals["overridden"] is False

    resp = client.patch(
        "/api/gateway/agents/grok-growth",
        json={"limits": {"proposals_per_day": True}},
        headers=auth,
    )
    assert resp.status_code == 400
    assert "whole number" in resp.get_json()["error"]

    client.patch(
        "/api/gateway/agents/grok-growth",
        json={"limits": {"proposals_per_day": 40}},
        headers=auth,
    )
    resp = client.patch(
        "/api/gateway/agents/grok-growth",
        json={"limit_boosts": {"proposals_per_day": 200}},
        headers=auth,
    )
    assert resp.status_code == 200
    proposals = next(l for l in resp.get_json()["agent"]["limits"] if l["key"] == "proposals_per_day")
    assert proposals["max"] == 200 and proposals["permanent_max"] == 40 and proposals["boosted"] is True

    resp = client.post("/api/gateway/pause", json={"paused": True}, headers=auth)
    assert resp.get_json() == {"paused": True}

    detail = client.get("/api/gateway/agents/grok-growth", headers=auth).get_json()
    assert "tools" in detail["agent"] and "activity" in detail


def test_mcp_denies_wrong_project():
    agent, token = gw.connect_agent("scoped", "propose")
    gw.update_agent(agent["id"], projects={"GPWW": "operate", "VFA": "off"})
    result = _call(
        _app().test_client(),
        token,
        "create_ticket",
        {"project_key": "VFA", "summary": "nope", "description": "nope"},
    )
    assert result["isError"] is True
    assert "VFA" in result["content"][0]["text"]


def test_cockpit_api_needs_login(full_app):
    assert full_app.test_client().get("/api/gateway").status_code == 401
