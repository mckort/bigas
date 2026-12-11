"""Regression tests for BIG-303 Firebase vs dev auth isolation."""
from __future__ import annotations

import pytest

from bigas.chat.auth import (
    chat_auth_mode,
    reset_chat_auth_state_for_tests,
    verify_dev_token,
)
from bigas.setup_check import instance_checks


@pytest.fixture(autouse=True)
def _reset_firebase(monkeypatch):
    reset_chat_auth_state_for_tests()
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)
    yield
    reset_chat_auth_state_for_tests()


def test_dev_token_rejected_in_firebase_mode_on_protected_apis(monkeypatch):
    monkeypatch.setenv("GA4_PROPERTY_ID", "123")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("CHAT_AUTH_MODE", "firebase")
    monkeypatch.setenv("CHAT_ADMIN_EMAILS", "admin@example.com")
    monkeypatch.setenv("CHAT_DEV_TOKEN", "bigas-dev-token")
    monkeypatch.setenv("BIGAS_ACCESS_MODE", "restricted")
    monkeypatch.setenv("BIGAS_ACCESS_KEYS", "owner-key")
    monkeypatch.setattr("bigas.chat.auth._init_firebase", lambda: False)

    from app import create_app

    app = create_app()
    client = app.test_client()
    auth = {"Authorization": "Bearer bigas-dev-token"}
    for path in ("/api/gateway", "/api/cockpit", "/api/boards"):
        resp = client.get(path, headers=auth)
        assert resp.status_code == 401, f"{path}: {resp.get_data(as_text=True)}"


def test_create_app_raises_without_admin_emails_in_firebase_mode(monkeypatch):
    monkeypatch.setenv("GA4_PROPERTY_ID", "123")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("CHAT_AUTH_MODE", "firebase")
    monkeypatch.delenv("CHAT_ADMIN_EMAILS", raising=False)
    monkeypatch.setattr("bigas.chat.auth._init_firebase", lambda: False)

    from app import create_app

    with pytest.raises(RuntimeError, match="CHAT_ADMIN_EMAILS"):
        create_app()


def test_create_app_raises_without_admin_emails_when_chat_disabled(monkeypatch):
    monkeypatch.setenv("GA4_PROPERTY_ID", "123")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("CHAT_AUTH_MODE", "firebase")
    monkeypatch.setenv("CHAT_ENABLED", "false")
    monkeypatch.delenv("CHAT_ADMIN_EMAILS", raising=False)
    monkeypatch.setattr("bigas.chat.auth._init_firebase", lambda: False)

    from app import create_app

    with pytest.raises(RuntimeError, match="CHAT_ADMIN_EMAILS"):
        create_app()


def test_dev_mode_requires_explicit_ch_dev_token(monkeypatch):
    monkeypatch.setenv("CHAT_AUTH_MODE", "dev")
    monkeypatch.delenv("CHAT_DEV_TOKEN", raising=False)
    assert verify_dev_token("bigas-dev-token") is None
    assert verify_dev_token("custom-secret") is None

    monkeypatch.setenv("CHAT_DEV_TOKEN", "custom-secret")
    assert verify_dev_token("custom-secret") is not None
    assert verify_dev_token("wrong") is None


def test_dev_mode_auth_works_with_explicit_token(monkeypatch):
    monkeypatch.setenv("GA4_PROPERTY_ID", "123")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("CHAT_AUTH_MODE", "dev")
    monkeypatch.setenv("CHAT_DEV_TOKEN", "custom-secret-token")
    monkeypatch.setenv("BIGAS_ACCESS_MODE", "open")

    from app import create_app

    app = create_app()
    resp = app.test_client().get(
        "/api/cockpit",
        headers={"Authorization": "Bearer custom-secret-token"},
    )
    assert resp.status_code == 200


def test_chat_auth_mode_no_dev_fallback_on_cloud(monkeypatch):
    monkeypatch.delenv("CHAT_AUTH_MODE", raising=False)
    monkeypatch.setenv("K_SERVICE", "bigas-service")
    monkeypatch.setattr("bigas.chat.auth._init_firebase", lambda: False)
    assert chat_auth_mode() == "firebase"


def test_chat_auth_mode_dev_fallback_local(monkeypatch):
    monkeypatch.delenv("CHAT_AUTH_MODE", raising=False)
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("BIGAS_ENV", raising=False)
    monkeypatch.setattr("bigas.chat.auth._init_firebase", lambda: False)
    assert chat_auth_mode() == "dev"


def test_doctor_fails_firebase_without_admin_emails(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("CHAT_AUTH_MODE", "firebase")
    monkeypatch.delenv("CHAT_ADMIN_EMAILS", raising=False)
    monkeypatch.setattr("bigas.chat.auth._init_firebase", lambda: False)

    by_id = {c.id: c for c in instance_checks()}
    assert by_id["chat_admin_emails"].status == "fail"