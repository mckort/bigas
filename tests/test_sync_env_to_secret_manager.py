"""Exit status of scripts/sync_env_to_secret_manager.py. gcloud is a fake on PATH."""
from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "sync_env_to_secret_manager.py"

_PROFILE = """\
GOOGLE_PROJECT_ID=acme
GOOGLE_SERVICE_ACCOUNT_EMAIL=bigas-runner@acme.iam.gserviceaccount.com
GEMINI_API_KEY=secret-value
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
    proc = _run(tmp_path, "import sys\nsys.exit(0)\n")
    assert proc.returncode == 0, proc.stderr
    assert "OK GEMINI_API_KEY" in proc.stdout
    assert "IAM OK GEMINI_API_KEY" in proc.stdout
    assert "Done." in proc.stdout


def test_sync_exits_nonzero_when_secret_version_fails(tmp_path):
    proc = _run(
        tmp_path,
        "import sys\n"
        "args = sys.argv[1:]\n"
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
