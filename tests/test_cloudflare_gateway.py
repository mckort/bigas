"""Cloudflare crawler gateway tools and portfolio scoping."""
from __future__ import annotations

import pytest
from flask import Flask

from bigas.gateway import policy
from bigas.gateway import services as gw_services
from bigas.gateway.tiers import is_irreversible
from bigas.portfolio import cloudflare_config_for_project, reload_portfolio_config
from bigas.resources.cloudflare import service as cf
from bigas.resources.cloudflare.endpoints import cloudflare_bp


def _public_dns(host, *args, **kwargs):
    return [(2, 1, 6, "", ("93.184.216.34", 0))]


def _stub_public_dns(monkeypatch):
    monkeypatch.setattr(cf.socket, "getaddrinfo", _public_dns)


def _endpoint_client():
    app = Flask(__name__)
    app.register_blueprint(cloudflare_bp)
    return app.test_client()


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
    assert calls[1][2] == {
        "ai_bots_protection": "disabled",
        "ai_training": "disabled",
        "ai_search": "disabled",
        "ai_user": "disabled",
    }


def test_check_crawler_access_parses_robots(monkeypatch):
    robots = (
        "User-agent: ClaudeBot\nDisallow: /\n\n"
        "User-agent: Google-Extended\nDisallow: /\n"
    )
    _stub_public_dns(monkeypatch)

    def multi_get(url, **kwargs):
        assert kwargs.get("allow_redirects") is False
        if "robots.txt" in url:

            class RobotsResp:
                ok = True
                status_code = 200
                text = robots
                headers = {}

            return RobotsResp()

        class HomeResp:
            status_code = 200
            headers = {}

        return HomeResp()

    monkeypatch.setattr("bigas.resources.cloudflare.service.requests.get", multi_get)
    result = cf.check_crawler_access(project_key="MYL")
    assert result["url"] == "https://mylifesdeed.com"
    assert result["ai_crawlers_likely_blocked"] is True
    assert result["user_agents"]["ClaudeBot"]["robots_txt_disallow_all"] is True


def test_operate_agent_holds_update_cloudflare():
    from tests.test_gateway import _agent

    agent = _agent("operate")
    assert is_irreversible("update_cloudflare_crawler_policy")
    d = policy.decide(agent, "update_cloudflare_crawler_policy", arguments={"project_key": "MYL"})
    assert d.outcome == policy.HOLD
    assert d.code == "approval_required_safety_tier"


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


def test_empty_disallow_means_allow_all():
    text = "User-agent: *\nDisallow:\n"
    assert cf._robots_disallows_user_agent(text, "GPTBot") is False
    assert cf._robots_disallows_user_agent(text, "ClaudeBot") is False


def test_consecutive_user_agents_share_a_group():
    text = "User-agent: GPTBot\nUser-agent: ClaudeBot\nDisallow: /\n"
    assert cf._robots_disallows_user_agent(text, "GPTBot") is True
    assert cf._robots_disallows_user_agent(text, "ClaudeBot") is True
    assert cf._robots_disallows_user_agent(text, "Google-Extended") is False


def test_zone_map_overrides_yaml_and_works_without_cloudflare_block(monkeypatch):
    monkeypatch.setenv("BIGAS_CLOUDFLARE_ZONE_MAP", "myl:from-map,FRI:fri-zone")
    monkeypatch.setenv("CLOUDFLARE_ZONE_ID_MYL", "from-env")
    cfg = cloudflare_config_for_project("MYL")
    assert cfg is not None
    assert cfg["zone_id"] == "from-map"
    fri = cloudflare_config_for_project("FRI")
    assert fri is not None
    assert fri["zone_id"] == "fri-zone"
    assert fri["domain"] == "frimaninvestments.com"


def test_zone_id_env_without_cloudflare_block(monkeypatch):
    monkeypatch.delenv("BIGAS_CLOUDFLARE_ZONE_MAP", raising=False)
    monkeypatch.setenv("CLOUDFLARE_ZONE_ID_FRI", "fri-env-zone")
    cfg = cloudflare_config_for_project("FRI")
    assert cfg is not None
    assert cfg["zone_id"] == "fri-env-zone"


def test_zone_env_does_not_override_yaml_zone_id(monkeypatch):
    monkeypatch.delenv("BIGAS_CLOUDFLARE_ZONE_MAP", raising=False)
    monkeypatch.setenv("CLOUDFLARE_ZONE_ID_MYL", "from-env")
    cfg = cloudflare_config_for_project("MYL")
    assert cfg is not None
    assert cfg["zone_id"] == "test-zone-myl"


def test_explicit_disable_ignores_zone_map(monkeypatch):
    import bigas.portfolio as portfolio

    monkeypatch.setenv("BIGAS_CLOUDFLARE_ZONE_MAP", "MYL:override-zone")
    original = portfolio._projects_by_key

    def wrapped():
        rows = original()
        row = dict(rows["MYL"])
        row["cloudflare"] = {"enabled": False, "zone_id": "yaml-zone"}
        return {**rows, "MYL": row}

    monkeypatch.setattr(portfolio, "_projects_by_key", wrapped)
    assert cloudflare_config_for_project("MYL") is None


def test_get_policy_missing_zone_is_not_configured():
    result = cf.get_cloudflare_crawler_policy("BIG")
    assert result["status"] == "not_configured"
    assert "BIGAS_CLOUDFLARE_ZONE_MAP" in result["owner_action"]
    assert "CLOUDFLARE_ZONE_ID_BIG" in result["owner_action"]
    client = _endpoint_client()
    resp = client.post("/mcp/tools/get_cloudflare_crawler_policy", json={"project_key": "BIG"})
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "not_configured"


def test_update_missing_zone_is_not_configured():
    result = cf.update_cloudflare_crawler_policy("BIG", allow_ai_crawlers=True)
    assert result["status"] == "not_configured"
    client = _endpoint_client()
    resp = client.post(
        "/mcp/tools/update_cloudflare_crawler_policy",
        json={"project_key": "BIG", "allow_ai_crawlers": True},
    )
    assert resp.status_code == 503
    assert resp.get_json()["status"] == "not_configured"


def test_update_allow_flag_rejects_null_and_unknown(monkeypatch):
    seen = {}

    def fake(project_key, *, allow_ai_crawlers=True, reason=""):
        seen["allow"] = allow_ai_crawlers
        return {"status": "executed"}

    monkeypatch.setattr(
        "bigas.resources.cloudflare.endpoints.update_cloudflare_crawler_policy",
        fake,
    )
    client = _endpoint_client()
    missing = client.post(
        "/mcp/tools/update_cloudflare_crawler_policy",
        json={"project_key": "MYL"},
    )
    assert missing.status_code == 200
    assert seen["allow"] is True
    rejected = client.post(
        "/mcp/tools/update_cloudflare_crawler_policy",
        json={"project_key": "MYL", "allow_ai_crawlers": None},
    )
    assert rejected.status_code == 400
    rejected = client.post(
        "/mcp/tools/update_cloudflare_crawler_policy",
        json={"project_key": "MYL", "allow_ai_crawlers": "maybe"},
    )
    assert rejected.status_code == 400
    allowed = client.post(
        "/mcp/tools/update_cloudflare_crawler_policy",
        json={"project_key": "MYL", "allow_ai_crawlers": "off"},
    )
    assert allowed.status_code == 200
    assert seen["allow"] is False


def test_check_rejects_bad_user_agents():
    client = _endpoint_client()
    for agents in ([123], [None], ["Claude\nBot"], [""]):
        resp = client.post(
            "/mcp/tools/check_crawler_access",
            json={"project_key": "MYL", "user_agents": agents},
        )
        assert resp.status_code == 400, agents


def test_check_rejects_non_portfolio_and_private_urls():
    with pytest.raises(cf.CloudflareError):
        cf.check_crawler_access(url="http://169.254.169.254/latest/meta-data")
    with pytest.raises(cf.CloudflareError):
        cf.check_crawler_access(url="http://127.0.0.1/")
    with pytest.raises(cf.CloudflareError):
        cf.check_crawler_access(url="http://10.0.0.5/latest")
    with pytest.raises(cf.CloudflareError):
        cf.check_crawler_access(project_key="MYL", url="https://bigas.me/robots.txt")
    with pytest.raises(cf.CloudflareError):
        cf.check_crawler_access(project_key="MYL", url="https://user:pass@mylifesdeed.com")


def test_check_url_must_match_project_host(monkeypatch):
    _stub_public_dns(monkeypatch)
    calls = []

    def multi_get(url, **kwargs):
        calls.append(url)
        assert kwargs.get("allow_redirects") is False

        class Resp:
            status_code = 200
            ok = True
            text = "User-agent: *\nDisallow:\n"
            headers = {}

        return Resp()

    monkeypatch.setattr(cf.requests, "get", multi_get)
    result = cf.check_crawler_access(
        project_key="MYL",
        url="https://www.mylifesdeed.com/admin",
        user_agents=["ClaudeBot"],
    )
    assert result["url"] == "https://www.mylifesdeed.com"
    assert result["project_key"] == "MYL"
    assert result["robots_url"] == "https://www.mylifesdeed.com/robots.txt"
    assert result["ai_crawlers_likely_blocked"] is False
    assert all(url.startswith("https://www.mylifesdeed.com") for url in calls)


def test_private_dns_is_not_fetched(monkeypatch):
    def private_dns(host, *args, **kwargs):
        return [(2, 1, 6, "", ("169.254.169.254", 0))]

    monkeypatch.setattr(cf.socket, "getaddrinfo", private_dns)

    def boom(*args, **kwargs):
        raise AssertionError("should not fetch a non-public address")

    monkeypatch.setattr(cf.requests, "get", boom)
    with pytest.raises(cf.CloudflareError, match="non-public"):
        cf.check_crawler_access(project_key="MYL", user_agents=["ClaudeBot"])


def test_redirect_to_metadata_is_not_followed(monkeypatch):
    _stub_public_dns(monkeypatch)
    calls = []

    def multi_get(url, **kwargs):
        calls.append(url)
        assert kwargs.get("allow_redirects") is False

        class Resp:
            status_code = 302
            ok = False
            text = "secret-metadata"
            headers = {"Location": "http://169.254.169.254/latest/meta-data"}

        return Resp()

    monkeypatch.setattr(cf.requests, "get", multi_get)
    result = cf.check_crawler_access(project_key="MYL", user_agents=["ClaudeBot"])
    assert all("169.254.169.254" not in url for url in calls)
    assert "secret-metadata" not in result["robots_txt_excerpt"]


def test_homepage_block_codes_mark_crawlers_blocked(monkeypatch):
    _stub_public_dns(monkeypatch)
    home_status = {"code": 403}

    def multi_get(url, **kwargs):
        class Resp:
            headers = {}
            text = "User-agent: *\nDisallow:\n"

            def __init__(self):
                self.status_code = 200 if "robots.txt" in url else home_status["code"]
                self.ok = self.status_code < 400

        return Resp()

    monkeypatch.setattr(cf.requests, "get", multi_get)
    for code in (403, 429, 500, 503):
        home_status["code"] = code
        result = cf.check_crawler_access(project_key="MYL", user_agents=["ClaudeBot"])
        assert result["user_agents"]["ClaudeBot"]["robots_txt_disallow_all"] is False
        assert result["user_agents"]["ClaudeBot"]["homepage_http_status"] == code
        assert result["ai_crawlers_likely_blocked"] is True, code
    home_status["code"] = 404
    open_result = cf.check_crawler_access(project_key="MYL", user_agents=["ClaudeBot"])
    assert open_result["ai_crawlers_likely_blocked"] is False


def test_request_tolerates_non_dict_api_errors(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")

    class Resp:
        def __init__(self, payload, ok=False, status=400):
            self._payload = payload
            self.ok = ok
            self.status_code = status
            self.text = "fallback"

        def json(self):
            return self._payload

    def fake_request(method, url, **kwargs):
        if "string-error" in url:
            return Resp({"errors": ["plain text"]})
        return Resp({"success": False, "errors": ["rejected"]}, ok=True, status=200)

    monkeypatch.setattr(cf.requests, "request", fake_request)
    with pytest.raises(cf.CloudflareError, match="plain text"):
        cf._request("GET", "/zones/string-error")
    with pytest.raises(cf.CloudflareError, match="rejected"):
        cf._request("GET", "/zones/ok-body")


def test_update_policy_block_uses_content_signals(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")
    calls = []

    def fake_request(method, path, *, json_body=None):
        calls.append((method, json_body))
        return {"success": True, "result": dict(json_body or {})}

    monkeypatch.setattr(cf, "_request", fake_request)
    result = cf.update_cloudflare_crawler_policy("MYL", allow_ai_crawlers=False)
    assert result["status"] == "executed"
    assert result["ai_crawlers_allowed"] is False
    assert calls[1][1] == {
        "ai_bots_protection": "block",
        "ai_training": "disallow",
        "ai_search": "disallow",
        "ai_user": "disallow",
        "bot_preference_sync_enabled": True,
    }


def test_specific_agent_overrides_wildcard_group():
    text = "User-agent: *\nDisallow: /\n\nUser-agent: GPTBot\nDisallow:\n"
    assert cf._robots_disallows_user_agent(text, "GPTBot") is False
    assert cf._robots_disallows_user_agent(text, "ClaudeBot") is True


def test_allow_directive_is_not_a_full_block():
    text = "User-agent: *\nDisallow: /\nAllow: /public\n"
    assert cf._robots_disallows_user_agent(text, "GPTBot") is False
    text = "User-agent: *\nDisallow: /\nAllow: /\n"
    assert cf._robots_disallows_user_agent(text, "GPTBot") is False


def test_hyphenated_project_zone_env_uses_underscore(monkeypatch):
    monkeypatch.delenv("BIGAS_CLOUDFLARE_ZONE_MAP", raising=False)
    monkeypatch.setenv("CLOUDFLARE_ZONE_ID_GPW-PROD", "hyphen-name")
    monkeypatch.setenv("CLOUDFLARE_ZONE_ID_GPW_PROD", "underscore-name")
    cfg = cloudflare_config_for_project("GPW-PROD")
    assert cfg is not None
    assert cfg["zone_id"] == "underscore-name"


def test_check_rejects_json_array_and_too_many_user_agents():
    client = _endpoint_client()
    array_body = client.post("/mcp/tools/check_crawler_access", json=[])
    assert array_body.status_code == 400
    assert "JSON object" in array_body.get_json()["error"]
    too_many = client.post(
        "/mcp/tools/check_crawler_access",
        json={"project_key": "MYL", "user_agents": [f"Bot{i}" for i in range(9)]},
    )
    assert too_many.status_code == 400
    not_a_list = client.post(
        "/mcp/tools/check_crawler_access",
        json={"project_key": "MYL", "user_agents": "ClaudeBot"},
    )
    assert not_a_list.status_code == 400
