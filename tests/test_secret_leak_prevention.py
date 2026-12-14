"""Regression: deploy and automation scripts must not slice or prefix-print secrets."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

# Bash: ${SOME_SECRET_KEY:0:20} or ${VAR:0} on secret-named vars
BASH_SECRET_SUBSTRING = re.compile(
    r"\$\{[A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|CREDENTIALS)[^}]*:[0-9]",
    re.IGNORECASE,
)

# Python: secret-named identifier followed by prefix slice [:N] or [start:N]
PYTHON_SECRET_SLICE = re.compile(
    r"\b[A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|CREDENTIALS)\b[^\n#]*\[\s*\d*\s*:\s*\d+\s*\]",
    re.IGNORECASE,
)


def _paths_to_scan() -> list[Path]:
    paths: list[Path] = [REPO_ROOT / "deploy.sh"]
    scripts = REPO_ROOT / "scripts"
    if scripts.is_dir():
        paths.extend(sorted(scripts.glob("*.sh")))
        paths.extend(sorted(scripts.glob("*.py")))
    workflows = REPO_ROOT / ".github" / "workflows"
    if workflows.is_dir():
        paths.extend(sorted(workflows.glob("*.yml")))
        paths.extend(sorted(workflows.glob("*.yaml")))
    for name in ("Dockerfile", "docker-compose.yml", "docker-compose.prod.yml"):
        p = REPO_ROOT / name
        if p.is_file():
            paths.append(p)
    return paths


def _collect_violations(pattern: re.Pattern[str], paths: list[Path]) -> list[str]:
    hits: list[str] = []
    for path in paths:
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(REPO_ROOT)
        for lineno, line in enumerate(text.splitlines(), start=1):
            if pattern.search(line):
                hits.append(f"{rel}:{lineno}:{line.strip()}")
    return hits


def test_deploy_sh_no_secret_substring_expansion():
    text = (REPO_ROOT / "deploy.sh").read_text(encoding="utf-8")
    assert "OPENAI_API_KEY:0:20" not in text
    hits = _collect_violations(BASH_SECRET_SUBSTRING, [REPO_ROOT / "deploy.sh"])
    assert not hits, "deploy.sh must not use bash substring expansion on secrets:\n" + "\n".join(
        hits
    )


def test_deploy_sh_reports_openai_key_presence_only():
    text = (REPO_ROOT / "deploy.sh").read_text(encoding="utf-8")
    assert "OpenAI API Key: set" in text
    assert "OpenAI API Key: not set" in text
    assert "${OPENAI_API_KEY:0:" not in text


@pytest.mark.parametrize("path", _paths_to_scan(), ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_automation_scripts_no_secret_substring_leaks(path: Path):
    text = path.read_text(encoding="utf-8")
    rel = path.relative_to(REPO_ROOT)
    bash_hits = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if BASH_SECRET_SUBSTRING.search(line):
            bash_hits.append(f"{rel}:{lineno}:{line.strip()}")
    assert not bash_hits, f"Bash secret substring in {rel}:\n" + "\n".join(bash_hits)

    if path.suffix == ".py":
        py_hits = []
        for lineno, line in enumerate(text.splitlines(), start=1):
            if PYTHON_SECRET_SLICE.search(line):
                py_hits.append(f"{rel}:{lineno}:{line.strip()}")
        assert not py_hits, f"Python secret slice in {rel}:\n" + "\n".join(py_hits)
