"""Cloud Run --set-secrets helpers and doctor plain-env detection."""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bigas.cloud_run_secrets import (  # noqa: E402
    PORTFOLIO_SECRET_ID,
    build_set_secrets_pairs,
    container_env_from_service_describe,
    filter_plain_env_yaml_line_keys,
    plain_secret_env_violations,
    resolve_set_secrets_pairs_for_deploy,
    sync_portfolio_file_to_secret,
)
from bigas.setup_check import cloud_run_secret_mount_checks  # noqa: E402


def test_build_set_secrets_pairs_only_non_empty():
    pairs = build_set_secrets_pairs(
        {"GEMINI_API_KEY": "g", "OPENAI_API_KEY": "", "BIGAS_ACCESS_KEYS": "k"},
        secret_names=["GEMINI_API_KEY", "OPENAI_API_KEY", "BIGAS_ACCESS_KEYS"],
    )
    assert pairs == ["GEMINI_API_KEY=GEMINI_API_KEY:latest", "BIGAS_ACCESS_KEYS=BIGAS_ACCESS_KEYS:latest"]


def test_build_set_secrets_pairs_force_mount_without_env_value():
    pairs = build_set_secrets_pairs(
        {"GEMINI_API_KEY": ""},
        secret_names=["GEMINI_API_KEY", PORTFOLIO_SECRET_ID],
        force_mount_names=[PORTFOLIO_SECRET_ID],
    )
    assert pairs == [f"{PORTFOLIO_SECRET_ID}={PORTFOLIO_SECRET_ID}:latest"]


def test_build_set_secrets_pairs_env_value_and_force_mount_no_duplicate():
    pairs = build_set_secrets_pairs(
        {PORTFOLIO_SECRET_ID: "inline-yaml"},
        secret_names=[PORTFOLIO_SECRET_ID],
        force_mount_names=[PORTFOLIO_SECRET_ID],
    )
    assert pairs == [f"{PORTFOLIO_SECRET_ID}={PORTFOLIO_SECRET_ID}:latest"]


def test_resolve_set_secrets_mounts_portfolio_when_secret_exists(tmp_path, monkeypatch):
    calls: list[list[str]] = []

    def fake_run_bytes(cmd):
        calls.append(list(cmd))
        if "access" in cmd:
            return 0, b"projects:\n"
        return 1, b""

    env = {"GOOGLE_PROJECT_ID": "acme", "BIGAS_PORTFOLIO_FILE": str(tmp_path / "missing.yaml")}
    pairs, warnings = resolve_set_secrets_pairs_for_deploy(
        env,
        repo_root=tmp_path,
        run_bytes=fake_run_bytes,
    )
    assert not warnings
    assert f"{PORTFOLIO_SECRET_ID}={PORTFOLIO_SECRET_ID}:latest" in pairs


def test_resolve_set_secrets_warns_when_no_file_or_secret(tmp_path):
    def fake_run_bytes(cmd):
        return 1, b""

    env = {"GOOGLE_PROJECT_ID": "acme", "BIGAS_PORTFOLIO_FILE": str(tmp_path / "missing.yaml")}
    pairs, warnings = resolve_set_secrets_pairs_for_deploy(
        env,
        repo_root=tmp_path,
        run_bytes=fake_run_bytes,
    )
    assert any("WARNING" in w and "BIGAS_PORTFOLIO_CONFIG" in w for w in warnings)
    assert PORTFOLIO_SECRET_ID not in ",".join(pairs)


def test_sync_portfolio_skips_new_version_when_unchanged(tmp_path):
    path = tmp_path / "bigas.portfolio.yaml"
    path.write_bytes(b"projects: []\n")
    added: list[bool] = []

    def fake_run_bytes(cmd):
        if "access" in cmd:
            return 0, path.read_bytes()
        return 0, b""

    def fake_run(cmd):
        if cmd[:4] == ["gcloud", "secrets", "versions", "add"]:
            added.append(True)
        return 0

    status = sync_portfolio_file_to_secret(
        project="acme",
        file_path=path,
        run=fake_run,
        run_bytes=fake_run_bytes,
    )
    assert status == "unchanged"
    assert not added


def test_sync_portfolio_creates_when_secret_missing(tmp_path, monkeypatch):
    import subprocess

    path = tmp_path / "bigas.portfolio.yaml"
    path.write_bytes(b"projects: []\n")
    created: list[bool] = []
    versions: list[bool] = []

    def fake_run_bytes(cmd):
        if "access" in cmd:
            return 1, b""
        if "get-iam-policy" in cmd:
            return 0, b'{"bindings":[]}'
        return 0, b""

    def fake_run(cmd):
        if cmd[:3] == ["gcloud", "secrets", "create"]:
            created.append(True)
            return 0
        if cmd[:4] == ["gcloud", "secrets", "add-iam-policy-binding"]:
            return 0
        return 0

    def fake_subprocess_run(cmd, **kwargs):
        if len(cmd) >= 4 and cmd[:4] == ["gcloud", "secrets", "versions", "add"]:
            versions.append(True)
            return subprocess.CompletedProcess(cmd, 0)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr("bigas.cloud_run_secrets.subprocess.run", fake_subprocess_run)
    status = sync_portfolio_file_to_secret(
        project="acme",
        file_path=path,
        service_account_email="run@acme.iam.gserviceaccount.com",
        run=fake_run,
        run_bytes=fake_run_bytes,
    )
    assert status == "created"
    assert created
    assert versions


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
    assert "resolve_set_secrets_pairs_for_deploy" in text


def test_dockerignore_excludes_portfolio_and_env():
    text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert "bigas.portfolio*.yaml" in text
    assert "!bigas.portfolio.example.yaml" in text
    assert ".env*" in text
    assert "!env.example" in text


def test_doctor_warns_empty_portfolio_on_cloud_run(monkeypatch):
    monkeypatch.setenv("K_SERVICE", "mcp-marketing")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("BIGAS_PORTFOLIO_CONFIG", raising=False)
    monkeypatch.setenv("BIGAS_PORTFOLIO_FILE", str(REPO_ROOT / "nonexistent-portfolio.yaml"))
    from bigas.portfolio import reload_portfolio_config

    reload_portfolio_config()
    from bigas.setup_check import instance_checks

    ids = [c.id for c in instance_checks()]
    assert "portfolio_cloud_run" in ids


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