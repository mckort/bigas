"""Git remote parsing and workflow source resolution."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from bigas.git_utils import (
    WorkflowSourceError,
    format_workflow_source,
    get_current_commit_sha,
    get_git_origin_url,
    is_commit_sha,
    is_mutable_workflow_ref,
    parse_github_remote,
    parse_pr_review_uses,
    resolve_workflow_source,
    split_workflow_source,
    workflow_source_for_config,
)


@pytest.mark.parametrize(
    "url, owner, repo",
    [
        ("https://github.com/acme/bigas.git", "acme", "bigas"),
        ("https://github.com/acme/bigas", "acme", "bigas"),
        ("git@github.com:acme/bigas.git", "acme", "bigas"),
        ("ssh://git@github.com/acme/shop.git", "acme", "shop"),
    ],
)
def test_parse_github_remote(url, owner, repo):
    assert parse_github_remote(url) == (owner, repo)


def test_parse_github_remote_rejects_non_github():
    with pytest.raises(ValueError):
        parse_github_remote("git@gitlab.com:acme/bigas.git")


def test_workflow_ref_helpers():
    sha = "a" * 40
    assert is_commit_sha(sha)
    assert not is_mutable_workflow_ref(sha)
    assert is_mutable_workflow_ref("main")


def test_parse_pr_review_uses():
    yaml = "jobs:\n  bigas:\n    uses: acme/bigas/.github/workflows/pr-review.yml@deadbeef\n"
    assert parse_pr_review_uses(yaml) == ("acme/bigas", "deadbeef")


def test_parse_pr_review_uses_skips_comments_and_quotes():
    sha = "ab" * 20
    yaml = (
        f"# uses: other/bigas/.github/workflows/pr-review.yml@{'c' * 40}\n"
        "jobs:\n  bigas:\n"
        f'    uses: "acme/bigas/.github/workflows/pr-review.yml@{sha}"\n'
    )
    assert parse_pr_review_uses(yaml) == ("acme/bigas", sha)


def test_format_workflow_source_requires_sha():
    with pytest.raises(WorkflowSourceError):
        format_workflow_source("acme/bigas", "main")


def test_resolve_workflow_source_from_env(monkeypatch):
    sha = "b" * 40
    monkeypatch.setenv("BIGAS_WORKFLOW_SOURCE", f"you/bigas@{sha}")
    assert resolve_workflow_source() == f"you/bigas@{sha}"


def test_resolve_mutable_ref_prefers_deploy_sha(monkeypatch):
    sha = "a" * 40
    monkeypatch.delenv("BIGAS_WORKFLOW_SOURCE", raising=False)
    env = {"BIGAS_WORKFLOW_SOURCE": "you/bigas@main", "DEPLOY_GIT_SHA": sha}
    assert resolve_workflow_source(env=env, allow_mutable_ref=True) == f"you/bigas@{sha}"


def test_resolve_workflow_source_rejects_main_without_deploy_sha(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("BIGAS_WORKFLOW_SOURCE", raising=False)
    monkeypatch.delenv("DEPLOY_GIT_SHA", raising=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(WorkflowSourceError):
        resolve_workflow_source(env={"BIGAS_WORKFLOW_SOURCE": "you/bigas@main"})


def test_resolve_workflow_source_git_clone(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("BIGAS_WORKFLOW_SOURCE", raising=False)
    repo = tmp_path / "bigas"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "t@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "t"],
        check=True,
        capture_output=True,
    )
    (repo / "README.md").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/acme/bigas.git"],
        check=True,
        capture_output=True,
    )
    sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    resolved = resolve_workflow_source(repo_dir=repo, env=os.environ)
    assert resolved == f"acme/bigas@{sha}"


def test_split_workflow_source_full_path():
    repo, ref = split_workflow_source(
        "acme/bigas/.github/workflows/pr-review.yml@abc"
    )
    assert repo == "acme/bigas"
    assert ref == "abc"


def test_git_helpers_tolerate_missing_git_binary(monkeypatch, tmp_path: Path):
    def _raise_missing_git(*_args, **_kwargs):
        raise FileNotFoundError(2, "No such file or directory", "git")

    monkeypatch.setattr(subprocess, "run", _raise_missing_git)
    monkeypatch.delenv("BIGAS_WORKFLOW_SOURCE", raising=False)
    monkeypatch.delenv("DEPLOY_GIT_SHA", raising=False)

    assert get_git_origin_url(tmp_path) == ""
    assert get_current_commit_sha(tmp_path) == ""
    assert workflow_source_for_config({}, repo_dir=tmp_path) == ""

    with pytest.raises(WorkflowSourceError):
        resolve_workflow_source(repo_dir=tmp_path, env={})