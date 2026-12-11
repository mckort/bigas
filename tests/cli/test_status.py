"""Unit tests for setup status env-file reads and next-step prompts."""
from __future__ import annotations

import os
from pathlib import Path

from bigas.cli.status import build_status


def test_build_status_reads_storage_and_auth_from_env_file(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("CHAT_AUTH_MODE", "dev")
    monkeypatch.delenv("BIGAS_STORAGE_MODE", raising=False)
    monkeypatch.delenv("BIGAS_PUBLIC_URL", raising=False)
    env = tmp_path / ".env"
    env.write_text(
        "BIGAS_MODULES=core\n"
        "GEMINI_API_KEY=real-test-key\n"
        "CHAT_STORAGE_MODE=firestore\n"
        "CHAT_AUTH_MODE=firebase\n"
        "BIGAS_PUBLIC_URL=https://bigas.example\n",
        encoding="utf-8",
    )
    payload = build_status(env)
    assert payload["storage_backend"] == "firestore"
    assert payload["auth_backend"] == "firebase"
    assert os.environ.get("CHAT_STORAGE_MODE") == "memory"
    assert os.environ.get("CHAT_AUTH_MODE") == "dev"


def test_next_step_prompts_when_bind_address_is_all_interfaces(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "firestore")
    monkeypatch.setenv("CHAT_AUTH_MODE", "firebase")
    monkeypatch.delenv("BIGAS_PUBLIC_URL", raising=False)
    env = tmp_path / ".env"
    env.write_text(
        "BIGAS_MODULES=core\n"
        "GEMINI_API_KEY=real-test-key\n"
        "HOST=0.0.0.0\n"
        "PORT=8080\n"
        "CHAT_STORAGE_MODE=firestore\n"
        "CHAT_AUTH_MODE=firebase\n",
        encoding="utf-8",
    )
    payload = build_status(env)
    assert payload["public_url"] == "http://0.0.0.0:8080"
    assert "BIGAS_PUBLIC_URL" in payload["next_step"]
