"""Local owner password auth (CHAT_AUTH_MODE=local)."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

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


def _login(client, email, *, headers=None):
    """Failed login. Vary the email so only the IP bucket can trip the limit."""
    return client.post(
        "/api/auth/login",
        data=json.dumps({"email": email, "password": "wrong"}),
        content_type="application/json",
        headers=headers,
    )


def test_login_rejects_non_object_json(client):
    resp = client.post(
        "/api/auth/login",
        data="[]",
        content_type="application/json",
    )
    assert resp.status_code == 400


def test_login_rejects_non_string_credentials(client):
    resp = client.post(
        "/api/auth/login",
        data=json.dumps({"email": 123, "password": ["x"]}),
        content_type="application/json",
    )
    assert resp.status_code == 400
    text = client.post(
        "/api/auth/login",
        data=json.dumps({"email": "owner@example.com", "password": ["x"]}),
        content_type="application/json",
    )
    assert text.status_code == 400


def test_empty_forwarded_for_shares_peer_rate_limit(client):
    for i in range(5):
        _login(client, f"empty-{i}@example.com")
    resp = _login(client, "empty-last@example.com", headers={"X-Forwarded-For": " "})
    assert resp.status_code == 429


def test_forwarded_for_leftmost_does_not_bypass_rate_limit(client):
    for i in range(5):
        _login(
            client,
            f"left-{i}@example.com",
            headers={"X-Forwarded-For": f"198.51.100.{i}, 203.0.113.10"},
        )
    resp = _login(
        client,
        "left-last@example.com",
        headers={"X-Forwarded-For": "198.51.100.99, 203.0.113.10"},
    )
    assert resp.status_code == 429


def test_untrusted_proxy_ignores_spoofed_forwarded_for(local_env, monkeypatch):
    monkeypatch.setenv("TRUST_PROXY_HEADERS", "false")
    from bigas.core.settings import reset_core_config_for_tests

    reset_core_config_for_tests()
    from app import create_app

    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as isolated:
        for i in range(5):
            _login(
                isolated,
                f"spoof-{i}@example.com",
                headers={"X-Forwarded-For": f"198.51.100.{i}"},
            )
        resp = _login(
            isolated,
            "spoof-last@example.com",
            headers={"X-Forwarded-For": "203.0.113.50"},
        )
    assert resp.status_code == 429


def test_session_cookie_is_secure_on_https(client):
    resp = client.post(
        "/api/auth/login",
        data=json.dumps({"email": "owner@example.com", "password": "correct-horse"}),
        content_type="application/json",
        headers={"X-Forwarded-Proto": "https"},
    )
    assert resp.status_code == 200
    cookie = resp.headers.get("Set-Cookie") or ""
    assert "Secure" in cookie


def test_session_cookie_secure_without_proxy_fix(local_env, monkeypatch):
    monkeypatch.setenv("TRUST_PROXY_HEADERS", "false")
    monkeypatch.setenv("BIGAS_ENV", "local")
    monkeypatch.setenv("BIGAS_ACCESS_MODE", "open")
    monkeypatch.delenv("K_SERVICE", raising=False)
    from bigas.core.settings import reset_core_config_for_tests

    reset_core_config_for_tests()
    from app import create_app

    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as isolated:
        plain = isolated.post(
            "/api/auth/login",
            data=json.dumps({"email": "owner@example.com", "password": "correct-horse"}),
            content_type="application/json",
        )
        secure = isolated.post(
            "/api/auth/login",
            data=json.dumps({"email": "owner@example.com", "password": "correct-horse"}),
            content_type="application/json",
            headers={"X-Forwarded-Proto": "https"},
        )
    assert "Secure" not in (plain.headers.get("Set-Cookie") or "")
    assert "Secure" in (secure.headers.get("Set-Cookie") or "")


def test_session_rejects_email_removed_from_allowlist(client, monkeypatch):
    login = client.post(
        "/api/auth/login",
        data=json.dumps({"email": "owner@example.com", "password": "correct-horse"}),
        content_type="application/json",
    )
    assert client.get("/api/auth/session").status_code == 200
    monkeypatch.setenv("CHAT_ADMIN_EMAILS", "other@example.com")
    resp = client.get("/api/auth/session")
    assert resp.status_code == 403
    assert resp.get_json().get("authenticated") is not True
    cleared = resp.headers.get("Set-Cookie") or ""
    assert "bigas_session=" in cleared


def test_last_active_write_is_throttled(client):
    from bigas.auth.session import get_session, resolve_session_token, unsign_session_token

    login = client.post(
        "/api/auth/login",
        data=json.dumps({"email": "owner@example.com", "password": "correct-horse"}),
        content_type="application/json",
    )
    token = login.get_json()["session_token"]
    session_id = unsign_session_token(token)
    before = get_session(session_id)["last_active_at"]
    resolve_session_token(token)
    assert get_session(session_id)["last_active_at"] == before

    stale = get_session(session_id)
    older = (datetime.now(timezone.utc) - timedelta(minutes=6)).replace(microsecond=0)
    stale["last_active_at"] = older.isoformat()
    from bigas.auth.session import COLLECTION
    from bigas.storage import get_storage

    get_storage().documents.put(COLLECTION, session_id, stale)
    resolve_session_token(token)
    assert get_session(session_id)["last_active_at"] != older.isoformat()


def test_logout_revokes_bearer_and_cookie_sessions(client):
    first = client.post(
        "/api/auth/login",
        data=json.dumps({"email": "owner@example.com", "password": "correct-horse"}),
        content_type="application/json",
    )
    token_a = first.get_json()["session_token"]
    client.delete_cookie("bigas_session")
    second = client.post(
        "/api/auth/login",
        data=json.dumps({"email": "owner@example.com", "password": "correct-horse"}),
        content_type="application/json",
    )
    token_b = second.get_json()["session_token"]
    out = client.post(
        "/api/auth/logout",
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert out.status_code == 200
    for token in (token_a, token_b):
        stale = client.post(
            "/api/auth/verify",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        assert stale.status_code == 401


def test_prune_expired_auth_documents(local_env):
    from bigas.auth.rate_limit import COLLECTION as LIMITS
    from bigas.auth.rate_limit import prune_expired_rate_limits
    from bigas.auth.session import COLLECTION as SESSIONS
    from bigas.auth.session import prune_expired_sessions
    from bigas.storage import get_storage

    docs = get_storage().documents
    past = (datetime.now(timezone.utc) - timedelta(days=1)).replace(microsecond=0).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0).isoformat()
    docs.put(SESSIONS, "expired", {"expires_at": past, "email": "owner@example.com"})
    docs.put(SESSIONS, "live", {"expires_at": future, "email": "owner@example.com"})
    docs.put(LIMITS, "ip:old", {"window_start": past, "failed_attempts": 1})
    docs.put(
        LIMITS,
        "ip:locked",
        {"window_start": past, "locked_until": future, "failed_attempts": 5},
    )
    assert prune_expired_sessions() >= 1
    assert docs.get(SESSIONS, "expired") is None
    assert docs.get(SESSIONS, "live") is not None
    assert prune_expired_rate_limits() >= 1
    assert docs.get(LIMITS, "ip:old") is None
    assert docs.get(LIMITS, "ip:locked") is not None


def test_prune_endpoint_requires_scheduler_auth(client):
    resp = client.post("/tasks/auth/prune-expired")
    assert resp.status_code in (401, 503)


def test_prune_endpoint_runs_with_access_key(local_env, monkeypatch):
    monkeypatch.setenv("BIGAS_ACCESS_KEYS", "prune-key")
    from bigas.core.settings import reset_core_config_for_tests

    reset_core_config_for_tests()
    from app import create_app

    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as isolated:
        denied = isolated.post("/tasks/auth/prune-expired")
        assert denied.status_code == 401
        ok = isolated.post(
            "/tasks/auth/prune-expired",
            headers={"X-Bigas-Access-Key": "prune-key"},
        )
    assert ok.status_code == 200
    assert ok.get_json()["ok"] is True


def test_chat_auth_mode_example_stays_unset():
    from bigas.modules.registry import get_module

    manifest = get_module("core")
    decl = next(item for item in manifest.env["optional"] if item.name == "CHAT_AUTH_MODE")
    assert decl.example == ""


def test_set_password_cli_writes_hash(local_env, monkeypatch):
    from bigas.auth.cli import run_set_password
    from bigas.auth.crypto import verify_password

    monkeypatch.setattr("getpass.getpass", lambda _prompt: "cli-pass-123")
    assert run_set_password("owner@example.com") == 0
    cred = credentials.get_credential("owner@example.com")
    assert cred and verify_password("cli-pass-123", cred["password_hash"])