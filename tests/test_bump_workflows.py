"""Workflow SHA bump CLI."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


def _load_bump():
    path = Path(__file__).resolve().parents[1] / "scripts" / "bump_workflows.py"
    spec = importlib.util.spec_from_file_location("bump_workflows", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_check_exits_one_when_pin_outdated(monkeypatch):
    bump = _load_bump()
    target_sha = "c" * 40
    monkeypatch.setenv("BIGAS_WORKFLOW_SOURCE", f"you/bigas@{target_sha}")

    def fake_repos(env):
        return ["acme/shop"]

    def fake_branch(repo):
        return "main"

    def fake_fetch(repo, ref):
        body = (
            "jobs:\n  bigas:\n"
            f"    uses: you/bigas/.github/workflows/pr-review.yml@{'d' * 40}\n"
        )
        return body

    monkeypatch.setattr(bump, "connected_product_repos", fake_repos)
    monkeypatch.setattr(bump, "_default_branch", fake_branch)
    monkeypatch.setattr(bump, "_fetch_caller", fake_fetch)

    assert bump.main(["--check", "--env-file", "/dev/null"]) == 1


def test_dry_run_does_not_open_pr(monkeypatch):
    bump = _load_bump()
    target_sha = "e" * 40
    monkeypatch.setenv("BIGAS_WORKFLOW_SOURCE", f"you/bigas@{target_sha}")
    opened = []

    monkeypatch.setattr(bump, "connected_product_repos", lambda env: ["acme/shop"])
    monkeypatch.setattr(bump, "_default_branch", lambda repo: "main")
    monkeypatch.setattr(
        bump,
        "_fetch_caller",
        lambda repo, ref: (
            f"jobs:\n  bigas:\n    uses: you/bigas/.github/workflows/pr-review.yml@{'f' * 40}\n"
        ),
    )
    monkeypatch.setattr(bump, "_open_bump_pr", lambda *a, **k: opened.append(1) or "url")

    assert bump.main(["--dry-run", "--env-file", "/dev/null"]) == 0
    assert opened == []


def test_open_bump_pr_payload_uses_expected_branch(monkeypatch):
    bump = _load_bump()
    calls = []

    def fake_gh(args, payload=None, check=False):
        calls.append((list(args), payload))
        if args[-1].startswith("repos/acme/shop/git/ref/heads/main"):
            return {"object": {"sha": "base-sha"}}
        if args[0] == "repos/acme/shop/git/refs" and payload:
            return {}
        if args[0] == "repos/acme/shop/contents/.github/workflows/pr-review.yml" and payload:
            return {"sha": "file-sha"}
        if args[0] == "repos/acme/shop/pulls" and payload:
            return {"html_url": "https://github.com/acme/shop/pull/1"}
        return None

    monkeypatch.setattr(bump, "gh_json", fake_gh)
    monkeypatch.setattr(bump, "_branch_exists", lambda repo, branch: False)
    url = bump._open_bump_pr("acme/shop", "main", "yaml: true\n", short_sha="abc123")
    assert url == "https://github.com/acme/shop/pull/1"
    pr_call = [c for c in calls if c[0][0] == "repos/acme/shop/pulls"]
    assert pr_call
    assert pr_call[0][1]["head"] == "bigas/bump-workflow-abc123"