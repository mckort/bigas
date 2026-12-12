"""Grant Cloud Run runtime access to individual Secret Manager secrets."""
from __future__ import annotations

from typing import Callable, Sequence

CommandRunner = Callable[[Sequence[str]], int]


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