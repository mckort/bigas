"""Regression checks for GitHub Actions workflow YAML."""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"

_SECRETS_IN_IF = re.compile(r"^\s*(?:-\s+)?if:.*secrets\.", re.IGNORECASE)


def test_workflow_if_conditions_do_not_reference_secrets_context():
    violations: list[str] = []
    for path in sorted(WORKFLOWS_DIR.glob("*.yml")) + sorted(
        WORKFLOWS_DIR.glob("*.yaml")
    ):
        for lineno, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if _SECRETS_IN_IF.search(line):
                violations.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {line.strip()}")
    assert not violations, (
        "GitHub Actions disallows secrets context in step/job if: conditions:\n"
        + "\n".join(violations)
    )