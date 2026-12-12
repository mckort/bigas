"""Grant Cloud Run runtime access to individual Secret Manager secrets."""
from __future__ import annotations

import json
from typing import Callable, Sequence, Tuple

CommandRunner = Callable[[Sequence[str]], int]
CommandRunnerWithOutput = Callable[[Sequence[str]], Tuple[int, bytes]]


def grant_secret_accessor(
    *,
    project: str,
    secret_id: str,
    service_account_email: str,
    run: CommandRunner,
) -> int:
    return run(
        [
            "gcloud",
            "secrets",
            "add-iam-policy-binding",
            secret_id,
            f"--project={project}",
            f"--member=serviceAccount:{service_account_email}",
            "--role=roles/secretmanager.secretAccessor",
        ]
    )


def service_account_has_secret_accessor(
    *,
    project: str,
    secret_id: str,
    service_account_email: str,
    run_with_output: CommandRunnerWithOutput,
) -> bool:
    """True when *service_account_email* already has secretAccessor on *secret_id*."""
    if not service_account_email.strip():
        return False
    code, raw = run_with_output(
        [
            "gcloud",
            "secrets",
            "get-iam-policy",
            secret_id,
            f"--project={project}",
            "--format=json",
        ]
    )
    if code != 0:
        return False
    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(payload, dict):
        return False
    member = f"serviceAccount:{service_account_email.strip()}"
    for binding in payload.get("bindings") or []:
        if binding.get("role") != "roles/secretmanager.secretAccessor":
            continue
        members = binding.get("members") or []
        if member in members:
            return True
    return False


def ensure_secret_accessor(
    *,
    project: str,
    secret_id: str,
    service_account_email: str,
    run: CommandRunner,
    run_with_output: CommandRunnerWithOutput,
) -> int:
    if service_account_has_secret_accessor(
        project=project,
        secret_id=secret_id,
        service_account_email=service_account_email,
        run_with_output=run_with_output,
    ):
        return 0
    return grant_secret_accessor(
        project=project,
        secret_id=secret_id,
        service_account_email=service_account_email,
        run=run,
    )