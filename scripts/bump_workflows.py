#!/usr/bin/env python3
"""Bump pinned Bigas reusable-workflow SHAs in connected product repos.

Reads connected repos from BIGAS_JIRA_PROJECT_REPO_MAP and BIGAS_DEPLOY_REPO_MAP,
compares each product repo's pr-review.yml pin to the target SHA, and opens a PR
when they differ.

    python scripts/bump_workflows.py --check
    python scripts/bump_workflows.py --dry-run
    python scripts/bump_workflows.py --apply
    python scripts/bump_workflows.py --repo acme/shop --apply
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bigas.git_utils import (  # noqa: E402
    WorkflowSourceError,
    connected_product_repos,
    format_workflow_source,
    parse_pr_review_uses,
    resolve_workflow_source,
    split_workflow_source,
)
from bigas.setup_repo import caller_workflow, read_env_file  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
import connect_repo  # noqa: E402

gh_json = connect_repo.gh_json
CALLER_TEMPLATE = ROOT / "docs" / "pr-review.caller.yml"
PR_REVIEW_PATH = ".github/workflows/pr-review.yml"


def _target_source(env: dict, sha_override: str) -> tuple[str, str, str]:
    """Return (owner_repo, sha, full source owner/repo@sha)."""
    if sha_override:
        base = (env.get("BIGAS_WORKFLOW_SOURCE") or "").strip()
        repo, _ = split_workflow_source(base)
        if not repo:
            try:
                repo, _ = split_workflow_source(resolve_workflow_source(repo_dir=ROOT, env=env))
            except WorkflowSourceError as exc:
                raise SystemExit(f"✗ {exc}") from exc
        full = format_workflow_source(repo, sha_override)
        _, sha = split_workflow_source(full)
        return repo, sha, full
    full = resolve_workflow_source(repo_dir=ROOT, env=env)
    repo, sha = split_workflow_source(full)
    return repo, sha, full


def _fetch_caller(repo: str, ref: str) -> Optional[str]:
    payload = gh_json([f"repos/{repo}/contents/{PR_REVIEW_PATH}?ref={ref}"], check=False)
    if not isinstance(payload, dict):
        return None
    try:
        return base64.b64decode(payload.get("content") or "").decode("utf-8", "replace")
    except (ValueError, TypeError):
        return None


def _default_branch(repo: str) -> str:
    payload = gh_json([f"repos/{repo}"])
    if isinstance(payload, dict):
        return (payload.get("default_branch") or "main").strip() or "main"
    return "main"


def _branch_exists(repo: str, branch: str) -> bool:
    return gh_json([f"repos/{repo}/git/ref/heads/{branch}"], check=False) is not None


def _open_bump_pr(repo: str, base_branch: str, content: str, *, short_sha: str) -> Optional[str]:
    branch = f"bigas/bump-workflow-{short_sha}"
    base = gh_json([f"repos/{repo}/git/ref/heads/{base_branch}"])
    if not base:
        print(f"  ✗ {repo}: base branch {base_branch} not found")
        return None
    sha = base["object"]["sha"]
    if not _branch_exists(repo, branch):
        created = gh_json(
            [f"repos/{repo}/git/refs", "-X", "POST"],
            {"ref": f"refs/heads/{branch}", "sha": sha},
            check=False,
        )
        if created is None:
            print(f"  ✗ {repo}: could not create branch {branch}")
            return None
    existing = gh_json([f"repos/{repo}/contents/{PR_REVIEW_PATH}?ref={branch}"], check=False)
    body = {
        "message": f"chore(ci): bump Bigas workflow to {short_sha}",
        "content": base64.b64encode(content.encode()).decode(),
        "branch": branch,
    }
    if isinstance(existing, dict) and existing.get("sha"):
        body["sha"] = existing["sha"]
    if gh_json([f"repos/{repo}/contents/{PR_REVIEW_PATH}", "-X", "PUT"], body) is None:
        print(f"  ✗ {repo}: could not update {PR_REVIEW_PATH}")
        return None
    owner = repo.split("/")[0]
    open_prs = gh_json([f"repos/{repo}/pulls?head={owner}:{branch}&state=open"], check=False) or []
    if isinstance(open_prs, list) and open_prs and isinstance(open_prs[0], dict):
        return open_prs[0].get("html_url")
    pr = gh_json(
        [f"repos/{repo}/pulls", "-X", "POST"],
        {
            "title": f"chore(ci): bump Bigas workflow to {short_sha}",
            "head": branch,
            "base": base_branch,
            "body": (
                "Updates the pinned reusable workflow commit for Bigas PR review.\n\n"
                f"New pin: `{short_sha}`\n\n"
                "Merge after CI passes."
            ),
        },
    )
    if isinstance(pr, dict):
        return pr.get("html_url")
    return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    parser.add_argument("--repo", action="append", default=[], help="Only this owner/repo (repeatable)")
    parser.add_argument("--sha", default="", help="Target commit SHA (default: current Bigas HEAD / BIGAS_WORKFLOW_SOURCE)")
    parser.add_argument("--check", action="store_true", help="Report outdated pins and exit 1 if any")
    parser.add_argument("--dry-run", action="store_true", help="Print planned updates without calling GitHub write APIs")
    parser.add_argument("--apply", action="store_true", help="Open bump PRs for outdated repos")
    args = parser.parse_args(argv)

    if sum(1 for flag in (args.check, args.dry_run, args.apply) if flag) != 1:
        print("✗ Pass exactly one of --check, --dry-run, or --apply")
        return 2

    env_path = Path(args.env_file)
    file_env = read_env_file(env_path)
    merged = {**file_env, **{k: v for k, v in os.environ.items() if k not in file_env}}
    owner_repo, target_sha, source = _target_source(merged, args.sha.strip().lower())
    short_sha = target_sha[:12]
    template = CALLER_TEMPLATE.read_text(encoding="utf-8")
    desired_yaml = caller_workflow(template, source)

    repos = connected_product_repos(merged)
    if args.repo:
        want = {r.strip() for r in args.repo if r.strip()}
        repos = [r for r in repos if r in want]
        missing = want - set(repos)
        for repo in sorted(missing):
            print(f"✗ {repo} is not in BIGAS_JIRA_PROJECT_REPO_MAP or BIGAS_DEPLOY_REPO_MAP")
        if missing and not repos:
            return 2

    if not repos:
        print("No connected repos in env maps.")
        return 0

    if args.apply and not subprocess.which("gh"):
        print("✗ gh CLI not found (https://cli.github.com)")
        return 2

    outdated: List[str] = []
    print(f"Target pin: {source}\n")
    for repo in repos:
        base = _default_branch(repo)
        current_yaml = _fetch_caller(repo, base)
        if current_yaml is None:
            print(f"- {repo}: no {PR_REVIEW_PATH} on {base}")
            continue
        parsed = parse_pr_review_uses(current_yaml)
        current_ref = parsed[1] if parsed else ""
        if current_yaml.strip() == desired_yaml.strip() or current_ref.lower() == target_sha.lower():
            print(f"= {repo}: already pinned to {target_sha[:12]}")
            continue
        outdated.append(repo)
        print(f"! {repo}: pinned @{current_ref or '?'} → {target_sha[:12]}")
        if args.dry_run:
            continue
        if args.apply:
            url = _open_bump_pr(repo, base, desired_yaml, short_sha=short_sha)
            if url:
                print(f"  ✓ PR: {url}")
            else:
                print(f"  ✗ {repo}: could not open PR")

    if args.check and outdated:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())