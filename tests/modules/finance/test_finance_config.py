from __future__ import annotations

from bigas.modules.finance.settings import FinanceConfig, reset_finance_config_for_tests


def test_finance_config_defaults(monkeypatch):
    monkeypatch.delenv("BIGAS_BILLING_ACCOUNT", raising=False)
    monkeypatch.delenv("ACCOUNTED_API_BASE", raising=False)
    reset_finance_config_for_tests()
    cfg = FinanceConfig.from_environ()
    assert cfg.billing_account_with_default() == "011097-9C6611-22F8ED"
    assert cfg.accounted_api_base.startswith("https://")
    assert cfg.usage_providers_enabled() is False


def test_finance_config_usage_providers(monkeypatch):
    monkeypatch.setenv("BIGAS_USAGE_PROVIDERS", "cursor, llm_logs")
    cfg = FinanceConfig.from_environ()
    assert cfg.usage_providers_enabled() is True