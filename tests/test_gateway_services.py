"""Gateway service catalog and project extraction."""
from __future__ import annotations

from bigas.gateway import policy, services


def test_every_classified_tier_tool_maps_to_a_service():
    for name, tier in __import__("bigas.gateway.tiers", fromlist=["TOOL_TIERS"]).TOOL_TIERS.items():
        if tier == "never":
            continue
        assert services.service_for_tool(name) is not None, name


def test_project_denied_message():
    agent = {
        "id": "g",
        "name": "grok",
        "kind": "agent",
        "level": "operate",
        "projects": {"GPWW": "operate", "VFA": "off"},
        "services": services.preset_services_for_level("operate"),
    }
    d = policy.decide(
        agent,
        "create_ticket",
        arguments={"project_key": "VFA", "summary": "x", "description": "y"},
    )
    assert d.outcome == policy.DENY
    assert "VFA" in d.reason
    assert d.code == "project_denied"


def test_extract_project_keys_hyphenated_issue_range():
    keys, _ = services.extract_project_keys(
        "lookup_ticket",
        {"issue_key": "GPW-PROD-134 to GPW-PROD-136"},
    )
    assert keys == ["GPW-PROD"]
    keys, _ = services.extract_project_keys(
        "lookup_ticket",
        {"issue_key": "GPW-PROD-134, GPW-PROD-135"},
    )
    assert keys == ["GPW-PROD"]
    keys, _ = services.extract_project_keys(
        "lookup_ticket",
        {"issue_key": "BIG-15 to BIG-18"},
    )
    assert keys == ["BIG"]
    keys, _ = services.extract_project_keys(
        "lookup_ticket",
        {"issue_keys": ["GPW-PROD-134 to GPW-PROD-136", "BIG-1"]},
    )
    assert keys == ["BIG", "GPW-PROD"]
    keys, _ = services.extract_project_keys(
        "lookup_ticket",
        {"issue_keys": ("GPW-PROD-134 to GPW-PROD-136", "BIG-1")},
    )
    assert keys == ["BIG", "GPW-PROD"]


def test_lookup_ticket_range_allows_hyphenated_project():
    agent = {
        "id": "g",
        "name": "grok",
        "kind": "agent",
        "level": "propose",
        "projects": {"GPW-PROD": "propose", "GPWW": "propose"},
        "services": services.preset_services_for_level("propose"),
    }
    allowed = policy.decide(
        agent,
        "lookup_ticket",
        arguments={"issue_key": "GPW-PROD-134 to GPW-PROD-136"},
    )
    assert allowed.outcome == policy.ALLOW
    # Without GPW-PROD access, deny for GPW-PROD — never invent project "GPW".
    agent_no_gpw = {
        **agent,
        "projects": {"GPWW": "propose"},
    }
    denied = policy.decide(
        agent_no_gpw,
        "lookup_ticket",
        arguments={"issue_key": "GPW-PROD-134 to GPW-PROD-136"},
    )
    assert denied.outcome == policy.DENY
    assert denied.code == "project_denied"
    assert "GPW-PROD" in denied.reason
    assert "project 'GPW'" not in denied.reason.lower()


def test_comment_ticket_visible_only_when_board_tickets_is_write():
    base = {
        "id": "g",
        "name": "grok",
        "kind": "agent",
        "level": "propose",
        "projects": {"GPWW": "propose"},
        "services": services.preset_services_for_level("propose"),
    }
    write_agent = base
    read_agent = {
        **base,
        "services": {**base["services"], "board_tickets": services.SERVICE_READ},
    }
    args = {"issue_key": "GPWW-1", "comment": "Answer from outside agent."}
    assert policy.tool_visible(write_agent, "comment_ticket")
    assert not policy.tool_visible(read_agent, "comment_ticket")
    allowed = policy.decide(write_agent, "comment_ticket", arguments=args)
    assert allowed.outcome == policy.ALLOW
    denied = policy.decide(read_agent, "comment_ticket", arguments=args)
    assert denied.outcome == policy.DENY
    assert denied.code == "service_read_only"


def test_service_off_hides_google_ads():
    agent = {
        "id": "g",
        "name": "grok",
        "kind": "agent",
        "level": "look",
        "projects": {"GPWW": "look"},
        "services": {
            **services.preset_services_for_level("look"),
            "google_analytics": services.SERVICE_READ,
            "google_ads": services.SERVICE_OFF,
        },
    }
    assert policy.tool_visible(agent, "ask_analytics_question")
    assert not policy.tool_visible(agent, "fetch_google_ads_recommendations")


def test_strictest_project_level_picks_least_permissive():
    assert services.strictest_project_level(["operate", "propose", "look"]) == "look"
    assert services.strictest_project_level(["operate", "off", ""]) == "operate"
    assert services.strictest_project_level([]) == ""


def test_mixed_projects_deny_when_any_project_is_too_low():
    agent = {
        "id": "g",
        "name": "grok",
        "kind": "agent",
        "level": "operate",
        "projects": {"GPWW": "look", "VFA": "operate"},
        "services": services.preset_services_for_level("operate"),
    }
    denied = policy.decide(
        agent,
        "create_ticket",
        arguments={"project_keys": ["GPWW", "VFA"], "summary": "x", "description": "y"},
    )
    assert denied.outcome == policy.DENY
    assert denied.code == "level_too_low"
    assert "GPWW" in denied.reason
    allowed = policy.decide(
        agent,
        "create_ticket",
        arguments={"project_key": "VFA", "summary": "x", "description": "y"},
    )
    assert allowed.outcome == policy.ALLOW


def test_empty_arguments_do_not_skip_project_scope():
    agent = {
        "id": "g",
        "name": "grok",
        "kind": "agent",
        "level": "operate",
        "projects": {"GPWW": "operate"},
        "services": services.preset_services_for_level("operate"),
    }
    denied = policy.decide(agent, "create_ticket", arguments={})
    assert denied.outcome == policy.DENY
    assert denied.code == "project_unknown"


def test_read_only_service_blocks_safety_hold():
    services_map = services.preset_services_for_level("operate")
    services_map["deploy_sites"] = services.SERVICE_READ
    services_map["releases_hotfixes"] = services.SERVICE_READ
    agent = {
        "id": "g",
        "name": "grok",
        "kind": "agent",
        "level": "operate",
        "projects": {"GPWW": "operate"},
        "services": services_map,
    }
    deploy = policy.decide(agent, "trigger_deployment", arguments={"project_key": "GPWW"})
    assert deploy.outcome == policy.DENY
    assert deploy.code == "service_read_only"
    hotfix = policy.decide(agent, "cherry_pick_hotfix", arguments={"project_key": "GPWW"})
    assert hotfix.outcome == policy.DENY
    assert hotfix.code == "service_read_only"
    fix = policy.decide(agent, "fix_failed_deployment", arguments={"project_key": "GPWW"})
    assert fix.code == "service_read_only"


def test_job_status_is_global_even_when_analytics_is_off():
    assert services.service_for_tool("get_job_status").id == "gateway_meta"
    assert services.service_for_tool("get_job_status").scope == "global"
    assert services.service_for_tool("get_job_result").scope == "global"
    agent = {
        "id": "g",
        "name": "grok",
        "kind": "agent",
        "level": "look",
        "projects": {"GPWW": "look"},
        "services": {
            **services.preset_services_for_level("look"),
            "google_analytics": services.SERVICE_OFF,
            "google_ads": services.SERVICE_OFF,
        },
    }
    for tool in ("get_job_status", "get_job_result"):
        decision = policy.decide(agent, tool, arguments={"job_id": "job-1"})
        assert decision.outcome == policy.ALLOW, tool
        assert decision.code == ""


def test_look_project_denies_discord_side_effect():
    agent = {
        "id": "g",
        "name": "grok",
        "kind": "agent",
        "level": "look",
        "projects": {"GPWW": "look"},
        "services": {
            **services.preset_services_for_level("look"),
            "google_analytics": services.SERVICE_READ,
            "discord": services.SERVICE_OFF,
        },
    }
    d = policy.decide(
        agent,
        "analyze_trends",
        arguments={"project_key": "GPWW", "post_to_discord": True},
    )
    assert d.outcome == policy.DENY
    assert d.code == "outbound_level_too_low"
