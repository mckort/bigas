"""Integration tests for ``python -m bigas`` setup CLI."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from bigas.cli.status import build_status, run_status
from bigas.doctor import run_doctor_report
from bigas.modules.registry import reset_registry_cache_for_tests

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _fresh_registry():
    reset_registry_cache_for_tests()
    yield
    reset_registry_cache_for_tests()


def _run_bigas_cli(args: list[str], *, env_file: Path) -> subprocess.CompletedProcess:
    cmd = [sys.executable, "-m", "bigas", "--env", str(env_file), *args]
    return subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "CHAT_STORAGE_MODE": "memory",
            "GEMINI_API_KEY": "test-key-local",
        },
    )


def test_setup_status_json(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text(
        "BIGAS_MODULES=core,gateway\nGEMINI_API_KEY=test\nCHAT_STORAGE_MODE=memory\n",
        encoding="utf-8",
    )
    proc = _run_bigas_cli(["setup", "status", "--json"], env_file=env)
    assert proc.returncode in (0, 1)
    data = json.loads(proc.stdout)
    assert "core" in data["active_modules"]
    assert "storage_backend" in data
    assert "auth_backend" in data
    assert "next_step" in data
    assert data["modules"]["core"]["status"] in ("ok", "partial", "missing_required")


def test_modules_list_includes_manifests(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text("BIGAS_MODULES=core\n", encoding="utf-8")
    proc = _run_bigas_cli(["modules", "list", "--json"], env_file=env)
    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    names = {row["name"] for row in data["modules"]}
    assert "gateway" in names
    assert "product" in names


def test_modules_enable_and_disable(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text(
        "BIGAS_MODULES=core\nGEMINI_API_KEY=TOP_SECRET\n",
        encoding="utf-8",
    )
    enable = _run_bigas_cli(["modules", "enable", "gateway"], env_file=env)
    assert enable.returncode == 0
    assert "gateway" in enable.stdout.lower()
    assert "TOP_SECRET" not in enable.stdout
    assert "TOP_SECRET" not in enable.stderr
    assert "TOP_SECRET" in env.read_text(encoding="utf-8")
    text = env.read_text(encoding="utf-8")
    assert "gateway" in get_bigas_modules_from_text(text)

    disable = _run_bigas_cli(["modules", "disable", "gateway"], env_file=env)
    assert disable.returncode == 0
    text_after = env.read_text(encoding="utf-8")
    assert "gateway" not in get_bigas_modules_from_text(text_after)


def get_bigas_modules_from_text(text: str) -> list[str]:
    from bigas.cli.env_editor import get_bigas_modules_from_text as _g

    return _g(text)


def test_doctor_module_filter_json(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=test\nCHAT_STORAGE_MODE=memory\n", encoding="utf-8")
    proc = _run_bigas_cli(
        ["doctor", "--module", "gateway", "--json", "--offline"],
        env_file=env,
    )
    assert proc.returncode in (0, 1)
    data = json.loads(proc.stdout)
    assert "checks" in data
    assert "summary" in data
    for check in data["checks"]:
        assert check.get("module") == "gateway"
        assert "fix" in check


def test_doctor_rejects_blank_module_name():
    with pytest.raises(KeyError):
        run_doctor_report(offline=True, module="")
    with pytest.raises(KeyError):
        run_doctor_report(offline=True, module="   ")


def test_status_file_values_win_over_process_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    env = tmp_path / ".env"
    env.write_text(
        "BIGAS_MODULES=core\n"
        "GEMINI_API_KEY=from-file\n"
        "BIGAS_STORAGE_MODE=memory\n"
        "CHAT_AUTH_MODE=dev\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("BIGAS_MODULES", "gateway")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("BIGAS_STORAGE_MODE", "firestore")
    monkeypatch.setenv("CHAT_AUTH_MODE", "firebase")

    payload = build_status(env)
    assert payload["active_modules"] == ["core"]
    assert payload["storage_backend"] == "memory"
    assert payload["auth_backend"] == "dev_token"
    assert os.environ["CHAT_AUTH_MODE"] == "firebase"
    assert os.environ["BIGAS_STORAGE_MODE"] == "firestore"
    assert run_status(env_path=env, as_json=True) == 0


def test_doctor_missing_env_warns_once(tmp_path: Path):
    missing = tmp_path / "missing.env"
    warning = "not found; using the current environment only"
    script = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "bigas_doctor.py"),
            "--offline",
            "--module",
            "core",
            "--env-file",
            str(missing),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        env={**os.environ, "CHAT_STORAGE_MODE": "memory"},
    )
    assert script.stdout.count(warning) == 1

    cli = _run_bigas_cli(["doctor", "--offline"], env_file=missing)
    assert cli.stdout.count(warning) == 1

    as_json = _run_bigas_cli(["doctor", "--json", "--offline"], env_file=missing)
    assert warning not in as_json.stdout
    assert warning not in as_json.stderr


def test_doctor_unknown_module_exit_code(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    proc = _run_bigas_cli(
        ["doctor", "--module", "not_a_module", "--json", "--offline"],
        env_file=env,
    )
    assert proc.returncode == 2
    assert "Unknown module" in proc.stderr or "error" in proc.stdout


def test_legacy_bigas_doctor_script(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=test\nCHAT_STORAGE_MODE=memory\n", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "bigas_doctor.py"), "--offline", "--env-file", str(env)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        env={**os.environ, "CHAT_STORAGE_MODE": "memory"},
    )
    assert proc.returncode in (0, 1)
    assert "Bigas doctor" in proc.stdout