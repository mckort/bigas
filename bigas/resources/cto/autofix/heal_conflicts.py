"""Find open PRs that conflict with a base branch after that base advances."""
from __future__ import annotations

import logging
import time
from typing import Any, Optional

from bigas.resources.cto.autofix.heuristics import pr_has_merge_conflicts
from bigas.resources.cto.pr_review.github_client import (
    GitHubPRCommentClient,
    GitHubPRCommentError,
)

logger = logging.getLogger(__name__)

# GitHub often returns mergeable=null until it finishes computing.
_MERGEABLE_RETRIES = 4
_MERGEABLE_SLEEP_SECONDS = 1.5


class HealConflictsError(RuntimeError):
    pass


def _pr_number(pr: dict[str, Any]) -> Optional[int]:
    raw = pr.get("number")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _refresh_until_mergeable_known(
    gh: GitHubPRCommentClient,
    owner: str,
    repo: str,
    pr_number: int,
    *,
    initial: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    # List-PR payloads omit mergeable. Treating them as populated sleeps 1.5s
    # before the first GET. Keep initial only when merge status is already set.
    pr = (
        initial
        if isinstance(initial, dict) and initial.get("mergeable") is not None
        else {}
    )
    for attempt in range(_MERGEABLE_RETRIES):
        if not pr:
            pr = gh.get_pull_request(owner, repo, pr_number)
        mergeable = pr.get("mergeable")
        state = (pr.get("mergeable_state") or pr.get("mergeStateStatus") or "").strip()
        if mergeable is not None or state.lower() in {"dirty", "conflicting", "clean"}:
            return pr
        if attempt + 1 >= _MERGEABLE_RETRIES:
            break
        time.sleep(_MERGEABLE_SLEEP_SECONDS)
        pr = gh.get_pull_request(owner, repo, pr_number)
    return pr if isinstance(pr, dict) else {}


def list_conflicted_open_prs(
    *,
    repo: str,
    base_branch: str,
    github_token: str,
    exclude_pr_numbers: Optional[list[int]] = None,
) -> dict[str, Any]:
    """
    Return open, non-draft PRs targeting ``base_branch`` that GitHub reports as
    merge-conflicted.

    Does not launch autofix — callers (Actions) run the existing autofix loop
    per returned PR so re-review and auto-merge stay identical across projects.
    """
    repo_s = (repo or "").strip()
    base = (base_branch or "").strip()
    if "/" not in repo_s or not base:
        raise HealConflictsError("repo (owner/repo) and base_branch are required")
    owner, _, name = repo_s.partition("/")
    owner, name = owner.strip(), name.strip()
    if not owner or not name:
        raise HealConflictsError("repo must be owner/repo")

    exclude = {
        int(n)
        for n in (exclude_pr_numbers or [])
        if n is not None
    }
    try:
        gh = GitHubPRCommentClient(token=github_token)
        opens = gh.list_open_pull_requests(owner, name, base=base)
    except (GitHubPRCommentError, ValueError) as e:
        raise HealConflictsError(str(e)) from e

    conflicted: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for row in opens:
        number = _pr_number(row)
        if number is None:
            continue
        if number in exclude:
            skipped.append({"pr_number": number, "reason": "excluded"})
            continue
        if bool(row.get("draft")):
            skipped.append({"pr_number": number, "reason": "draft"})
            continue
        try:
            detailed = _refresh_until_mergeable_known(
                gh, owner, name, number, initial=row
            )
        except GitHubPRCommentError as e:
            logger.warning(
                "Could not refresh PR %s/%s#%s for conflict heal: %s",
                owner,
                name,
                number,
                e,
            )
            skipped.append({"pr_number": number, "reason": "refresh_failed"})
            continue
        if detailed.get("merged") or (detailed.get("state") or "").lower() == "closed":
            skipped.append({"pr_number": number, "reason": "closed_or_merged"})
            continue
        if not pr_has_merge_conflicts(detailed):
            skipped.append({"pr_number": number, "reason": "not_conflicted"})
            continue
        title = (detailed.get("title") or row.get("title") or "").strip()
        html_url = (
            detailed.get("html_url")
            or row.get("html_url")
            or f"https://github.com/{repo_s}/pull/{number}"
        )
        conflicted.append(
            {
                "pr_number": number,
                "pr_url": html_url,
                "title": title,
                "head_ref": ((detailed.get("head") or {}).get("ref") or ""),
                "mergeable_state": (
                    detailed.get("mergeable_state")
                    or detailed.get("mergeStateStatus")
                    or ""
                ),
            }
        )

    return {
        "repo": repo_s,
        "base_branch": base,
        "conflicted": conflicted,
        "conflicted_count": len(conflicted),
        "skipped": skipped,
        "open_scanned": len(opens),
    }
