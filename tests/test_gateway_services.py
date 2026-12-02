"""Gateway service catalog and project extraction."""
from __future__ import annotations

from bigas.gateway import policy, services
from bigas.gateway.tiers import tool_tier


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


def test_discord_off_denies_side_effect():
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
    assert d.code == "discord_off"