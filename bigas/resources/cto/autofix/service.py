"""Orchestrate Cursor autofix from a Bigas PR review comment."""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any, Optional

from bigas.resources.cto.autofix.cursor_client import (
    CursorCloudAgentClient,
    CursorCloudAgentError,
)
from bigas.resources.cto.autofix.ci_status import (
    empty_ci,
    fetch_head_ci,
    format_ci_prompt_block,
)
from bigas.resources.cto.autofix.heuristics import (
    AUTOFIX_COMMIT_MARKER,
    AUTOFIX_MINOR_COMMIT_MARKER,
    autofix_cooldown_seconds,
    autofix_max_iterations,
    format_loop_protection_message,
    latest_commit_is_autofix,
    leftover_nits_are_acceptable,
    pr_has_merge_conflicts,
    review_has_blockers,
    review_is_nits_only,
    review_needs_autofix,
)
from bigas.resources.cto.usage.pricing import (
    default_autofix_escalation_model,
    default_autofix_model,
)
from bigas.resources.cto.pr_review.github_client import (
    BIGAS_REVIEW_MARKER,
    GitHubPRCommentClient,
    GitHubPRCommentError,
)

logger = logging.getLogger(__name__)


class AutofixError(RuntimeError):
    pass


def _commit_message_rule(issue_key: str = "", *, nits_only: bool = False) -> str:
    key = (issue_key or "").strip().upper()
    marker = AUTOFIX_MINOR_COMMIT_MARKER if nits_only else AUTOFIX_COMMIT_MARKER
    if key:
        return (
            f"5. Every commit message you create MUST start with `{key}: {marker}` "
            f"(ticket key first, then the exact marker). "
            f"Example: `{key}: {marker} Fix checkout fetch`."
        )
    return (
        f"5. Every commit message you create MUST include the exact marker `{marker}`. "
        "If the PR title has a ticket key (e.g. ACME-53), start the subject with that "
        f"key before the marker: `ACME-53: {marker} …`."
    )


def _issue_key_from_pr(pr: dict[str, Any]) -> str:
    from bigas.resources.product.jira_automation.final_approval import (
        extract_jira_issue_key,
    )

    return (
        extract_jira_issue_key(
            (pr.get("title") or ""),
            (pr.get("body") or ""),
            ((pr.get("head") or {}).get("ref") or ""),
        )
        or ""
    )


def _ensure_issue_key_for_autofix(
    *,
    repo: str,
    pr: dict[str, Any],
    pr_url: str,
    pr_number: int,
    github_token: str,
) -> str:
    """Return a ticket key for autofix commits, creating/retitling the PR if needed."""
    key = _issue_key_from_pr(pr)
    if key:
        return key
    from bigas.resources.product.jira_automation.final_approval import (
        ensure_board_ticket_for_pr,
    )

    ensured = ensure_board_ticket_for_pr(
        repo=repo,
        pr=pr,
        pr_url=pr_url,
        github_token=github_token,
        pr_number=pr_number,
        status="To Do",
        retitle=True,
    )
    return (ensured.get("issue_key") or "").strip()


def _build_prompt(
    *,
    repo: str,
    pr_number: int,
    pr_url: str,
    review_body: str,
    issue_key: str = "",
    nits_only: bool = False,
    merge_conflict: bool = False,
    base_branch: str = "",
    ci_block: str = "",
    ci_only: bool = False,
) -> str:
    conflict_block = ""
    if merge_conflict:
        if base_branch and base_branch.strip():
            ref = base_branch.strip()
            ref_desc = f"`{ref}`"
            fetch_target = f"`origin/{ref}`"
        else:
            ref_desc = "the base branch"
            fetch_target = "the base branch"
        conflict_block = (
            "## Merge conflicts\n"
            f"This pull request is merge-conflicted with {ref_desc}. "
            f"Fetch origin, merge or rebase {fetch_target} into this PR's head branch, "
            "resolve every conflict, and remove all conflict markers. "
            "Keep both the incoming base-branch changes and this PR's intended work.\n\n"
        )
    ci_note = ""
    if ci_block and not ci_only:
        ci_note = "\nAlso fix the failing CI checks in the section below, in this same push."
    if ci_only:
        focus = (
            "1. The review has no remaining code findings. "
            "Fix the failing CI checks in the section below."
        )
    elif nits_only:
        focus = (
            "1. This review has only Minor / non-blocking items. Fix those leftover nits "
            "so the review can become fully clean."
            + ci_note
        )
    elif merge_conflict:
        focus = (
            "1. Resolve the merge conflicts described above first so the PR becomes mergeable.\n"
            "2. Fix all Blockers and Important items called out in the review.\n"
            "3. Also fix Minor items listed in the same review when present."
            + ci_note
        )
    else:
        focus = (
            "1. Fix all Blockers and Important items called out in the review.\n"
            "2. Also fix Minor items listed in the same review — they ride along in "
            "this round when Blockers/Important already triggered autofix."
            + ci_note
        )
    return f"""You are fixing findings from an automated Bigas CTO PR review.

Repository: {repo}
Pull request: {pr_url}

{conflict_block}{ci_block}## Bigas review comment
{review_body}

## Instructions
{focus}
3. Do not invent extra polish beyond what the review lists. Do not expand scope or refactor unrelated code.
4. Push commits directly to this PR's head branch (already checked out for you).
{_commit_message_rule(issue_key, nits_only=nits_only)}
6. Do not merge the PR, do not force-push, do not rewrite history, and do not open a new PR.
7. If after inspecting the code there is nothing safe to fix, make no commits and explain why.
8. Do NOT ask for confirmation, approval, or whether to proceed. This is an unattended cloud agent — apply the fixes and push commits immediately. Do not stop after a proposal.
9. If the review claims a helper/import is wrong (e.g. deleteField vs FieldValue.delete) but the repo already provides that helper via a local wrapper imported in the same file, treat the finding as already resolved — do not churn the code just to silence the review.
10. Before you finish: run this repository's typecheck and test command. If they fail, fix them in this same push. If your fixes left unused imports, functions, helpers, files, or replaced call sites, remove that dead code after you have read the whole file and confirmed the name is unused. If typecheck or the linter reports an unused name in a file you edited, delete it. Do not leave that dead code in the branch. Do not expand into a repo-wide cleanup.
11. Do not delete an import whose call site is outside the diff. Do not restore an HTML required attribute, or any other line, that this PR removed.
12. When a Failing CI section is present, fix those checks. For an npm audit failure, run `npm audit fix` without `--force`. Do not take a breaking major upgrade to silence an advisory. Do not treat GitHub billing or spending-limit failures as code bugs, and do not weaken or skip the failing check.
"""


def select_autofix_model(
    *,
    next_round: int,
    review_body: str,
    configured_model: Optional[str] = None,
) -> str:
    """Use the configured autofix model. A later round with a Blocker uses the escalation model."""
    base = (configured_model or "").strip() or default_autofix_model()
    if next_round >= 2 and review_has_blockers(review_body):
        return default_autofix_escalation_model()
    return base


def _head_ci(gh: Any, owner: str, repo: str, sha: str) -> dict[str, Any]:
    if not sha:
        return empty_ci()
    try:
        return fetch_head_ci(gh, owner, repo, sha)
    except Exception:
        logger.warning(
            "Could not read CI checks for %s/%s@%s",
            owner,
            repo,
            sha[:8],
            exc_info=True,
        )
        return empty_ci(unavailable=True)


def autofix_looks_like_confirmation_stop(result_text: str) -> bool:
    """True when Cursor run result suggests it stopped to ask for confirmation."""
    text = (result_text or "").lower()
    if not text:
        return False
    needles = (
        "shall i proceed",
        "please confirm",
        "confirm before",
        "before i proceed",
        "want me to proceed",
        "should i proceed",
        "do you want me to",
    )
    return any(n in text for n in needles)


def _age_seconds_since(iso_ts: Optional[str]) -> Optional[float]:
    if not iso_ts:
        return None
    raw = iso_ts.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds())


class AutofixService:
    def __init__(
        self,
        *,
        cursor_api_key: Optional[str] = None,
        github_token: Optional[str] = None,
        cursor_model: Optional[str] = None,
    ) -> None:
        self._cursor_key = (
            (cursor_api_key or "").strip()
            or (os.environ.get("CURSOR_API_KEY") or "").strip()
        )
        self._github_token = (
            (github_token or "").strip()
            or (os.environ.get("GITHUB_TOKEN") or "").strip()
        )
        self._cursor_model = (
            (cursor_model or "").strip()
            or (os.environ.get("BIGAS_CTO_AUTOFIX_MODEL") or "").strip()
            or None
        )
        if not self._cursor_key:
            raise AutofixError("CURSOR_API_KEY is required for autofix")
        if not self._github_token:
            raise AutofixError("GITHUB_TOKEN is required for autofix")

    def run(
        self,
        *,
        repo: str,
        pr_number: int,
        force: bool = False,
        review_body: Optional[str] = None,
    ) -> dict[str, Any]:
        owner, repo_name = repo.split("/", 1)
        pr_url = f"https://github.com/{repo}/pull/{pr_number}"
        repo_url = f"https://github.com/{repo}"
        max_iters = autofix_max_iterations()
        cooldown = autofix_cooldown_seconds()

        gh = GitHubPRCommentClient(token=self._github_token)

        try:
            pr = gh.get_pull_request(owner, repo_name, pr_number)
            if pr.get("merged") and not force:
                return {
                    "skipped": True,
                    "reason": "pr_already_merged",
                    "pr_url": pr_url,
                }
            head_sha, head_message, committed_at = gh.get_pr_head_commit_meta(
                owner, repo_name, pr_number
            )
            autofix_count, minor_autofix_count = gh.count_autofix_rounds(
                owner, repo_name, pr_number
            )
        except GitHubPRCommentError as e:
            raise AutofixError(str(e)) from e

        # Load the review comment early so we can decide whether cooldown applies.
        # Always fetch marked-comment metadata for review_updated_at (cooldown skip).
        # An explicit review_body override still uses that timestamp for cooldown
        # skip, but bypasses the stale_review gate (override = fresh caller input).
        body = (review_body or "").strip()
        explicit_review_body = bool(body)
        review_updated_at: Optional[str] = None
        try:
            marked = gh.get_marked_comment(
                owner=owner,
                repo=repo_name,
                pr_number=pr_number,
                marker=BIGAS_REVIEW_MARKER,
            )
        except GitHubPRCommentError as e:
            # If review_body was provided, we can continue without the metadata.
            if not body:
                raise AutofixError(str(e)) from e
            marked = None
            logger.warning(
                "Could not fetch Bigas review metadata for cooldown check: %s", e
            )

        if marked:
            # Always capture review timestamp for cooldown skip logic, even when
            # an explicit review_body override is provided.
            updated = marked.get("updated_at") or marked.get("created_at")
            review_updated_at = (
                updated.strip() if isinstance(updated, str) else None
            )
            if not explicit_review_body:
                found = marked.get("body") or ""
                body = found if isinstance(found, str) else ""

        merge_conflicted = pr_has_merge_conflicts(pr if isinstance(pr, dict) else {})
        base_branch = ""
        if isinstance(pr, dict):
            base = pr.get("base")
            if isinstance(base, dict):
                base_branch = (base.get("ref") or "").strip()

        if not body.strip():
            # Base-branch advances can conflict a PR before (or without) a Bigas
            # review comment. Still launch so the agent can rebase/resolve.
            if merge_conflicted:
                body = (
                    "### Blockers\nNone.\n\n### Important\nNone.\n\n"
                    "### Minor\nNone.\n\n"
                    "Ready to merge once merge conflicts are resolved.\n"
                )
            else:
                return {
                    "skipped": True,
                    "reason": "no Bigas review comment found on PR",
                    "pr_url": pr_url,
                    "autofix_count": autofix_count,
                    "minor_autofix_count": minor_autofix_count,
                    "max_iterations": max_iters,
                }

        if autofix_count >= max_iters and not force:
            if (
                not merge_conflicted
                and review_is_nits_only(body)
                and leftover_nits_are_acceptable(
                    autofix_count=autofix_count,
                    minor_autofix_count=minor_autofix_count,
                    max_iterations=max_iters,
                )
            ):
                return {
                    "skipped": True,
                    "reason": "only non-blocking / nit suggestions",
                    "pr_url": pr_url,
                    "autofix_count": autofix_count,
                    "minor_autofix_count": minor_autofix_count,
                    "max_iterations": max_iters,
                    "review_clean": True,
                    "nits_accepted": True,
                    "head_sha": head_sha,
                }
            return {
                "skipped": True,
                "loop_protection": True,
                "reason": format_loop_protection_message(
                    autofix_count=autofix_count, max_iterations=max_iters
                ),
                "pr_url": pr_url,
                "autofix_count": autofix_count,
                "minor_autofix_count": minor_autofix_count,
                "max_iterations": max_iters,
                "head_sha": head_sha,
            }

        # Prevent overlapping launches while a previous autofix agent may still be
        # finishing. Skip cooldown when a newer Bigas review already exists after the
        # autofix head commit — that means the previous agent finished and we were
        # re-reviewed (common when the autofix push cancels/restarts Actions).
        #
        # The stale review check applies regardless of cooldown setting; only the
        # cooldown wait is gated by cooldown > 0.
        if not force and latest_commit_is_autofix(head_message or ""):
            age = _age_seconds_since(committed_at)
            review_age_after_head = None
            if review_updated_at and committed_at:
                head_age = _age_seconds_since(committed_at)
                review_age = _age_seconds_since(review_updated_at)
                if head_age is not None and review_age is not None:
                    # Positive => review comment is newer than the head commit.
                    review_age_after_head = head_age - review_age

            # Stale review check: applies regardless of cooldown setting.
            # Skip when an explicit review_body override is provided — that
            # override is treated as fresh input even if the PR comment is older.
            if (
                not explicit_review_body
                and review_age_after_head is not None
                and review_age_after_head <= 0
            ):
                # Review predates the autofix head commit — the review is stale.
                # Skip this run; a new Action run will trigger re-review on the
                # autofix commit, which will call autofix again with fresh findings.
                return {
                    "skipped": True,
                    "stale_review": True,
                    "reason": (
                        "Review predates the latest autofix commit; "
                        "waiting for re-review of autofix commit."
                    ),
                    "pr_url": pr_url,
                    "autofix_count": autofix_count,
                    "minor_autofix_count": minor_autofix_count,
                    "max_iterations": max_iters,
                    "head_sha": head_sha,
                }

            # Cooldown check: only applies when cooldown > 0.
            if cooldown > 0:
                if review_age_after_head is not None and review_age_after_head > 0:
                    logger.info(
                        "Skipping autofix cooldown for %s#%s: review is %.0fs newer than "
                        "autofix head %s",
                        f"{owner}/{repo_name}",
                        pr_number,
                        review_age_after_head,
                        head_sha[:8],
                    )
                elif age is not None and age < cooldown:
                    wait_left = int(cooldown - age)
                    return {
                        "skipped": True,
                        "cooldown": True,
                        "reason": (
                            f"autofix cooldown: latest commit is already `[bigas-autofix]` "
                            f"({int(age)}s ago). Wait ~{wait_left}s for the previous agent "
                            f"to finish before launching another round."
                        ),
                        "pr_url": pr_url,
                        "autofix_count": autofix_count,
                        "minor_autofix_count": minor_autofix_count,
                        "max_iterations": max_iters,
                        "cooldown_seconds": cooldown,
                        "head_age_seconds": int(age),
                        "head_sha": head_sha,
                    }

        ci = _head_ci(gh, owner, repo_name, head_sha)
        ci_failed = bool(ci.get("failed"))
        ci_pending = bool(ci.get("pending")) and not ci_failed
        nits_only = review_is_nits_only(body) and not ci_failed
        should, _review_reason = review_needs_autofix(
            body,
            autofix_count=autofix_count,
            minor_autofix_count=minor_autofix_count,
            max_iterations=max_iters,
        )
        if not force:
            if not should and not merge_conflicted and not ci_failed:
                if ci_pending:
                    return {
                        "skipped": True,
                        "checks_pending": True,
                        # cooldown keeps older Actions callers waiting and retrying.
                        "cooldown": True,
                        "reason": (
                            "CI checks are still running on the PR head. "
                            "Waiting before deciding autofix."
                        ),
                        "pr_url": pr_url,
                        "autofix_count": autofix_count,
                        "minor_autofix_count": minor_autofix_count,
                        "max_iterations": max_iters,
                        "cooldown_seconds": 45,
                        "head_age_seconds": 0,
                        "head_sha": head_sha,
                    }
                return {
                    "skipped": True,
                    "reason": _review_reason,
                    "pr_url": pr_url,
                    "autofix_count": autofix_count,
                    "minor_autofix_count": minor_autofix_count,
                    "max_iterations": max_iters,
                    "review_clean": True,
                    "ci_settled": not ci.get("unavailable"),
                    "nits_accepted": nits_only
                    and leftover_nits_are_acceptable(
                        autofix_count=autofix_count,
                        minor_autofix_count=minor_autofix_count,
                        max_iterations=max_iters,
                    ),
                }

        next_round = autofix_count + 1
        issue_key = ""
        try:
            issue_key = _ensure_issue_key_for_autofix(
                repo=repo,
                pr=pr if isinstance(pr, dict) else {},
                pr_url=pr_url,
                pr_number=pr_number,
                github_token=self._github_token,
            )
        except Exception:
            logger.warning(
                "Could not resolve ticket key for autofix on %s#%s",
                repo,
                pr_number,
                exc_info=True,
            )
        prompt = _build_prompt(
            repo=repo,
            pr_number=pr_number,
            pr_url=pr_url,
            review_body=body,
            issue_key=issue_key,
            nits_only=nits_only and not merge_conflicted,
            merge_conflict=merge_conflicted,
            base_branch=base_branch,
            ci_block=format_ci_prompt_block(ci.get("failed") or []),
            ci_only=ci_failed and not should and not merge_conflicted,
        )
        model_id = select_autofix_model(
            next_round=next_round,
            review_body=body,
            configured_model=self._cursor_model,
        )
        client = CursorCloudAgentClient(api_key=self._cursor_key)
        try:
            launched = client.launch_pr_autofix(
                repo_url=repo_url,
                pr_url=pr_url,
                prompt_text=prompt,
                name=f"Bigas autofix {repo}#{pr_number} ({next_round}/{max_iters})",
                model_id=model_id,
            )
        except CursorCloudAgentError as e:
            raise AutofixError(str(e)) from e

        nits_flag = bool(nits_only and not merge_conflicted)
        recorded_id = (launched.get("agent_id") or launched.get("run_id") or "").strip()
        try:
            autofix_count, minor_autofix_count = gh.record_autofix_round(
                owner,
                repo_name,
                pr_number,
                agent_id=recorded_id,
                nits_only=nits_flag,
            )
        except GitHubPRCommentError:
            logger.warning(
                "Autofix round persistence failed on %s#%s; "
                "loop protection will recount from GitHub comments",
                repo,
                pr_number,
                exc_info=True,
            )
            autofix_count = int(autofix_count) + 1
            if nits_flag:
                minor_autofix_count = int(minor_autofix_count) + 1

        return {
            "skipped": False,
            "launched": True,
            "pr_url": pr_url,
            "agent_id": launched.get("agent_id") or "",
            "agent_url": launched.get("agent_url") or "",
            "run_id": launched.get("run_id") or "",
            "forced": bool(force),
            "autofix_count": autofix_count,
            "minor_autofix_count": minor_autofix_count,
            "autofix_round": next_round,
            "model_id": model_id,
            "max_iterations": max_iters,
            "head_sha": head_sha,
            "head_was_autofix": latest_commit_is_autofix(head_message or ""),
            "merge_conflict": merge_conflicted,
        }

    def poll_status(
        self,
        *,
        agent_id: str,
        run_id: Optional[str] = None,
    ) -> dict[str, Any]:
        client = CursorCloudAgentClient(api_key=self._cursor_key)
        try:
            return client.get_run_status(agent_id=agent_id, run_id=run_id)
        except CursorCloudAgentError as e:
            raise AutofixError(str(e)) from e

    def get_pr_head_commit(
        self, *, repo: str, pr_number: int
    ) -> tuple[str, str]:
        owner, repo_name = repo.split("/", 1)
        gh = GitHubPRCommentClient(token=self._github_token)
        try:
            return gh.get_pr_head_commit(
                owner=owner, repo=repo_name, pr_number=pr_number
            )
        except GitHubPRCommentError as e:
            raise AutofixError(str(e)) from e

    def count_autofix_commits(self, *, repo: str, pr_number: int) -> int:
        """Agent starts on this PR. Several commits from one agent count once."""
        autofix_count, _minor = self.count_autofix_rounds(
            repo=repo, pr_number=pr_number
        )
        return autofix_count

    def count_autofix_rounds(self, *, repo: str, pr_number: int) -> tuple[int, int]:
        owner, repo_name = repo.split("/", 1)
        gh = GitHubPRCommentClient(token=self._github_token)
        try:
            return gh.count_autofix_rounds(owner, repo_name, pr_number)
        except GitHubPRCommentError as e:
            raise AutofixError(str(e)) from e

    def fetch_pr_diff(self, *, repo: str, pr_number: int) -> str:
        owner, repo_name = repo.split("/", 1)
        gh = GitHubPRCommentClient(token=self._github_token)
        try:
            return gh.get_pr_diff(owner=owner, repo=repo_name, pr_number=pr_number)
        except GitHubPRCommentError as e:
            raise AutofixError(str(e)) from e
