"""BIG-143: marketing model resolution for ad portfolio summaries."""

from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

pytestmark = pytest.mark.skipif(sys.version_info < (3, 10), reason="marketing endpoints need Python 3.10+")

from bigas.llm.factory import DEFAULT_LLM_MODEL, resolve_marketing_model
from bigas.resources.marketing.endpoints import marketing_bp


def _marketing_client():
    app = Flask(__name__)
    app.register_blueprint(marketing_bp)
    return app.test_client()


class TestResolveMarketingModel:
    def test_explicit_overrides_env(self, monkeypatch):
        monkeypatch.setenv("BIGAS_MARKETING_LLM_MODEL", "marketing-env")
        monkeypatch.setenv("LLM_MODEL", "global-env")
        assert resolve_marketing_model("caller-model") == "caller-model"

    def test_marketing_env_overrides_llm_model(self, monkeypatch):
        monkeypatch.setenv("BIGAS_MARKETING_LLM_MODEL", "marketing-env")
        monkeypatch.setenv("LLM_MODEL", "global-env")
        assert resolve_marketing_model(None) == "marketing-env"
        assert resolve_marketing_model("") == "marketing-env"

    def test_llm_model_when_marketing_unset(self, monkeypatch):
        monkeypatch.delenv("BIGAS_MARKETING_LLM_MODEL", raising=False)
        monkeypatch.setenv("LLM_MODEL", "global-env")
        assert resolve_marketing_model(None) == "global-env"

    def test_gemini_default_when_env_unset(self, monkeypatch):
        monkeypatch.delenv("BIGAS_MARKETING_LLM_MODEL", raising=False)
        monkeypatch.delenv("LLM_MODEL", raising=False)
        assert resolve_marketing_model(None) == DEFAULT_LLM_MODEL


def test_summarize_linkedin_does_not_require_openai_key(monkeypatch):
    """Summaries use provider routing; missing OPENAI_API_KEY must not block Gemini."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("BIGAS_MARKETING_LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    sample_enriched = {
        "payload": {
            "enriched_response": {
                "elements": [
                    {
                        "pivotValuesResolved": [{"name": "Engineer"}],
                        "metrics": {"impressions": 100, "clicks": 5, "costInLocalCurrency": "10"},
                        "derived": {"ctr": 0.05, "avg_cpc_local": 2.0},
                    }
                ],
                "summary": {"impressions": 100, "clicks": 5},
                "context": {},
            }
        }
    }

    mock_llm = MagicMock()
    mock_llm.complete.return_value = "Performance looks steady."

    client = _marketing_client()
    with patch("bigas.resources.marketing.storage_service.StorageService") as storage_cls:
        storage_cls.return_value.get_json.return_value = sample_enriched
        with patch(
            "bigas.resources.marketing.endpoints.linkedin.get_llm_client",
            return_value=(mock_llm, "gemini-3.1-pro-preview"),
        ):
            with patch("bigas.resources.marketing.endpoints.linkedin.post_long_to_discord"):
                resp = client.post(
                    "/mcp/tools/summarize_linkedin_ad_analytics",
                    json={"enriched_storage_path": "raw_ads/linkedin/test.json"},
                )

    assert resp.status_code == 200
    body = resp.get_json()
    assert body["status"] == "success"
    assert body["used_model"] == "gemini-3.1-pro-preview"
    mock_llm.complete.assert_called_once()


def test_summarize_linkedin_missing_gemini_key_raises(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("BIGAS_MARKETING_LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)

    sample_enriched = {
        "payload": {
            "enriched_response": {
                "elements": [
                    {
                        "pivotValuesResolved": [{"name": "Engineer"}],
                        "metrics": {"impressions": 100, "clicks": 5, "costInLocalCurrency": "10"},
                        "derived": {"ctr": 0.05, "avg_cpc_local": 2.0},
                    }
                ],
                "summary": {},
                "context": {},
            }
        }
    }

    client = _marketing_client()
    with patch("bigas.resources.marketing.storage_service.StorageService") as storage_cls:
        storage_cls.return_value.get_json.return_value = sample_enriched
        resp = client.post(
            "/mcp/tools/summarize_linkedin_ad_analytics",
            json={"enriched_storage_path": "raw_ads/linkedin/test.json"},
        )

    assert resp.status_code == 500
    assert "GEMINI_API_KEY" in (resp.get_json() or {}).get("error", "")