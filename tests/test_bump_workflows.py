"""Workflow SHA bump CLI."""

from __future__ import annotations

import importlib.util
from pathlib import Path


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

    def fake_branch(repo, env=None):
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
    monkeypatch.setattr(bump, "_default_branch", lambda repo, env=None: "main")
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


def test_check_targets_head_not_stale_env_pin(monkeypatch, capsys):
    bump = _load_bump()
    head = "a" * 40
    stale = "b" * 40
    monkeypatch.setenv("BIGAS_WORKFLOW_SOURCE", f"you/bigas@{stale}")
    monkeypatch.setattr(bump, "get_current_commit_sha", lambda *a, **k: head)
    monkeypatch.setattr(bump, "connected_product_repos", lambda env: ["acme/shop"])
    monkeypatch.setattr(bump, "_default_branch", lambda repo, env=None: "main")
    monkeypatch.setattr(
        bump,
        "_fetch_caller",
        lambda repo, ref: (
            f"jobs:\n  bigas:\n    uses: you/bigas/.github/workflows/pr-review.yml@{stale}\n"
        ),
    )

    assert bump.main(["--check", "--env-file", "/dev/null"]) == 1
    out = capsys.readouterr().out
    assert f"you/bigas@{head}" in out


def test_check_does_not_skip_when_slug_differs(monkeypatch):
    bump = _load_bump()
    sha = "c" * 40
    monkeypatch.setenv("BIGAS_WORKFLOW_SOURCE", f"you/bigas@{sha}")
    monkeypatch.setattr(bump, "get_current_commit_sha", lambda *a, **k: sha)
    monkeypatch.setattr(bump, "connected_product_repos", lambda env: ["acme/shop"])
    monkeypatch.setattr(bump, "_default_branch", lambda repo, env=None: "main")
    monkeypatch.setattr(
        bump,
        "_fetch_caller",
        lambda repo, ref: (
            f"jobs:\n  bigas:\n    uses: other/bigas/.github/workflows/pr-review.yml@{sha}\n"
        ),
    )

    assert bump.main(["--check", "--env-file", "/dev/null"]) == 1


def test_apply_exits_one_when_pr_fails(monkeypatch, tmp_path):
    bump = _load_bump()
    sha = "d" * 40
    env_file = tmp_path / ".env"
    env_file.write_text(f"BIGAS_WORKFLOW_SOURCE=you/bigas@{sha}\n", encoding="utf-8")
    monkeypatch.setattr(bump, "get_current_commit_sha", lambda *a, **k: sha)
    monkeypatch.setattr(bump, "connected_product_repos", lambda env: ["acme/shop"])
    monkeypatch.setattr(bump, "_default_branch", lambda repo, env=None: "main")
    monkeypatch.setattr(
        bump,
        "_fetch_caller",
        lambda repo, ref: (
            "jobs:\n  bigas:\n    uses: you/bigas/.github/workflows/pr-review.yml@"
            + ("e" * 40)
            + "\n"
        ),
    )
    monkeypatch.setattr(bump, "_open_bump_pr", lambda *a, **k: None)
    monkeypatch.setattr(bump.shutil, "which", lambda name: "/usr/bin/gh")

    assert bump.main(["--apply", "--env-file", str(env_file)]) == 1


def test_apply_updates_env_pin_to_head(monkeypatch, tmp_path):
    bump = _load_bump()
    head = "f" * 40
    stale = "a" * 40
    env_file = tmp_path / ".env"
    env_file.write_text(f"BIGAS_WORKFLOW_SOURCE=you/bigas@{stale}\n", encoding="utf-8")
    monkeypatch.setattr(bump, "get_current_commit_sha", lambda *a, **k: head)
    monkeypatch.setattr(bump, "connected_product_repos", lambda env: [])

    assert bump.main(["--apply", "--env-file", str(env_file)]) == 0
    assert f"BIGAS_WORKFLOW_SOURCE=you/bigas@{head}" in env_file.read_text(encoding="utf-8")


def test_empty_dotenv_value_does_not_mask_environ(monkeypatch, tmp_path, capsys):
    bump = _load_bump()
    sha = "1" * 40
    env_file = tmp_path / ".env"
    env_file.write_text("BIGAS_WORKFLOW_SOURCE=\n", encoding="utf-8")
    monkeypatch.setenv("BIGAS_WORKFLOW_SOURCE", f"you/bigas@{sha}")
    monkeypatch.setattr(bump, "get_current_commit_sha", lambda *a, **k: "")
    monkeypatch.setattr("bigas.git_utils.get_current_commit_sha", lambda *a, **k: "")
    monkeypatch.setattr("bigas.git_utils.get_git_origin_url", lambda *a, **k: "")
    monkeypatch.setattr(bump, "connected_product_repos", lambda env: [])

    assert bump.main(["--check", "--env-file", str(env_file)]) == 0
    assert f"you/bigas@{sha}" in capsys.readouterr().out


def test_invalid_sha_exits_cleanly(monkeypatch):
    bump = _load_bump()
    monkeypatch.setenv("BIGAS_WORKFLOW_SOURCE", "you/bigas@" + ("a" * 40))
    try:
        bump.main(["--check", "--sha", "nope", "--env-file", "/dev/null"])
    except SystemExit as exc:
        assert "40" in str(exc)
        return
    raise AssertionError("expected SystemExit")


def test_unresolved_source_exits_cleanly(monkeypatch, tmp_path):
    bump = _load_bump()
    monkeypatch.delenv("BIGAS_WORKFLOW_SOURCE", raising=False)
    monkeypatch.delenv("DEPLOY_GIT_SHA", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("OTHER=1\n", encoding="utf-8")
    monkeypatch.setattr(bump, "get_current_commit_sha", lambda *a, **k: "")
    monkeypatch.setattr("bigas.git_utils.get_current_commit_sha", lambda *a, **k: "")
    monkeypatch.setattr("bigas.git_utils.get_git_origin_url", lambda *a, **k: "")
    try:
        bump.main(["--check", "--env-file", str(env_file)])
    except SystemExit as exc:
        text = str(exc).lower()
        assert "workflow source" in text or "cannot resolve" in text
        return
    raise AssertionError("expected SystemExit")


def test_default_branch_prefers_repo_base_branch_map(monkeypatch):
    bump = _load_bump()
    called = []

    def fake_gh(args, payload=None, check=False):
        called.append(list(args))
        return {"default_branch": "main"}

    monkeypatch.setattr(bump, "gh_json", fake_gh)
    env = {"BIGAS_JIRA_REPO_BASE_BRANCH_MAP": "acme/shop:develop,other/repo:master"}
    assert bump._default_branch("acme/shop", env) == "develop"
    assert called == []
    assert bump._default_branch("missing/repo", env) == "main"
    assert called