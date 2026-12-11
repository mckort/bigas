"""Integration tests for selective module registration."""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")

from bigas.modules import active
from bigas.modules.registry import reset_registry_cache_for_tests


@pytest.fixture(autouse=True)
def _reset_caches():
    reset_registry_cache_for_tests()
    active.reset_active_modules_for_tests()
    yield
    reset_registry_cache_for_tests()
    active.reset_active_modules_for_tests()


def _make_app(monkeypatch, modules_raw: str | None):
    if modules_raw is None:
        monkeypatch.delenv("BIGAS_MODULES", raising=False)
    else:
        monkeypatch.setenv("BIGAS_MODULES", modules_raw)
    monkeypatch.delenv("BIGAS_FEATURES", raising=False)
    from app import create_app

    return create_app()


def test_core_finance_hides_marketing_and_lists_finance_tools(monkeypatch):
    app = _make_app(monkeypatch, "core,finance")
    app.config["TESTING"] = True
    with app.test_client() as client:
        marketing = client.get("/mcp/tools/google_ads_health_check")
        assert marketing.status_code == 404

        manifest = client.get("/mcp/manifest").get_json()
        tool_names = {t["name"] for t in manifest.get("tools", [])}
        assert "fetch_ai_usage" in tool_names
        assert "weekly_cto_ai_report" in tool_names
        assert "weekly_analytics_report" not in tool_names
        assert "trigger_deployment" not in tool_names

        config = client.get("/api/auth/config").get_json()
        assert set(config["modules"]) == {"core", "finance"}
        assert config["features"]["marketing"] is False

        agents = client.get(
            "/api/agents", headers={"Authorization": "Bearer test-dev-token"}
        ).get_json()["agents"]
        ids = {a["agent_id"] for a in agents}
        assert "cfo" in ids
        assert "devops" not in ids
        assert "marketing" not in ids


def test_unset_modules_registers_marketing_route(monkeypatch):
    app = _make_app(monkeypatch, None)
    app.config["TESTING"] = True
    with app.test_client() as client:
        # Route exists (may fail auth/body, but not 404 from missing blueprint).
        resp = client.post("/mcp/tools/weekly_analytics_report", json={})
        assert resp.status_code != 404


def test_unset_modules_manifest_ignores_bigas_features(monkeypatch):
    monkeypatch.delenv("BIGAS_MODULES", raising=False)
    monkeypatch.setenv("BIGAS_FEATURES", "none")
    from app import create_app

    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as client:
        manifest = client.get("/mcp/manifest").get_json()
        tool_names = {t["name"] for t in manifest.get("tools", [])}
        assert "weekly_analytics_report" in tool_names
        assert "weekly_okr_pulse" in tool_names
        config = client.get("/api/auth/config").get_json()
        assert config["features"]["marketing"] is False
        assert config["features"]["objectives"] is False


def test_filter_tools_for_modules_matches_names_case_insensitively(monkeypatch):
    from bigas.modules.bootstrap import filter_tools_for_modules

    monkeypatch.setattr(
        "bigas.modules.bootstrap.get_tool_module_map",
        lambda: {" FakeTool ": "marketing"},
    )
    kept = filter_tools_for_modules(
        [{"name": "faketool"}, {"name": "Trigger_Deployment"}],
        {"core"},
    )
    assert [tool["name"] for tool in kept] == ["Trigger_Deployment"]


def test_chief_specialists_respect_modules(monkeypatch):
    monkeypatch.setenv("BIGAS_MODULES", "core,finance")
    active.get_active_modules(force_refresh=True)
    from bigas.agents import chief_of_staff as chief

    tool = chief._consult_specialist_tool()
    enum = tool["function"]["parameters"]["properties"]["specialist"]["enum"]
    assert "cfo" in enum
    assert "devops" not in enum
    assert "marketing" not in enum