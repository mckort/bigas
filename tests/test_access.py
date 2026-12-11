"""Access mode defaults and header-only access key auth."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

from app import create_app
from bigas.access import resolve_access_mode


@pytest.mark.parametrize(
    "env,expected",
    [
        ({"K_SERVICE": "bigas-srv", "BIGAS_ENV": ""}, "restricted"),
        ({"K_SERVICE": "", "BIGAS_ENV": "production"}, "restricted"),
        ({"K_SERVICE": "", "BIGAS_ENV": ""}, "restricted"),
        ({"K_SERVICE": "", "BIGAS_ENV": "local"}, "open"),
        ({"K_SERVICE": "bigas-srv", "BIGAS_ENV": "local"}, "restricted"),
        ({"K_SERVICE": "", "BIGAS_ENV": "local", "BIGAS_ACCESS_MODE": "restricted"}, "restricted"),
        ({"K_SERVICE": "", "BIGAS_ENV": "production", "BIGAS_ACCESS_MODE": "open"}, "open"),
    ],
)
def test_resolve_access_mode(monkeypatch, env, expected):
    for key in ("K_SERVICE", "BIGAS_ENV", "BIGAS_ACCESS_MODE"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert resolve_access_mode() == expected


def _restricted_client(monkeypatch):
    monkeypatch.setenv("GA4_PROPERTY_ID", "test-property")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("CHAT_AUTH_MODE", "dev")
    monkeypatch.setenv("BIGAS_ACCESS_MODE", "restricted")
    monkeypatch.setenv("BIGAS_ACCESS_KEYS", "secret-key")
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "off")
    app = create_app()
    app.config["TESTING"] = True
    return app.test_client()


def test_query_access_key_rejected_on_protected_route(monkeypatch):
    client = _restricted_client(monkeypatch)
    resp = client.post("/mcp/tools/get_latest_report?access_key=secret-key", json={})
    assert resp.status_code == 401
    body = resp.get_json()
    assert body.get("error") or body.get("detail")
    assert "query" in (body.get("error") or body.get("detail", "")).lower()

    both = client.post(
        "/mcp/tools/get_latest_report?access_key=secret-key",
        headers={"X-Bigas-Access-Key": "secret-key"},
        json={},
    )
    assert both.status_code == 401
    both_body = both.get_json()
    assert "query" in (both_body.get("error") or both_body.get("detail", "")).lower()


def _open_client(monkeypatch):
    monkeypatch.setenv("GA4_PROPERTY_ID", "test-property")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("CHAT_AUTH_MODE", "dev")
    monkeypatch.setenv("BIGAS_ACCESS_MODE", "open")
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "off")
    app = create_app()
    app.config["TESTING"] = True
    return app.test_client()


def test_query_access_key_rejected_in_open_mode(monkeypatch):
    client = _open_client(monkeypatch)
    resp = client.post("/mcp/tools/get_latest_report?access_key=secret-key", json={})
    assert resp.status_code == 401
    body = resp.get_json()
    assert "query" in (body.get("error") or body.get("detail", "")).lower()

    allowed = client.post("/mcp/tools/get_latest_report", json={})
    assert allowed.status_code != 401


def test_header_access_key_accepted(monkeypatch):
    client = _restricted_client(monkeypatch)
    resp = client.get(
        "/mcp/tools/get_latest_report",
        headers={"X-Bigas-Access-Key": "secret-key"},
    )
    assert resp.status_code != 401
    body = resp.get_json() or {}
    assert "query parameter" not in (body.get("error") or "").lower()


def test_is_valid_mcp_credential_uses_hmac_compare_digest(monkeypatch):
    client = _restricted_client(monkeypatch)
    with patch("bigas.access.hmac.compare_digest", return_value=False) as compare:
        resp = client.post(
            "/mcp/tools/get_latest_report",
            headers={"X-Bigas-Access-Key": "secret-key"},
            json={},
        )
    assert compare.called
    assert resp.status_code == 401


def test_deploy_sh_rejects_insecure_access_mode(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("BIGAS_ACCESS_MODE=open\nBIGAS_ACCESS_KEYS=sekret\n", encoding="utf-8")
    result = subprocess.run(
        ["bash", str(REPO_ROOT / "deploy.sh")],
        cwd=REPO_ROOT,
        env={**os.environ, "ENV_FILE": str(env_file)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "BIGAS_ACCESS_MODE=restricted" in result.stderr


def test_deploy_sh_rejects_missing_access_keys(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("BIGAS_ACCESS_MODE=restricted\nBIGAS_ACCESS_KEYS=\n", encoding="utf-8")
    result = subprocess.run(
        ["bash", str(REPO_ROOT / "deploy.sh")],
        cwd=REPO_ROOT,
        env={**os.environ, "ENV_FILE": str(env_file)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "BIGAS_ACCESS_KEYS" in result.stderr


def test_doctor_fails_public_url_with_open_mode(monkeypatch):
    from bigas.setup_check import instance_checks

    monkeypatch.setenv("BIGAS_PUBLIC_URL", "https://bigas.example.run.app")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("BIGAS_ENV", "local")
    monkeypatch.delenv("BIGAS_ACCESS_MODE", raising=False)
    monkeypatch.delenv("K_SERVICE", raising=False)

    checks = {c.id: c for c in instance_checks()}
    assert checks["access_mode"].status == "fail"


def test_doctor_fails_invalid_access_mode(monkeypatch):
    from bigas.setup_check import instance_checks

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("BIGAS_ACCESS_MODE", "sometimes")
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "on")
    monkeypatch.delenv("BIGAS_PUBLIC_URL", raising=False)
    monkeypatch.delenv("BIGAS_ACCESS_KEYS", raising=False)

    checks = {c.id: c for c in instance_checks()}
    assert checks["access_mode"].status == "fail"
    assert "open" in checks["access_mode"].message
    assert "restricted" in checks["access_mode"].message
    assert checks["agent_gateway"].status == "fail"