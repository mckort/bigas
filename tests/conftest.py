"""Shared pytest defaults for the Bigas test suite."""
from __future__ import annotations

from pathlib import Path

import pytest

_PORTFOLIO_FIXTURE = (
    Path(__file__).resolve().parent / "fixtures" / "portfolio_test.yaml"
)


@pytest.fixture(autouse=True)
def _portfolio_config_for_tests(monkeypatch):
    monkeypatch.delenv("BIGAS_PORTFOLIO_CONFIG", raising=False)
    monkeypatch.setenv("BIGAS_PORTFOLIO_FILE", str(_PORTFOLIO_FIXTURE))
    monkeypatch.setenv(
        "JIRA_PROJECT_KEY",
        "VFA,WAYW,BIG,REM,GPWW,GPW-PROD,FYDA,MYL,FRI,AURA,POF",
    )
    from bigas.portfolio import reload_portfolio_config

    reload_portfolio_config()
    yield
    reload_portfolio_config()


@pytest.fixture(autouse=True)
def _local_dev_access_env(monkeypatch):
    """Keep create_app() on open mode unless a test overrides access settings.

    BIGAS_ENV=local is not enough on its own: resolve_access_mode() still
    returns restricted when K_SERVICE or BIGAS_ACCESS_MODE is set in the
    environment that launched pytest.
    """
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("BIGAS_ACCESS_MODE", raising=False)
    monkeypatch.setenv("BIGAS_ENV", "local")


@pytest.fixture(autouse=True)
def _ephemeral_storage_for_tests(monkeypatch):
    """Default tests to ephemeral memory storage unless they opt into sqlite."""
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("BIGAS_STORAGE", raising=False)
    monkeypatch.delenv("BIGAS_STORAGE_MODE", raising=False)
    from bigas.chat.db import reset_chat_store_for_tests
    from bigas.gateway.store import reset_gateway_store_for_tests
    from bigas.storage import reset_storage_for_tests
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.attachments import reset_attachment_blob_store_for_tests

    reset_storage_for_tests()
    ticket_store_module._store = None
    reset_chat_store_for_tests()
    reset_gateway_store_for_tests()
    reset_attachment_blob_store_for_tests()
    yield
    reset_storage_for_tests()
    ticket_store_module._store = None
    reset_chat_store_for_tests()
    reset_gateway_store_for_tests()
    reset_attachment_blob_store_for_tests()


@pytest.fixture(autouse=True)
def _reset_typed_module_config_caches():
    from bigas.core.settings import reset_core_config_for_tests
    from bigas.modules.finance.settings import reset_finance_config_for_tests

    reset_core_config_for_tests()
    reset_finance_config_for_tests()
    yield
    reset_core_config_for_tests()
    reset_finance_config_for_tests()