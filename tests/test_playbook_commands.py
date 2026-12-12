"""CLI invocations documented in docs/setup/PLAYBOOK.md parse and run."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from bigas.modules.registry import reset_registry_cache_for_tests

REPO = Path(__file__).resolve().parents[1]

PLAYBOOK_HELP_CLI = [
    [sys.executable, "-m", "bigas", "setup", "--help"],
    [sys.executable, "-m", "bigas", "modules", "--help"],
    [sys.executable, "-m", "bigas", "doctor", "--help"],
    [sys.executable, "-m", "bigas", "auth", "--help"],
]

MINIMAL_ENV = """
GEMINI_API_KEY=test-playbook-key
CHAT_STORAGE_MODE=memory
CHAT_AUTH_MODE=dev
CHAT_DEV_TOKEN=bigas-dev-token
CHAT_ADMIN_EMAILS=dev@bigas.local
BIGAS_MODULES=core
""".strip()


def _env() -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": str(REPO)}


@pytest.mark.parametrize(
    "cmd",
    PLAYBOOK_HELP_CLI,
    ids=lambda c: " ".join(c[3:]) if len(c) > 3 else " ".join(c),
)
def test_playbook_bigas_cli_help(cmd: list[str]) -> None:
    result = subprocess.run(
        cmd,
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=90,
        env=_env(),
    )
    assert result.returncode == 0, result.stderr or result.stdout


@pytest.fixture(autouse=True)
def _fresh_registry() -> None:
    reset_registry_cache_for_tests()
    yield
    reset_registry_cache_for_tests()


def test_playbook_setup_status_json_documented(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(MINIMAL_ENV + "\n", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "bigas",
            "--env",
            str(env_file),
            "setup",
            "status",
            "--json",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=90,
        env=_env(),
    )
    data = json.loads(result.stdout)
    assert "active_modules" in data
    assert "modules" in data
    assert result.returncode in (0, 1)