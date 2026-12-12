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

from bigas.modules.registry import (
    MODULES_DIR,
    EnvVarDeclaration,
    ModuleManifest,
    load_all_manifests,
    reset_registry_cache_for_tests,
)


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
    modules = load_all_manifests(MODULES_DIR)
    expected = gen_env.secret_manager_secret_names(modules)
    text = (REPO_ROOT / "scripts" / "deploy_vars.sh").read_text(encoding="utf-8")
    assert "CLOUD_RUN_SECRET_NAMES=(" in text
    assert "SECRET_MANAGER_SECRET_NAMES=(" not in text
    assert "CLOUD_RUN_OMIT_WHEN_SECRET_MANAGER" not in text
    assert "OMIT_FROM_CLOUD_RUN_WHEN_SECRET_MANAGER" not in gen_env.__dict__
    for name in expected:
        assert f'"{name}"' in text
    quoted = text.split("CLOUD_RUN_YAML_SINGLE_QUOTED=", 1)[1]
    for json_name in (
        "FIREBASE_SERVICE_ACCOUNT_JSON",
        "X_CREDENTIALS_JSON",
        "BIGAS_STAGING_ENV_MAP",
    ):
        assert f'"{json_name}"' in quoted


def test_default_example_url_suffix_is_lowercase():
    assert gen_env._default_example("DISCORD_WEBHOOK_URL", "optional") == (
        "https://example.com/discord_webhook_url"
    )
    assert gen_env._default_example("SERVER_URL", "optional").startswith("https://")
    assert gen_env._default_example("GPW_STORE_API_URL", "optional").startswith("https://")
    assert gen_env._default_example("DISCORD_WEBHOOK_URL_CTO", "secrets") == ""


def test_deploy_bootstrap_and_okr_models_are_declared():
    reset_registry_cache_for_tests()
    modules = load_all_manifests(MODULES_DIR)
    example = gen_env.render_env_example(modules)
    for name in (
        "DOCKER_REPO",
        "IMAGE_NAME",
        "IMAGE_TAG",
        "GOOGLE_SERVICE_ACCOUNT_EMAIL",
    ):
        assert f"{name}=" in example
        assert name in gen_env.NOT_CLOUD_RUN
    assert "BIGAS_ACCESS_MODE=restricted" in example
    assert "BIGAS_ACCESS_KEYS=your_bigas_access_key_here" in example
    assert "BIGAS_AGENT_GATEWAY=off" in example
    cloud = gen_env._cloud_run_var_names(modules)
    assert "BIGAS_OKR_RESEARCH_MODEL" in cloud
    assert "BIGAS_OKR_PLAN_MODEL" in cloud
    assert "DOCKER_REPO" not in cloud
    assert "GOOGLE_SERVICE_ACCOUNT_EMAIL" not in cloud


def test_secret_names_are_deduped():
    decl = EnvVarDeclaration(name="SHARED_SECRET")
    env = {"required": (), "optional": (), "secrets": (decl,)}
    modules = {
        "a": ModuleManifest(name="a", title="A", summary="A", env=env),
        "b": ModuleManifest(name="b", title="B", summary="B", env=env),
    }
    assert gen_env.secret_manager_secret_names(modules) == sorted(
        {"SHARED_SECRET", *gen_env.INTERIM_SECRET_NAMES}
    )
    example = gen_env.render_env_example(modules)
    assert "SECRET_MANAGER_SECRET_NAMES=" in example
    assert "SHARED_SECRET" in example.split("SECRET_MANAGER_SECRET_NAMES=", 1)[1].split("\n", 1)[0]
    assert "SHARED_SECRET,SHARED_SECRET" not in example


def test_check_fails_when_env_example_drifts():
    reset_registry_cache_for_tests()
    modules = load_all_manifests(MODULES_DIR)
    outputs = gen_env.all_outputs(modules)
    outputs[gen_env.ENV_EXAMPLE_PATH] = "STALE=1\n"
    assert gen_env.check_outputs(outputs) == 1