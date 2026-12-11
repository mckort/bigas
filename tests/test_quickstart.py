"""Regression: MVP quickstart boots with only an LLM key (GA4 optional)."""
from __future__ import annotations

import pytest

# Mirror scripts/setup.py MVP_DEFAULTS + noninteractive Gemini path.
_MVP_ENV = {
    "SECRET_MANAGER": "false",
    "FLASK_ENV": "development",
    "FLASK_DEBUG": "false",
    "PORT": "8080",
    "SERVER_URL": "http://localhost:8080",
    "CHAT_ENABLED": "true",
    "CHAT_STORAGE_MODE": "memory",
    "CHAT_AUTH_MODE": "dev",
    "CHAT_DEV_TOKEN": "bigas-dev-token",
    "LLM_MODEL": "gemini-3.1-pro-preview",
    "GEMINI_API_KEY": "mock-gemini-key-for-quickstart-test",
    "DEPLOYMENT_MODE": "standalone",
}


@pytest.fixture
def quickstart_env(monkeypatch):
    """Isolate env to MVP quickstart (no GA4, no other LLM keys)."""
    for key in (
        "GA4_PROPERTY_ID",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GOOGLE_PROJECT_ID",
        "JIRA_BASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in _MVP_ENV.items():
        monkeypatch.setenv(key, value)


def test_create_app_quickstart_health_and_home(quickstart_env):
    from app import create_app

    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as client:
        assert client.get("/health").status_code == 200
        assert client.get("/").status_code == 200


def test_fetch_analytics_report_without_ga4(quickstart_env):
    from app import create_app

    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as client:
        resp = client.post(
            "/mcp/tools/fetch_analytics_report",
            json={"start_date": "2025-01-01", "end_date": "2025-01-31"},
        )
        assert resp.status_code == 400
        body = resp.get_json()
        assert body.get("status") == "unconfigured"
        assert body.get("error") == "GA4 not configured"


def test_ga4_provider_raises_clear_error_when_unconfigured(monkeypatch):
    monkeypatch.delenv("GA4_PROPERTY_ID", raising=False)
    from bigas.providers.analytics.ga4 import GA4AnalyticsProvider, GA4NotConfiguredError

    with pytest.raises(GA4NotConfiguredError, match="GA4 not configured"):
        GA4AnalyticsProvider().get_overview("2025-01-01", "2025-01-31")
