"""Local owner password auth (CHAT_AUTH_MODE=local)."""
from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("BIGAS_STORAGE", "memory")

from bigas.auth import credentials
from bigas.auth.crypto import hash_password
from bigas.storage import reset_storage_for_tests


@pytest.fixture
def local_env(monkeypatch):
    monkeypatch.setenv("CHAT_AUTH_MODE", "local")
    monkeypatch.setenv("BIGAS_SESSION_SECRET", "test-session-secret-for-local-auth")
    monkeypatch.setenv("CHAT_ADMIN_EMAILS", "owner@example.com")
    monkeypatch.setenv("BIGAS_STORAGE", "memory")
    reset_storage_for_tests()
    credentials.set_password_hash("owner@example.com", hash_password("correct-horse"))
    from bigas.chat.auth import reset_chat_auth_state_for_tests

    reset_chat_auth_state_for_tests()


@pytest.fixture
def client(local_env):
    from app import create_app

    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_login_sets_session_cookie_and_token(client):
    resp = client.post(
        "/api/auth/login",
        data=json.dumps({"email": "owner@example.com", "password": "correct-horse"}),
        content_type="application/json",
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["user"]["email"] == "owner@example.com"
    assert data.get("session_token")
    assert data.get("csrf_token")
    cookie = resp.headers.get("Set-Cookie") or ""
    assert "bigas_session=" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie


def test_wrong_password_returns_401(client):
    resp = client.post(
        "/api/auth/login",
        data=json.dumps({"email": "owner@example.com", "password": "wrong"}),
        content_type="application/json",
    )
    assert resp.status_code == 401


def test_non_allowlisted_email_returns_401(client):
    resp = client.post(
        "/api/auth/login",
        data=json.dumps({"email": "stranger@example.com", "password": "correct-horse"}),
        content_type="application/json",
    )
    assert resp.status_code == 401


def test_rate_limit_after_repeated_failures(client):
    for _ in range(5):
        client.post(
            "/api/auth/login",
            data=json.dumps({"email": "owner@example.com", "password": "wrong"}),
            content_type="application/json",
        )
    resp = client.post(
        "/api/auth/login",
        data=json.dumps({"email": "owner@example.com", "password": "wrong"}),
        content_type="application/json",
    )
    assert resp.status_code == 429
    assert resp.headers.get("Retry-After")


def test_logout_clears_session(client):
    login = client.post(
        "/api/auth/login",
        data=json.dumps({"email": "owner@example.com", "password": "correct-horse"}),
        content_type="application/json",
    )
    token = login.get_json()["session_token"]
    verify = client.post(
        "/api/auth/verify",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    assert verify.status_code == 200

    out = client.post("/api/auth/logout")
    assert out.status_code == 200

    stale = client.post(
        "/api/auth/verify",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    assert stale.status_code == 401


def test_cookie_session_requires_csrf_on_mutating_request(client):
    login = client.post(
        "/api/auth/login",
        data=json.dumps({"email": "owner@example.com", "password": "correct-horse"}),
        content_type="application/json",
    )

    blocked = client.post("/api/auth/verify", content_type="application/json")
    assert blocked.status_code == 403

    csrf = login.get_json()["csrf_token"]
    ok = client.post(
        "/api/auth/verify",
        headers={"X-CSRF-Token": csrf, "Content-Type": "application/json"},
    )
    assert ok.status_code == 200


def test_bearer_auth_without_csrf_still_works(client):
    login = client.post(
        "/api/auth/login",
        data=json.dumps({"email": "owner@example.com", "password": "correct-horse"}),
        content_type="application/json",
    )
    token = login.get_json()["session_token"]
    resp = client.post(
        "/api/auth/verify",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    assert resp.status_code == 200


def test_local_mode_refuses_boot_without_secret(monkeypatch):
    monkeypatch.setenv("CHAT_AUTH_MODE", "local")
    monkeypatch.setenv("BIGAS_SESSION_SECRET", "")
    monkeypatch.setenv("CHAT_ADMIN_EMAILS", "owner@example.com")
    reset_storage_for_tests()
    from bigas.chat.auth import reset_chat_auth_state_for_tests

    reset_chat_auth_state_for_tests()
    with pytest.raises(RuntimeError, match="BIGAS_SESSION_SECRET"):
        from app import create_app

        create_app()


def test_set_password_cli_writes_hash(local_env, monkeypatch):
    from bigas.auth.cli import run_set_password
    from bigas.auth.crypto import verify_password

    monkeypatch.setattr("getpass.getpass", lambda _prompt: "cli-pass-123")
    assert run_set_password("owner@example.com") == 0
    cred = credentials.get_credential("owner@example.com")
    assert cred and verify_password("cli-pass-123", cred["password_hash"])