"""Packaging checks for the production Docker image."""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = REPO_ROOT / "Dockerfile"

# Runtime stage (final FROM) must copy plugins/ into the app working directory.
_PLUGINS_COPY = re.compile(
    r"^COPY\s+--chown=bigas:bigas\s+plugins/\s+\./plugins/\s*$",
    re.MULTILINE,
)


def test_dockerfile_runtime_stage_copies_plugins():
    text = DOCKERFILE.read_text(encoding="utf-8")
    final_stage = re.split(r"(?m)^FROM\b", text)[-1]
    assert _PLUGINS_COPY.search(final_stage), (
        "Dockerfile runtime stage must include "
        "COPY --chown=bigas:bigas plugins/ ./plugins/"
    )
