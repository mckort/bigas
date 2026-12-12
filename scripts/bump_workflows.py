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
import os
import shutil
import sys
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bigas.git_utils import (  # noqa: E402
    WorkflowSourceError,
    connected_product_repos,
    format_workflow_source,
    get_current_commit_sha,
    parse_pr_review_uses,
    resolve_workflow_source,
    split_workflow_source,
)
from bigas.setup_repo import caller_workflow, read_env_file, update_env_text  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
import connect_repo  # noqa: E402

gh_json = connect_repo.gh_json
CALLER_TEMPLATE = ROOT / "docs" / "pr-review.caller.yml"
PR_REVIEW_PATH = ".github/workflows/pr-review.yml"


def _merge_env(file_env: dict, environ: dict) -> dict:
    """File values win, except an empty file value does not hide a set environment variable."""
    merged = dict(file_env)
    for key, value in environ.items():
        if key not in file_env or not str(file_env.get(key) or "").strip():
            merged[key] = value
    return merged


def _target_source(env: dict, sha_override: str) -> tuple[str, str, str]:
    """Return (owner_repo, sha, full source owner/repo@sha).

    Without ``--sha``, this clone's HEAD replaces a stale ``BIGAS_WORKFLOW_SOURCE``
    pin so ``git pull`` then bump targets the upgraded commit. The owner/repo
    stays the one recorded in the environment when it is set.
    """
    explicit = (env.get("BIGAS_WORKFLOW_SOURCE") or "").strip()
    pinned_repo, _pinned_ref = split_workflow_source(explicit)
    try:
        if sha_override:
            repo = pinned_repo
            if not repo:
                git_env = {k: v for k, v in env.items() if k != "BIGAS_WORKFLOW_SOURCE"}
                repo, _ = split_workflow_source(resolve_workflow_source(repo_dir=ROOT, env=git_env))
            full = format_workflow_source(repo, sha_override)
        else:
            head = get_current_commit_sha(ROOT)
            if head and pinned_repo:
                full = format_workflow_source(pinned_repo, head)
            elif head:
                git_env = {k: v for k, v in env.items() if k != "BIGAS_WORKFLOW_SOURCE"}
                full = resolve_workflow_source(repo_dir=ROOT, env=git_env)
            else:
                full = resolve_workflow_source(repo_dir=ROOT, env=env)
    except WorkflowSourceError as exc:
        raise SystemExit(f"✗ {exc}") from exc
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


def _default_branch(repo: str, env: Optional[dict] = None) -> str:
    """Production branch from BIGAS_JIRA_REPO_BASE_BRANCH_MAP, else GitHub's default."""
    mapped = ""
    if env:
        from bigas.core.config_utils import env_text, parse_mapping_env

        raw = env_text(env, "BIGAS_JIRA_REPO_BASE_BRANCH_MAP")
        if raw.strip():
            mapped = (
                parse_mapping_env(
                    raw,
                    module="core",
                    var_name="BIGAS_JIRA_REPO_BASE_BRANCH_MAP",
                    strict=False,
                ).get(repo)
                or ""
            ).strip()
    if mapped:
        return mapped
    payload = gh_json([f"repos/{repo}"])
    if isinstance(payload, dict):
        return (payload.get("default_branch") or "main").strip() or "main"
    return "main"


def _persist_workflow_source(env_path: Path, source: str, file_env: dict) -> None:
    """Write the resolved pin back so later connect/bump runs do not keep the old SHA."""
    current = (file_env.get("BIGAS_WORKFLOW_SOURCE") or "").strip()
    if source == current:
        return
    if env_path.exists() and not env_path.is_file():
        return
    text = env_path.read_text(encoding="utf-8") if env_path.is_file() else ""
    env_path.write_text(update_env_text(text, {"BIGAS_WORKFLOW_SOURCE": source}), encoding="utf-8")
    print(f"✓ Updated {env_path} BIGAS_WORKFLOW_SOURCE={source}")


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
    parser.add_argument(
        "--sha",
        default="",
        help="Target commit SHA (default: this clone's HEAD, otherwise BIGAS_WORKFLOW_SOURCE)",
    )
    parser.add_argument("--check", action="store_true", help="Report outdated pins and exit 1 if any")
    parser.add_argument("--dry-run", action="store_true", help="Print planned updates without calling GitHub write APIs")
    parser.add_argument("--apply", action="store_true", help="Open bump PRs for outdated repos")
    args = parser.parse_args(argv)

    if sum(1 for flag in (args.check, args.dry_run, args.apply) if flag) != 1:
        print("✗ Pass exactly one of --check, --dry-run, or --apply")
        return 2

    env_path = Path(args.env_file)
    file_env = read_env_file(env_path)
    merged = _merge_env(file_env, dict(os.environ))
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

    if args.apply and repos and not shutil.which("gh"):
        print("✗ gh CLI not found (https://cli.github.com)")
        return 2

    outdated: List[str] = []
    failed = 0
    print(f"Target pin: {source}\n")
    if not repos:
        print("No connected repos in env maps.")
    for repo in repos:
        base = _default_branch(repo, merged)
        current_yaml = _fetch_caller(repo, base)
        if current_yaml is None:
            print(f"- {repo}: no {PR_REVIEW_PATH} on {base}")
            continue
        parsed = parse_pr_review_uses(current_yaml)
        current_ref = parsed[1] if parsed else ""
        same_slug = parsed is not None and parsed[0].lower() == owner_repo.lower()
        same_sha = current_ref.lower() == target_sha.lower()
        if current_yaml.strip() == desired_yaml.strip() or (same_slug and same_sha):
            print(f"= {repo}: already pinned to {target_sha[:12]}")
            continue
        outdated.append(repo)
        print(f"! {repo}: pinned @{current_ref or '?'} → {target_sha[:12]}")
        if args.dry_run or not args.apply:
            continue
        url = _open_bump_pr(repo, base, desired_yaml, short_sha=short_sha)
        if url:
            print(f"  ✓ PR: {url}")
        else:
            print(f"  ✗ {repo}: could not open PR")
            failed += 1

    if args.apply:
        _persist_workflow_source(env_path, source, file_env)

    if args.check and outdated:
        return 1
    if args.apply and failed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())