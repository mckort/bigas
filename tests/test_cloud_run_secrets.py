"""Cloud Run --set-secrets helpers and doctor plain-env detection."""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bigas.cloud_run_secrets import (  # noqa: E402
    PORTFOLIO_SECRET_ID,
    PORTFOLIO_SYNC_FAILED_WARNING,
    build_set_secrets_pairs,
    container_env_from_service_describe,
    env_names_to_clear_before_deploy,
    filter_plain_env_yaml_line_keys,
    format_plain_secret_env_yaml,
    gcloud_secret_version_status,
    plain_secret_env_violations,
    resolve_set_secrets_pairs_for_deploy,
    split_secret_mounts,
    sync_portfolio_file_to_secret,
)
from bigas.secret_manager_iam import service_account_has_secret_accessor  # noqa: E402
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


def test_split_secret_mounts_keeps_missing_names_as_plain():
    pairs = [
        "GEMINI_API_KEY=GEMINI_API_KEY:latest",
        "BIGAS_ACCESS_KEYS=BIGAS_ACCESS_KEYS:latest",
        "OPENAI_API_KEY=OPENAI_API_KEY:latest",
    ]

    def status(secret_id):
        if secret_id == "GEMINI_API_KEY":
            return "present"
        if secret_id == "OPENAI_API_KEY":
            return "unverified"
        return "missing"

    mounts, plain, warnings = split_secret_mounts(pairs, status_for=status)
    assert mounts == ["GEMINI_API_KEY=GEMINI_API_KEY:latest"]
    assert plain == ["BIGAS_ACCESS_KEYS", "OPENAI_API_KEY"]
    text = " ".join(warnings)
    assert "BIGAS_ACCESS_KEYS" in text
    assert "no latest version" in text
    assert "OPENAI_API_KEY" in text
    assert "Could not verify" in text


def test_split_secret_mounts_skips_known_present_without_status_call():
    called = []

    def status(secret_id):
        called.append(secret_id)
        return "missing"

    mounts, plain, warnings = split_secret_mounts(
        [f"{PORTFOLIO_SECRET_ID}={PORTFOLIO_SECRET_ID}:latest"],
        known_present={PORTFOLIO_SECRET_ID},
        status_for=status,
    )
    assert mounts == [f"{PORTFOLIO_SECRET_ID}={PORTFOLIO_SECRET_ID}:latest"]
    assert plain == []
    assert warnings == []
    assert called == []


def test_env_names_to_clear_before_deploy_switches_type_only():
    container_env = [
        {"name": "BIGAS_ACCESS_KEYS", "valueFrom": {"secretKeyRef": {"name": "BIGAS_ACCESS_KEYS"}}},
        {"name": "GEMINI_API_KEY", "value": "plain"},
        {"name": "OPENAI_API_KEY", "value": "stay-plain"},
        {"name": "PUBLIC", "value": "ok"},
    ]
    plain_clear, secret_clear = env_names_to_clear_before_deploy(
        container_env,
        mount_names={"GEMINI_API_KEY"},
        plain_names={"BIGAS_ACCESS_KEYS"},
    )
    assert plain_clear == ["GEMINI_API_KEY"]
    assert secret_clear == ["BIGAS_ACCESS_KEYS"]


def test_gcloud_secret_version_status_classifies_not_found(monkeypatch):
    import subprocess

    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(cmd, 1, b"", b"ERROR: NOT_FOUND: Secret was not found.")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert gcloud_secret_version_status("acme", "BIGAS_ACCESS_KEYS") == "missing"
    assert captured["cmd"][1] == "--quiet"
    assert captured["kwargs"]["stdin"] is subprocess.DEVNULL
    assert captured["kwargs"]["timeout"] == 30


def test_gcloud_secret_version_status_present_discards_payload(monkeypatch):
    import subprocess

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, b"super-secret", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert gcloud_secret_version_status("acme", "GEMINI_API_KEY") == "present"


def test_resolve_demotes_missing_secret_and_hides_values(tmp_path):
    def status(secret_id):
        if secret_id == "GEMINI_API_KEY":
            return "present"
        return "missing"

    def fake_run_bytes(cmd):
        return 1, b""

    env = {
        "GOOGLE_PROJECT_ID": "acme",
        "BIGAS_PORTFOLIO_FILE": str(tmp_path / "missing.yaml"),
        "GEMINI_API_KEY": "gemini-value",
        "BIGAS_ACCESS_KEYS": "access-key-value",
    }
    pairs, plain, warnings = resolve_set_secrets_pairs_for_deploy(
        env,
        repo_root=tmp_path,
        run_bytes=fake_run_bytes,
        secret_status=status,
    )
    assert "GEMINI_API_KEY=GEMINI_API_KEY:latest" in pairs
    assert all("BIGAS_ACCESS_KEYS" not in pair for pair in pairs)
    assert "BIGAS_ACCESS_KEYS" in plain
    text = " ".join(warnings)
    assert "BIGAS_ACCESS_KEYS" in text
    assert "access-key-value" not in text
    assert "gemini-value" not in text


def test_resolve_set_secrets_mounts_portfolio_when_secret_exists(tmp_path):
    calls: list[list[str]] = []

    def fake_run_bytes(cmd):
        calls.append(list(cmd))
        if "access" in cmd:
            return 0, b"projects:\n"
        return 1, b""

    env = {"GOOGLE_PROJECT_ID": "acme", "BIGAS_PORTFOLIO_FILE": str(tmp_path / "missing.yaml")}
    pairs, _plain, warnings = resolve_set_secrets_pairs_for_deploy(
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
    pairs, _plain, warnings = resolve_set_secrets_pairs_for_deploy(
        env,
        repo_root=tmp_path,
        run_bytes=fake_run_bytes,
    )
    assert any("WARNING" in w and "BIGAS_PORTFOLIO_CONFIG" in w for w in warnings)
    assert PORTFOLIO_SECRET_ID not in ",".join(pairs)


def test_resolve_set_secrets_status_on_stderr_skips_repeat_access(tmp_path, capsys):
    path = tmp_path / "bigas.portfolio.yaml"
    path.write_bytes(b"projects: []\n")
    access_calls = []

    def fake_run_bytes(cmd):
        if "access" in cmd:
            access_calls.append(list(cmd))
            return 0, b"projects: []\n"
        if "get-iam-policy" in cmd:
            return 0, (
                b'{"bindings":[{"role":"roles/secretmanager.secretAccessor",'
                b'"members":["serviceAccount:run@acme.iam.gserviceaccount.com"]}]}'
            )
        return 0, b""

    env = {
        "GOOGLE_PROJECT_ID": "acme",
        "GOOGLE_SERVICE_ACCOUNT_EMAIL": "run@acme.iam.gserviceaccount.com",
        "BIGAS_PORTFOLIO_FILE": "bigas.portfolio.yaml",
    }
    pairs, _plain, warnings = resolve_set_secrets_pairs_for_deploy(
        env,
        repo_root=tmp_path,
        run=lambda cmd: 0,
        run_bytes=fake_run_bytes,
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "BIGAS_PORTFOLIO_CONFIG is up to date" in captured.err
    assert not warnings
    assert f"{PORTFOLIO_SECRET_ID}={PORTFOLIO_SECRET_ID}:latest" in pairs
    assert len(access_calls) == 1


def test_resolve_set_secrets_surfaces_portfolio_sync_failure(tmp_path, monkeypatch, capsys):
    path = tmp_path / "bigas.portfolio.yaml"
    path.write_bytes(b"projects: []\n")
    monkeypatch.setattr(
        "bigas.cloud_run_secrets.sync_portfolio_file_to_secret",
        lambda **kwargs: "failed",
    )
    status_calls = []
    byte_calls = []

    def secret_status(secret_id):
        status_calls.append(secret_id)
        return "missing"

    def fake_run_bytes(cmd):
        byte_calls.append(list(cmd))
        return 1, b""

    pairs, plain, warnings = resolve_set_secrets_pairs_for_deploy(
        {"GOOGLE_PROJECT_ID": "acme", "GEMINI_API_KEY": "gemini-value"},
        repo_root=tmp_path,
        run_bytes=fake_run_bytes,
        secret_status=secret_status,
    )
    assert warnings == [PORTFOLIO_SYNC_FAILED_WARNING]
    assert pairs == []
    assert plain == []
    assert status_calls == []
    assert byte_calls == []
    assert "gemini-value" not in " ".join(warnings)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "🔐" not in captured.out


def test_resolve_blank_portfolio_file_falls_back_to_default_name(tmp_path, monkeypatch):
    path = tmp_path / "bigas.portfolio.yaml"
    path.write_bytes(b"projects: []\n")
    seen = []

    def fake_sync(**kwargs):
        seen.append(kwargs["file_path"])
        return "unchanged"

    monkeypatch.setattr("bigas.cloud_run_secrets.sync_portfolio_file_to_secret", fake_sync)
    pairs, _plain, warnings = resolve_set_secrets_pairs_for_deploy(
        {"GOOGLE_PROJECT_ID": "acme", "BIGAS_PORTFOLIO_FILE": "  \t  "},
        repo_root=tmp_path,
    )
    assert seen == [path]
    assert not warnings
    assert f"{PORTFOLIO_SECRET_ID}={PORTFOLIO_SECRET_ID}:latest" in pairs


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


def test_sync_portfolio_returns_failed_when_iam_grant_fails(tmp_path, monkeypatch):
    import subprocess

    path = tmp_path / "bigas.portfolio.yaml"
    path.write_bytes(b"projects: []\n")

    def fake_run_bytes(cmd):
        if "access" in cmd:
            return 1, b""
        if "get-iam-policy" in cmd:
            return 0, b'{"bindings":[]}'
        return 0, b""

    def fake_run(cmd):
        if "add-iam-policy-binding" in cmd:
            return 1
        return 0

    def fake_subprocess_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr("bigas.cloud_run_secrets.subprocess.run", fake_subprocess_run)
    status = sync_portfolio_file_to_secret(
        project="acme",
        file_path=path,
        service_account_email="run@acme.iam.gserviceaccount.com",
        run=fake_run,
        run_bytes=fake_run_bytes,
    )
    assert status == "failed"


def test_sync_portfolio_ensures_iam_when_unchanged(tmp_path):
    path = tmp_path / "bigas.portfolio.yaml"
    path.write_bytes(b"projects: []\n")
    grants = []

    def fake_run_bytes(cmd):
        if "access" in cmd:
            return 0, path.read_bytes()
        if "get-iam-policy" in cmd:
            return 0, b'{"bindings":[]}'
        return 0, b""

    def fake_run(cmd):
        if "add-iam-policy-binding" in cmd:
            grants.append(list(cmd))
            return 0
        return 0

    status = sync_portfolio_file_to_secret(
        project="acme",
        file_path=path,
        service_account_email="run@acme.iam.gserviceaccount.com",
        run=fake_run,
        run_bytes=fake_run_bytes,
    )
    assert status == "unchanged"
    assert len(grants) == 1
    assert PORTFOLIO_SECRET_ID in grants[0]
    assert any(part.endswith("run@acme.iam.gserviceaccount.com") for part in grants[0])


def test_sync_portfolio_ensures_iam_when_updated(tmp_path, monkeypatch):
    import subprocess

    path = tmp_path / "bigas.portfolio.yaml"
    path.write_bytes(b"projects: []\n")
    grants = []

    def fake_run_bytes(cmd):
        if "access" in cmd:
            return 0, b"old: []\n"
        if "get-iam-policy" in cmd:
            return 0, b'{"bindings":[]}'
        return 0, b""

    def fake_run(cmd):
        if "add-iam-policy-binding" in cmd:
            grants.append(list(cmd))
            return 0
        return 0

    monkeypatch.setattr(
        "bigas.cloud_run_secrets.subprocess.run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0),
    )
    status = sync_portfolio_file_to_secret(
        project="acme",
        file_path=path,
        service_account_email="run@acme.iam.gserviceaccount.com",
        run=fake_run,
        run_bytes=fake_run_bytes,
    )
    assert status == "updated"
    assert grants


def test_service_account_has_secret_accessor_rejects_non_dict_payload():
    def run_with_output(cmd):
        return 0, b"null"

    assert (
        service_account_has_secret_accessor(
            project="acme",
            secret_id=PORTFOLIO_SECRET_ID,
            service_account_email="run@acme.iam.gserviceaccount.com",
            run_with_output=run_with_output,
        )
        is False
    )


def test_plain_secret_env_violations_detects_value_not_value_from():
    env = [
        {"name": "JIRA_API_TOKEN", "value": "plain"},
        {"name": "GEMINI_API_KEY", "valueFrom": {"secretKeyRef": {"name": "GEMINI_API_KEY"}}},
        {"name": "PUBLIC", "value": "ok"},
    ]
    assert plain_secret_env_violations(env, secret_names=["JIRA_API_TOKEN", "GEMINI_API_KEY"]) == [
        "JIRA_API_TOKEN"
    ]


def test_format_plain_secret_env_yaml_round_trips_special_characters():
    import yaml

    pem = "-----BEGIN PRIVATE KEY-----\nMIIE\n-----END PRIVATE KEY-----\n"
    service_account = '{"private_key":"-----BEGIN-----\\nMIIE\\n","client_email":"a@b.c"}'
    values = {
        "X_CREDENTIALS_JSON": service_account,
        "BIGAS_EMAIL_PASSWORD": pem,
        "BIGAS_PORTFOLIO_CONFIG": "projects:\n  - key: BIG\n    name: \"quoted\"\n",
        "GEMINI_API_KEY": "tok'en\"with\\slash",
        "BIGAS_ACCESS_KEYS": "true",
        "OPENAI_API_KEY": "1",
        "ANTHROPIC_API_KEY": "null",
        "GITHUB_TOKEN": "päss\u0001",
        "JIRA_API_TOKEN": "",
    }
    text = format_plain_secret_env_yaml(",".join(values) + ",", values)
    assert text.count("\n") == len(values)
    assert yaml.safe_load(text) == values


def test_format_plain_secret_env_yaml_skips_blank_keys():
    assert format_plain_secret_env_yaml(", ,", {"GEMINI_API_KEY": "x"}) == ""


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
    assert "message.startswith('ERROR:')" in text
    assert "sys.exit(1)" in text
    assert "env_names_to_clear_before_deploy" in text
    assert "PLAIN_SECRET_FALLBACK" in text
    assert "format_plain_secret_env_yaml" in text
    assert "allow_secret" not in text
    assert "--remove-secrets" in text
    assert "--remove-env-vars" in text


def test_dockerignore_excludes_portfolio_and_env():
    text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert "bigas.portfolio*.yaml" in text
    assert "!bigas.portfolio.example.yaml" in text
    assert ".env*" in text
    assert "!env.example" in text
    assert "!data/social_post_catalogs/" in text
    assert "!data/social_post_catalogs/**" in text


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