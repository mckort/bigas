"""Tests for scripts/gen_env.py."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = REPO_ROOT / "scripts"
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

import gen_env  # noqa: E402

from bigas.modules.registry import load_all_manifests, reset_registry_cache_for_tests


def test_gen_env_check_passes_on_repo():
    reset_registry_cache_for_tests()
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "gen_env.py"), "--check"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_secret_names_match_manifests():
    reset_registry_cache_for_tests()
    modules = load_all_manifests()
    expected = gen_env.secret_manager_secret_names(modules)
    text = (REPO_ROOT / "scripts" / "deploy_vars.sh").read_text(encoding="utf-8")
    assert "SECRET_MANAGER_SECRET_NAMES=(" in text
    for name in expected:
        assert f'"{name}"' in text


def test_check_fails_when_env_example_drifts():
    reset_registry_cache_for_tests()
    modules = load_all_manifests()
    real = gen_env.ENV_EXAMPLE_PATH
    backup = real.read_text(encoding="utf-8")
    try:
        real.write_text("STALE=1\n", encoding="utf-8")
        assert gen_env.check_outputs(gen_env.all_outputs(modules)) == 1
    finally:
        real.write_text(backup, encoding="utf-8")