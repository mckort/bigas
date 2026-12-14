"""Cloud Run secret mounting helpers (Fas 3: --set-secrets, not plain env)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Sequence, Set, Tuple

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS = _REPO_ROOT / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import gen_env  # noqa: E402

from bigas.secret_manager_iam import ensure_secret_accessor  # noqa: E402

CLOUD_RUN_SERVICE = "mcp-marketing"
CLOUD_RUN_REGION = "europe-north1"

PORTFOLIO_SECRET_ID = "BIGAS_PORTFOLIO_CONFIG"
PORTFOLIO_EMPTY_WARNING = (
    "WARNING: Neither bigas.portfolio.yaml nor BIGAS_PORTFOLIO_CONFIG secret found. "
    "Portfolio will be empty and non-BIG projects will not resolve."
)
PORTFOLIO_SYNC_FAILED_WARNING = (
    "ERROR: Failed to sync the portfolio file to Secret Manager "
    "(BIGAS_PORTFOLIO_CONFIG). Refusing to deploy with a stale or missing portfolio config."
)

_SYNC_STATUS_MESSAGES = {
    "created": "🔐 Synced portfolio file → Secret Manager (created BIGAS_PORTFOLIO_CONFIG)",
    "updated": "🔐 Synced portfolio file → Secret Manager (new secret version)",
    "unchanged": "🔐 Portfolio secret BIGAS_PORTFOLIO_CONFIG is up to date",
}

CommandRunner = Callable[[Sequence[str]], int]
CommandRunnerWithOutput = Callable[[Sequence[str]], Tuple[int, bytes]]


def secret_env_names() -> List[str]:
    return gen_env.secret_manager_secret_names()


def plain_secret_env_violations(
    container_env: Sequence[Mapping[str, Any]] | None,
    secret_names: Iterable[str] | None = None,
) -> List[str]:
    """Names that are configured as plain ``value`` instead of Secret Manager refs."""
    if secret_names is None:
        secret_names = secret_env_names()
    allowed = set(secret_names)
    bad: List[str] = []
    for item in container_env or ():
        name = (item.get("name") or "").strip()
        if name not in allowed:
            continue
        if item.get("valueFrom"):
            continue
        if "value" in item:
            bad.append(name)
    return sorted(bad)


def container_env_from_service_describe(payload: Mapping[str, Any]) -> List[Dict[str, Any]]:
    try:
        containers = payload["spec"]["template"]["spec"]["containers"]
        container = containers[0]
        if not isinstance(container, Mapping):
            return []
        env_list = container.get("env") or []
    except (KeyError, IndexError, TypeError, AttributeError):
        return []
    return list(env_list)


def build_set_secrets_pairs(
    env: Mapping[str, str],
    secret_names: Iterable[str] | None = None,
    *,
    force_mount_names: Iterable[str] | None = None,
) -> List[str]:
    """Return ``NAME=NAME:latest`` for secrets with values in *env* or forced mounts."""
    if secret_names is None:
        secret_names = secret_env_names()
    force = set(force_mount_names or ())
    pairs: List[str] = []
    for name in secret_names:
        val = (env.get(name) or "").strip()
        if val or name in force:
            pairs.append(f"{name}={name}:latest")
    return pairs


def filter_plain_env_yaml_line_keys(
    lines: Iterable[str],
    secret_names: Set[str] | None = None,
) -> List[str]:
    """Drop YAML ``KEY: ...`` lines whose keys are Cloud Run secrets."""
    if secret_names is None:
        secret_names = set(secret_env_names())
    secrets = secret_names
    kept: List[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            kept.append(line)
            continue
        key = stripped.split(":", 1)[0].strip()
        if key in secrets:
            continue
        kept.append(line)
    return kept


def _default_run(cmd: Sequence[str]) -> int:
    return subprocess.run(cmd, capture_output=True).returncode


def _default_run_bytes(cmd: Sequence[str]) -> Tuple[int, bytes]:
    proc = subprocess.run(cmd, capture_output=True)
    return proc.returncode, proc.stdout


def _describe_latest_version_state(cmd: Sequence[str]) -> Tuple[int, bytes]:
    """Return ``(exit_code, state_or_error)`` for ``gcloud secrets versions describe``.

    On failure the payload is gcloud's stderr (or stdout), so callers can
    surface the real error instead of treating a failed describe as "skip".
    """
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        return proc.returncode, proc.stderr or proc.stdout
    return 0, proc.stdout


def missing_enabled_secret_versions(
    pairs: Sequence[str],
    *,
    project: str,
    run_bytes: CommandRunnerWithOutput | None = None,
) -> List[str]:
    """ERROR lines for ``--set-secrets`` pairs whose latest version is not ENABLED.

    A non-zero gcloud exit (auth, network, missing secret, or no versions) is a
    failure. Callers must not deploy when this list is non-empty.
    """
    runner = run_bytes or _describe_latest_version_state
    project_id = (project or "").strip()
    names: List[str] = []
    for pair in pairs:
        name = pair.split("=", 1)[0].strip()
        if name:
            names.append(name)
    if not names:
        return []
    if not project_id:
        return [
            "ERROR: GOOGLE_PROJECT_ID is empty; cannot verify Secret Manager versions before deploy."
        ]

    errors: List[str] = []
    for name in names:
        code, payload = runner(
            [
                "gcloud",
                "secrets",
                "versions",
                "describe",
                "latest",
                f"--secret={name}",
                f"--project={project_id}",
                "--format=value(state)",
            ]
        )
        text = (payload or b"").decode("utf-8", errors="replace").strip()
        if code == 0 and text.upper() == "ENABLED":
            continue
        if code != 0:
            detail = text.splitlines()[-1][:300] if text else f"gcloud exit {code}"
        else:
            detail = f"state={text or 'empty'}"
        errors.append(
            f"ERROR: Secret {name} has no ENABLED latest version ({detail}). "
            "Refusing to deploy without it. "
            "Add an enabled version with python scripts/sync_env_to_secret_manager.py and retry."
        )
    return errors


def secret_latest_payload(
    *,
    project: str,
    secret_id: str,
    run_bytes: CommandRunnerWithOutput | None = None,
) -> bytes | None:
    """Latest secret bytes, or None when the secret is missing or inaccessible."""
    runner = run_bytes or _default_run_bytes
    code, payload = runner(
        [
            "gcloud",
            "secrets",
            "versions",
            "access",
            "latest",
            f"--secret={secret_id}",
            f"--project={project}",
        ]
    )
    if code != 0:
        return None
    return payload


def portfolio_secret_exists(
    project: str,
    secret_id: str = PORTFOLIO_SECRET_ID,
    *,
    run_bytes: CommandRunnerWithOutput | None = None,
) -> bool:
    return secret_latest_payload(project=project, secret_id=secret_id, run_bytes=run_bytes) is not None


def _add_secret_version(
    *,
    project: str,
    secret_id: str,
    payload: bytes,
) -> bool:
    proc = subprocess.run(
        [
            "gcloud",
            "secrets",
            "versions",
            "add",
            secret_id,
            f"--project={project}",
            "--data-file=-",
        ],
        input=payload,
        capture_output=True,
    )
    return proc.returncode == 0


def sync_portfolio_file_to_secret(
    *,
    project: str,
    file_path: Path,
    service_account_email: str = "",
    secret_id: str = PORTFOLIO_SECRET_ID,
    run: CommandRunner | None = None,
    run_bytes: CommandRunnerWithOutput | None = None,
) -> str:
    """
    Upload portfolio YAML to Secret Manager when content differs from latest.

    When *service_account_email* is set, ensures that account has
    ``roles/secretmanager.secretAccessor`` even if the secret already exists.

    Returns one of: skipped_no_file, unchanged, created, updated, failed.
    ``failed`` covers read errors, version upload errors, and IAM grant errors.
    Never logs file contents.
    """
    if not file_path.is_file():
        return "skipped_no_file"

    runner = run or _default_run
    runner_bytes = run_bytes or _default_run_bytes
    try:
        content = file_path.read_bytes()
    except OSError:
        return "failed"

    latest = secret_latest_payload(project=project, secret_id=secret_id, run_bytes=runner_bytes)
    if latest is not None and latest == content:
        status = "unchanged"
    else:
        if latest is None:
            runner(
                ["gcloud", "secrets", "create", secret_id, f"--project={project}"],
            )
        if not _add_secret_version(project=project, secret_id=secret_id, payload=content):
            return "failed"
        status = "created" if latest is None else "updated"

    if service_account_email.strip():
        code = ensure_secret_accessor(
            project=project,
            secret_id=secret_id,
            service_account_email=service_account_email,
            run=runner,
            run_with_output=runner_bytes,
        )
        if code != 0:
            return "failed"
    return status


def resolve_set_secrets_pairs_for_deploy(
    env: Mapping[str, str],
    *,
    repo_root: Path | None = None,
    run: CommandRunner | None = None,
    run_bytes: CommandRunnerWithOutput | None = None,
) -> Tuple[List[str], List[str]]:
    """
    Sync portfolio file when present, then build ``--set-secrets`` pairs.

    Returns (pairs, warnings). Warnings are safe to print; they never contain secrets.
    Status lines go to stderr so ``deploy.sh`` command substitution does not
    prepend them to ``--set-secrets``. A portfolio sync failure is an ``ERROR:``
    warning; ``deploy.sh`` exits before deploying when one is present.
    """
    warnings: List[str] = []
    root = repo_root or _REPO_ROOT
    project = (env.get("GOOGLE_PROJECT_ID") or "").strip()
    file_rel = (env.get("BIGAS_PORTFOLIO_FILE") or "").strip() or "bigas.portfolio.yaml"
    file_path = Path(file_rel)
    if not file_path.is_absolute():
        file_path = root / file_path

    had_file = file_path.is_file()
    synced_ok = False
    if had_file and project:
        sa = (env.get("GOOGLE_SERVICE_ACCOUNT_EMAIL") or "").strip()
        status = sync_portfolio_file_to_secret(
            project=project,
            file_path=file_path,
            service_account_email=sa,
            run=run,
            run_bytes=run_bytes,
        )
        status_message = _SYNC_STATUS_MESSAGES.get(status)
        if status_message:
            print(status_message, file=sys.stderr)
            synced_ok = True
        elif status == "failed":
            warnings.append(PORTFOLIO_SYNC_FAILED_WARNING)

    if synced_ok:
        secret_exists = True
    else:
        secret_exists = (
            portfolio_secret_exists(project, PORTFOLIO_SECRET_ID, run_bytes=run_bytes) if project else False
        )

    if not had_file and not secret_exists:
        warnings.append(PORTFOLIO_EMPTY_WARNING)

    force: Set[str] = {PORTFOLIO_SECRET_ID} if secret_exists else set()
    pairs = build_set_secrets_pairs(env, force_mount_names=force)
    return pairs, warnings