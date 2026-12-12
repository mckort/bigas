"""Cloud Run --set-secrets helpers and doctor plain-env detection."""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bigas.cloud_run_secrets import (  # noqa: E402
    build_set_secrets_pairs,
    container_env_from_service_describe,
    filter_plain_env_yaml_line_keys,
    plain_secret_env_violations,
)
from bigas.setup_check import cloud_run_secret_mount_checks  # noqa: E402


def test_build_set_secrets_pairs_only_non_empty():
    pairs = build_set_secrets_pairs(
        {"GEMINI_API_KEY": "g", "OPENAI_API_KEY": "", "BIGAS_ACCESS_KEYS": "k"},
        secret_names=["GEMINI_API_KEY", "OPENAI_API_KEY", "BIGAS_ACCESS_KEYS"],
    )
    assert pairs == ["GEMINI_API_KEY=GEMINI_API_KEY:latest", "BIGAS_ACCESS_KEYS=BIGAS_ACCESS_KEYS:latest"]


def test_plain_secret_env_violations_detects_value_not_value_from():
    env = [
        {"name": "JIRA_API_TOKEN", "value": "plain"},
        {"name": "GEMINI_API_KEY", "valueFrom": {"secretKeyRef": {"name": "GEMINI_API_KEY"}}},
        {"name": "PUBLIC", "value": "ok"},
    ]
    assert plain_secret_env_violations(env, secret_names=["JIRA_API_TOKEN", "GEMINI_API_KEY"]) == [
        "JIRA_API_TOKEN"
    ]


def test_filter_plain_env_yaml_line_keys():
    lines = [
        'DEPLOYMENT_MODE: "standalone"\n',
        'JIRA_API_TOKEN: "secret"\n',
        "GEMINI_API_KEY: 'x'\n",
    ]
    out = filter_plain_env_yaml_line_keys(lines, secret_names={"JIRA_API_TOKEN", "GEMINI_API_KEY"})
    assert out == ['DEPLOYMENT_MODE: "standalone"\n']


def test_explicit_empty_secret_names_do_not_fall_back():
    assert build_set_secrets_pairs({"GEMINI_API_KEY": "g"}, secret_names=[]) == []
    assert plain_secret_env_violations(
        [{"name": "GEMINI_API_KEY", "value": "plain"}],
        secret_names=[],
    ) == []
    assert filter_plain_env_yaml_line_keys(
        ['GEMINI_API_KEY: "g"\n'],
        secret_names=set(),
    ) == ['GEMINI_API_KEY: "g"\n']


def test_container_env_from_service_describe_ignores_null_container():
    payload = {"spec": {"template": {"spec": {"containers": [None]}}}}
    assert container_env_from_service_describe(payload) == []


def test_container_env_from_service_describe():
    payload = {
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {"env": [{"name": "A", "value": "1"}]},
                    ]
                }
            }
        }
    }
    assert container_env_from_service_describe(payload) == [{"name": "A", "value": "1"}]


def test_deploy_sh_legacy_cleanup_follows_the_service_being_deployed():
    text = (REPO_ROOT / "deploy.sh").read_text(encoding="utf-8")
    assert "service = '${CLOUD_RUN_SERVICE}'" in text
    assert "region = '${CLOUD_RUN_REGION}'" in text
    assert "CLOUD_RUN_SERVICE," not in text
    assert "--no-traffic" in text
    assert "_deploy_skip_when_secret_manager" not in text


def test_doctor_cloud_run_secrets_bounds_gcloud(monkeypatch):
    import shutil
    import subprocess

    captured = {}

    def fake_run(args, **kwargs):
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(args, 1, "", "denied")

    monkeypatch.setenv("GOOGLE_PROJECT_ID", "acme")
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/gcloud")
    monkeypatch.setattr(subprocess, "run", fake_run)
    checks = cloud_run_secret_mount_checks()
    assert captured["kwargs"]["timeout"] == 60
    assert checks[0].status == "info"
    assert "denied" in checks[0].message


def test_doctor_cloud_run_secrets_timeout_is_a_skip(monkeypatch):
    import shutil
    import subprocess

    def fake_run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs.get("timeout", 60))

    monkeypatch.setenv("GOOGLE_PROJECT_ID", "acme")
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/gcloud")
    monkeypatch.setattr(subprocess, "run", fake_run)
    checks = cloud_run_secret_mount_checks()
    assert checks[0].status == "info"
    assert "timed out" in checks[0].message


def test_doctor_cloud_run_secrets_skips_without_gcloud(monkeypatch):
    import shutil

    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _: None)
    checks = cloud_run_secret_mount_checks()
    assert checks[0].id == "cloud_run_secrets"
    assert checks[0].status == "info"
    assert "gcloud" in checks[0].message