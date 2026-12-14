"""Exit status of scripts/sync_env_to_secret_manager.py. gcloud is a fake on PATH."""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import urllib.error
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "sync_env_to_secret_manager.py"

_PROFILE = """\
GOOGLE_PROJECT_ID=acme
GOOGLE_SERVICE_ACCOUNT_EMAIL=bigas-runner@acme.iam.gserviceaccount.com
GEMINI_API_KEY=secret-value
BIGAS_PORTFOLIO_FILE=/tmp/bigas-portfolio-does-not-exist.yaml
"""


def _run(tmp_path: Path, gcloud_body: str, env_text: str = _PROFILE) -> subprocess.CompletedProcess[str]:
    env_file = tmp_path / "profile.env"
    env_file.write_text(env_text, encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gcloud = bin_dir / "gcloud"
    gcloud.write_text("#!/usr/bin/env python3\n" + gcloud_body, encoding="utf-8")
    gcloud.chmod(gcloud.stat().st_mode | stat.S_IEXEC)
    env = os.environ.copy()
    env["ENV_FILE"] = str(env_file)
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )


def test_sync_exits_zero_when_upload_and_iam_succeed(tmp_path):
    # versions access fails → treat as missing → create/add
    gcloud_body = """\
import sys
args = sys.argv[1:]
if "versions" in args and "access" in args:
    sys.exit(1)
sys.exit(0)
"""
    proc = _run(tmp_path, gcloud_body)
    assert proc.returncode == 0, proc.stderr
    assert "OK (created) GEMINI_API_KEY" in proc.stdout
    assert "IAM OK GEMINI_API_KEY" in proc.stdout
    assert "Done." in proc.stdout


def test_sync_skips_unchanged_secret_payload(tmp_path):
    gcloud_body = """\
import sys
args = sys.argv[1:]
if "versions" in args and "access" in args:
    sys.stdout.buffer.write(b"secret-value")
    sys.exit(0)
if "versions" in args and "add" in args:
    sys.stderr.write("should-not-add\\n")
    sys.exit(1)
sys.exit(0)
"""
    proc = _run(tmp_path, gcloud_body)
    assert proc.returncode == 0, proc.stderr
    assert "OK (unchanged) GEMINI_API_KEY" in proc.stdout
    assert "IAM OK GEMINI_API_KEY" in proc.stdout
    assert "Done." in proc.stdout


def _load_sync_mod():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "sync_env_to_secret_manager",
        SCRIPT,
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_should_publish_blocks_cursor_key_without_cloud_agents(monkeypatch):
    sync_mod = _load_sync_mod()

    monkeypatch.setattr(
        sync_mod,
        "secret_latest_payload",
        lambda **_kwargs: b"old-agents-key",
    )
    monkeypatch.setattr(
        sync_mod,
        "cursor_key_supports_cloud_agents",
        lambda _key: (
            False,
            "Cursor Cloud Agents unavailable for this key (free plan / plan_required).",
        ),
    )
    action, err = sync_mod._should_publish_secret(
        name="CURSOR_API_KEY",
        value="free-tier-dashboard-key",
        project="acme",
    )
    assert action == "blocked"
    assert err is not None
    assert "plan_required" in err or "Cloud Agents unavailable" in err


def test_should_publish_skips_when_payload_matches(monkeypatch):
    sync_mod = _load_sync_mod()

    monkeypatch.setattr(
        sync_mod,
        "secret_latest_payload",
        lambda **_kwargs: b"same-value",
    )
    action, err = sync_mod._should_publish_secret(
        name="GEMINI_API_KEY",
        value="same-value",
        project="acme",
    )
    assert action == "unchanged"
    assert err is None


def test_should_publish_strips_cursor_key_before_compare(monkeypatch):
    sync_mod = _load_sync_mod()

    monkeypatch.setattr(
        sync_mod,
        "secret_latest_payload",
        lambda **_kwargs: b"crsr_key",
    )

    def _probe(_key):
        raise AssertionError("probe should not run when stripped payload matches")

    monkeypatch.setattr(sync_mod, "cursor_key_supports_cloud_agents", _probe)
    action, err = sync_mod._should_publish_secret(
        name="CURSOR_API_KEY",
        value="  crsr_key  ",
        project="acme",
    )
    assert action == "unchanged"
    assert err is None


def test_main_publishes_stripped_cursor_api_key(monkeypatch, tmp_path):
    sync_mod = _load_sync_mod()
    env_file = tmp_path / "profile.env"
    env_file.write_text(
        "GOOGLE_PROJECT_ID=acme\n"
        "GOOGLE_SERVICE_ACCOUNT_EMAIL=run@acme.iam.gserviceaccount.com\n"
        'CURSOR_API_KEY="  crsr_key  "\n'
        "BIGAS_PORTFOLIO_FILE=/tmp/bigas-portfolio-does-not-exist.yaml\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sync_mod, "ENV_PATH", str(env_file))
    monkeypatch.setattr(
        sync_mod,
        "secret_latest_payload",
        lambda **_kwargs: b"old-agents-key",
    )

    def _probe(key):
        assert key == "crsr_key"
        return True, "ok"

    monkeypatch.setattr(sync_mod, "cursor_key_supports_cloud_agents", _probe)
    published: list[bytes] = []

    def _run(*args, **kwargs):
        data = kwargs.get("input")
        if data is not None:
            published.append(data)
        cmd = args[0] if args else kwargs.get("args")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(sync_mod.subprocess, "run", _run)
    sync_mod.main()
    assert published == [b"crsr_key"]


def test_cursor_key_supports_cloud_agents_parses_plan_required(monkeypatch):
    sync_mod = _load_sync_mod()

    class _FakeHTTPError(urllib.error.HTTPError):
        def __init__(self):
            super().__init__(
                url="https://api.cursor.com/v1/agents",
                code=403,
                msg="Forbidden",
                hdrs=None,
                fp=None,
            )

        def read(self, amt=-1):
            # Longer than 400 bytes so a pre-parse slice cannot hide the code.
            payload = (
                b'{"error":{"code":"plan_required","message":"'
                + (b"x" * 500)
                + b'"}}'
            )
            if amt is None or amt < 0:
                return payload
            return payload[:amt]

    def _raise(_req, timeout=20):  # noqa: ARG001
        raise _FakeHTTPError()

    monkeypatch.setattr(sync_mod.urllib.request, "urlopen", _raise)
    ok, reason = sync_mod.cursor_key_supports_cloud_agents("crsr_test")
    assert ok is False
    assert "plan_required" in reason


def test_cursor_key_supports_cloud_agents_handles_http_exception(monkeypatch):
    sync_mod = _load_sync_mod()

    def _raise(_req, timeout=20):  # noqa: ARG001
        raise sync_mod.http.client.RemoteDisconnected("closed")

    monkeypatch.setattr(sync_mod.urllib.request, "urlopen", _raise)
    ok, reason = sync_mod.cursor_key_supports_cloud_agents("crsr_test")
    assert ok is False
    assert "HTTP client error" in reason


def test_sync_exits_nonzero_when_secret_version_fails(tmp_path):
    proc = _run(
        tmp_path,
        "import sys\n"
        "args = sys.argv[1:]\n"
        "if 'versions' in args and 'access' in args:\n"
        "    sys.exit(1)\n"
        "if 'versions' in args and 'add' in args:\n"
        "    sys.stderr.write('denied\\n')\n"
        "    sys.exit(1)\n"
        "sys.exit(0)\n",
    )
    assert proc.returncode != 0
    assert "FAIL GEMINI_API_KEY" in proc.stderr
    assert "Done." not in proc.stdout


def test_sync_exits_nonzero_when_iam_grant_fails(tmp_path):
    proc = _run(
        tmp_path,
        "import sys\n"
        "args = sys.argv[1:]\n"
        "if 'versions' in args and 'access' in args:\n"
        "    sys.exit(1)\n"
        "if 'add-iam-policy-binding' in sys.argv[1:]:\n"
        "    sys.exit(1)\n"
        "sys.exit(0)\n",
    )
    assert proc.returncode != 0
    assert "IAM FAIL GEMINI_API_KEY" in proc.stderr
    assert "Done." not in proc.stdout


def test_sync_exits_nonzero_when_service_account_email_is_missing(tmp_path):
    proc = _run(
        tmp_path,
        "import sys\nsys.exit(0)\n",
        env_text="GOOGLE_PROJECT_ID=acme\nGEMINI_API_KEY=secret-value\n",
    )
    assert proc.returncode != 0
    assert "GOOGLE_SERVICE_ACCOUNT_EMAIL not set" in proc.stderr
    assert "Done." not in proc.stdout


def test_sync_portfolio_only_missing_service_account_exits_nonzero(tmp_path):
    portfolio = tmp_path / "bigas.portfolio.yaml"
    portfolio.write_bytes(b"projects: []\n")
    proc = _run(
        tmp_path,
        "import sys\nsys.exit(0)\n",
        env_text=f"GOOGLE_PROJECT_ID=acme\nBIGAS_PORTFOLIO_FILE={portfolio}\n",
    )
    assert proc.returncode != 0
    assert "skipped portfolio secret IAM binding" in proc.stderr
    assert "Done." not in proc.stdout


def test_sync_portfolio_iam_failure_exits_nonzero(tmp_path):
    portfolio = tmp_path / "bigas.portfolio.yaml"
    portfolio.write_bytes(b"projects: []\n")
    gcloud_body = """\
import sys
args = sys.argv[1:]
if "versions" in args and "access" in args:
    sys.exit(1)
if "get-iam-policy" in args:
    sys.stdout.write('{"bindings":[]}')
    sys.exit(0)
if "add-iam-policy-binding" in args:
    sys.exit(1)
sys.exit(0)
"""
    proc = _run(
        tmp_path,
        gcloud_body,
        env_text=(
            "GOOGLE_PROJECT_ID=acme\n"
            "GOOGLE_SERVICE_ACCOUNT_EMAIL=run@acme.iam.gserviceaccount.com\n"
            f"BIGAS_PORTFOLIO_FILE={portfolio}\n"
        ),
    )
    assert proc.returncode != 0, proc.stderr
    assert "FAIL" in proc.stdout
    assert "OK (created)" not in proc.stdout
    assert "Done." not in proc.stdout


def test_sync_portfolio_existing_secret_still_grants_iam(tmp_path):
    portfolio = tmp_path / "bigas.portfolio.yaml"
    portfolio.write_bytes(b"projects: []\n")
    marker = tmp_path / "iam-grant"
    gcloud_body = f"""\
import sys
from pathlib import Path
args = sys.argv[1:]
if "versions" in args and "access" in args:
    sys.stdout.buffer.write(b"projects: []\\n")
    sys.exit(0)
if "get-iam-policy" in args:
    sys.stdout.write('{{"bindings":[]}}')
    sys.exit(0)
if "add-iam-policy-binding" in args:
    Path({str(marker)!r}).write_text("1", encoding="utf-8")
    sys.exit(0)
sys.exit(0)
"""
    proc = _run(
        tmp_path,
        gcloud_body,
        env_text=(
            "GOOGLE_PROJECT_ID=acme\n"
            "GOOGLE_SERVICE_ACCOUNT_EMAIL=run@acme.iam.gserviceaccount.com\n"
            f"BIGAS_PORTFOLIO_FILE={portfolio}\n"
        ),
    )
    assert proc.returncode == 0, proc.stderr
    assert "OK (unchanged)" in proc.stdout
    assert marker.is_file()
