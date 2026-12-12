#!/usr/bin/env python3
"""
One-time script: read .env from the repo root, create (if missing) each secret in
Google Secret Manager and add a version with the value. Only syncs keys that are in
SECRET_NAMES and have a non-empty value in .env. Run from repo root.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SCRIPTS_ROOT = os.path.join(REPO_ROOT, "scripts")
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
if _SCRIPTS_ROOT not in sys.path:
    sys.path.insert(0, _SCRIPTS_ROOT)

import gen_env
from bigas.cloud_run_secrets import PORTFOLIO_SECRET_ID, sync_portfolio_file_to_secret
from bigas.secret_manager_iam import grant_secret_accessor

SECRET_NAMES = gen_env.secret_manager_secret_names()
# Prefer ENV_FILE (e.g. ENV_FILE=.env.bigas-503008), else ./.env
_ENV_FILE = os.environ.get("ENV_FILE", ".env")
ENV_PATH = (
    _ENV_FILE
    if os.path.isabs(_ENV_FILE)
    else os.path.join(REPO_ROOT, _ENV_FILE)
)

def parse_env(path: str) -> dict[str, str]:
    out = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            idx = line.index("=")
            key = line[:idx].strip()
            value = line[idx + 1 :].strip()
            if value.startswith('"') and value.endswith('"'):
                value = value[1:-1].replace('\\"', '"')
            elif value.startswith("'") and value.endswith("'"):
                value = value[1:-1].replace("\\'", "'")
            out[key] = value
    return out


def main() -> None:
    if not os.path.isfile(ENV_PATH):
        print(
            f"Env file not found at {ENV_PATH}. "
            "Set ENV_FILE=.env.bigas-503008 or symlink .env, and run from repo root.",
            file=sys.stderr,
        )
        sys.exit(1)
    print(f"Reading secrets from: {ENV_PATH}")

    env = parse_env(ENV_PATH)
    project = env.get("GOOGLE_PROJECT_ID", "").strip()
    if not project:
        print("GOOGLE_PROJECT_ID not set in .env.", file=sys.stderr)
        sys.exit(1)

    sa_email = env.get("GOOGLE_SERVICE_ACCOUNT_EMAIL", "").strip()
    to_sync = [(name, env[name]) for name in SECRET_NAMES if env.get(name, "").strip()]

    print(f"Project: {project}. Will create/update {len(to_sync)} secrets from .env.")
    if not to_sync:
        print("No matching keys with values found in .env.")
    failed = False
    synced_names: list[str] = []
    for name, value in to_sync:
        # Create secret if it doesn't exist (ignore error if exists)
        subprocess.run(
            ["gcloud", "secrets", "create", name, f"--project={project}"],
            capture_output=True,
        )
        # Add version with value via stdin (avoids exposing value in argv)
        r = subprocess.run(
            ["gcloud", "secrets", "versions", "add", name, f"--project={project}", "--data-file=-"],
            input=value.encode("utf-8"),
            capture_output=True,
            text=False,
        )
        if r.returncode == 0:
            print(f"  OK {name}")
            synced_names.append(name)
        else:
            failed = True
            print(f"  FAIL {name}: {r.stderr.decode('utf-8', errors='replace').strip()}", file=sys.stderr)
    if sa_email and synced_names:
        print(f"Granting secretAccessor on {len(synced_names)} secrets to {sa_email}")

        def _run(cmd: list[str]) -> int:
            return subprocess.run(cmd, capture_output=True).returncode

        for name in synced_names:
            code = grant_secret_accessor(
                project=project,
                secret_id=name,
                service_account_email=sa_email,
                run=_run,
            )
            if code == 0:
                print(f"  IAM OK {name}")
            else:
                failed = True
                print(
                    f"  IAM FAIL {name}: could not grant secretAccessor to {sa_email}",
                    file=sys.stderr,
                )
    elif synced_names and not sa_email:
        failed = True
        print(
            "GOOGLE_SERVICE_ACCOUNT_EMAIL not set; skipped per-secret IAM bindings.",
            file=sys.stderr,
        )
    portfolio_rel = env.get("BIGAS_PORTFOLIO_FILE", "bigas.portfolio.yaml").strip() or "bigas.portfolio.yaml"
    portfolio_path = Path(portfolio_rel) if os.path.isabs(portfolio_rel) else Path(REPO_ROOT) / portfolio_rel
    if portfolio_path.is_file():
        if not sa_email:
            failed = True
            print(
                "GOOGLE_SERVICE_ACCOUNT_EMAIL not set; skipped portfolio secret IAM binding.",
                file=sys.stderr,
            )
        status = sync_portfolio_file_to_secret(
            project=project,
            file_path=portfolio_path,
            service_account_email=sa_email,
            secret_id=PORTFOLIO_SECRET_ID,
        )
        label = {
            "created": "OK (created)",
            "updated": "OK (new version)",
            "unchanged": "OK (unchanged)",
            "failed": "FAIL",
        }.get(status, status)
        print(f"  {label} {PORTFOLIO_SECRET_ID} from {portfolio_path.name}")
        if status == "failed":
            failed = True

    if failed:
        sys.exit(1)
    print("Done.")


if __name__ == "__main__":
    main()
