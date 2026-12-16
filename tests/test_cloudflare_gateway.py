"""Cloudflare crawler gateway tools and portfolio scoping."""
from __future__ import annotations

import pytest

from bigas.gateway import policy
from bigas.gateway import services as gw_services
from bigas.portfolio import cloudflare_config_for_project, reload_portfolio_config
from bigas.resources.cloudflare import service as cf


@pytest.fixture(autouse=True)
def _portfolio_file(monkeypatch):
    monkeypatch.setenv("BIGAS_PORTFOLIO_FILE", "tests/fixtures/portfolio_test.yaml")
    reload_portfolio_config()
    yield
    reload_portfolio_config()


def test_cloudflare_config_for_myl():
    cfg = cloudflare_config_for_project("MYL")
    assert cfg is not None
    assert cfg["zone_id"] == "test-zone-myl"
    assert cfg["domain"] == "mylifesdeed.com"


def test_cloudflare_config_missing_for_unconfigured_project():
    assert cloudflare_config_for_project("BIG") is None


def test_get_policy_not_configured_without_token(monkeypatch):
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    result = cf.get_cloudflare_crawler_policy("MYL")
    assert result["status"] == "not_configured"
    assert "CLOUDFLARE_API_TOKEN" in result["owner_action"]


def test_get_policy_reads_bot_management(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test-token-secret")

    def fake_request(method, path, *, json_body=None):
        assert method == "GET"
        assert path == "/zones/test-zone-myl/bot_management"
        return {
            "success": True,
            "result": {
                "ai_bots_protection": "block",
                "ai_training": "disallow",
                "ai_search": "disabled",
                "ai_user": "disabled",
            },
        }

    monkeypatch.setattr(cf, "_request", fake_request)
    result = cf.get_cloudflare_crawler_policy("MYL")
    assert result["status"] == "ok"
    assert result["ai_crawlers_allowed"] is False
    assert "test-token" not in str(result)


def test_update_policy_allow(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")

    calls = []

    def fake_request(method, path, *, json_body=None):
        calls.append((method, path, json_body))
        if method == "GET":
            return {
                "success": True,
                "result": {
                    "ai_bots_protection": "block",
                    "ai_training": "disallow",
                    "fight_mode": False,
                },
            }
        return {
            "success": True,
            "result": {
                "ai_bots_protection": "disabled",
                "ai_training": "disabled",
            },
        }

    monkeypatch.setattr(cf, "_request", fake_request)
    result = cf.update_cloudflare_crawler_policy("MYL", allow_ai_crawlers=True, reason="MYL-34")
    assert result["status"] == "executed"
    assert result["ai_crawlers_allowed"] is True
    assert calls[1][0] == "PUT"
    assert calls[1][2]["ai_bots_protection"] == "disabled"


def test_check_crawler_access_parses_robots(monkeypatch):
    robots = (
        "User-agent: ClaudeBot\nDisallow: /\n\n"
        "User-agent: Google-Extended\nDisallow: /\n"
    )

    monkeypatch.setattr(cf, "_check_http_status", lambda url: (200, None, False))

    def multi_get(url, **kwargs):
        if "robots.txt" in url:

            class RobotsResp:
                ok = True
                text = robots

            return RobotsResp()

        class HomeResp:
            status_code = 200

        return HomeResp()

    monkeypatch.setattr("bigas.resources.cloudflare.service.requests.get", multi_get)
    result = cf.check_crawler_access(project_key="MYL")
    assert result["ai_crawlers_likely_blocked"] is True
    assert result["user_agents"]["ClaudeBot"]["robots_txt_disallow_all"] is True


def test_operate_agent_holds_update_cloudflare(monkeypatch):
    from tests.test_gateway import _agent

    agent = _agent("operate")
    d = policy.decide(agent, "update_cloudflare_crawler_policy", arguments={"project_key": "MYL"})
    assert d.outcome == policy.HOLD
    assert d.code == "needs_approval"


def test_look_agent_cannot_update_cloudflare():
    from tests.test_gateway import _agent

    agent = _agent("look")
    assert not policy.tool_visible(agent, "update_cloudflare_crawler_policy")


def test_look_agent_can_read_cloudflare_policy():
    from tests.test_gateway import _agent

    agent = _agent("look")
    assert policy.tool_visible(agent, "get_cloudflare_crawler_policy")
    d = policy.decide(agent, "get_cloudflare_crawler_policy", arguments={"project_key": "MYL"})
    assert d.outcome == policy.ALLOW


def test_service_catalog_lists_cloudflare_tools():
    defn = gw_services.service_for_tool("update_cloudflare_crawler_policy")
    assert defn is not None
    assert defn.id == "cloudflare"
    assert "get_cloudflare_crawler_policy" in defn.read_tools