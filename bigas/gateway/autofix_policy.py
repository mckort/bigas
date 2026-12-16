"""Scoped gateway auto-run rules for ``autofix_pr`` on pipeline pull requests."""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from typing import Any, Dict, List, Optional, Tuple

from bigas.github_refs import GITHUB_PR_RE, PIPELINE_PR_LABEL, is_owner_repo, resolve_repo_and_pr
from bigas.gateway import services as gw_services
from bigas.portfolio import autofix_auto_bases_for_repo, repo_map
from bigas.tickets.constants import columns_for_board, resolve_column_status

logger = logging.getLogger(__name__)

AUTO_ALLOW_AUDIT_REASON = "pipeline PR auto-allowed"


def _normalize_pr_url(url: str) -> str:
    return (url or "").strip().rstrip("/")


def _repo_project_keys(repo: str) -> List[str]:
    keys: List[str] = []
    wanted = (repo or "").strip().lower()
    if not wanted:
        return keys
    for pk, mapped in repo_map().items():
        if (mapped or "").strip().lower() == wanted:
            keys.append(pk)
    return keys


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


def _status_at_or_after_implement(status: str, *, project_key: str) -> bool:
    cols = columns_for_board(project_key=project_key or None)
    try:
        implement_idx = cols.index("In Progress (AI)")
    except ValueError:
        return False
    resolved = resolve_column_status(status, project_key=project_key or None)
    if not resolved:
        return False
    try:
        return cols.index(resolved) >= implement_idx
    except ValueError:
        return False


def _pr_identity(url: str) -> Optional[Tuple[str, int]]:
    match = GITHUB_PR_RE.search(_normalize_pr_url(url))
    if not match:
        return None
    return f"{match.group(1)}/{match.group(2)}".lower(), int(match.group(3))


def _description_links_pr(desc: str, wanted_url: str) -> bool:
    """True when ``desc`` links this PR, not a longer number that shares its prefix."""
    wanted_norm = _normalize_pr_url(wanted_url)
    wanted_ref = _pr_identity(wanted_url)
    if wanted_ref is None and not wanted_norm:
        return False
    for match in GITHUB_PR_RE.finditer(desc or ""):
        found_ref = (f"{match.group(1)}/{match.group(2)}".lower(), int(match.group(3)))
        found_url = _normalize_pr_url(match.group(0))
        if wanted_ref is not None and found_ref == wanted_ref:
            return True
        if wanted_norm and found_url == wanted_norm:
            return True
    return False


def find_pipeline_ticket_for_pr(
    pr_url: str,
    *,
    project_keys: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Board ticket linked to this PR at In Progress (AI) or later."""
    wanted = _normalize_pr_url(pr_url)
    if not wanted:
        return None
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    keys = [k for k in (project_keys or []) if k]
    if not keys:
        keys = sorted(repo_map().keys())
    for pk in keys:
        for ticket in store.list_tickets_by_project(pk):
            review_url = _normalize_pr_url(str((ticket.get("review") or {}).get("pr_url") or ""))
            if review_url and review_url == wanted:
                if _status_at_or_after_implement(ticket.get("status") or "", project_key=pk):
                    return ticket
            desc = str(ticket.get("description") or "")
            if _description_links_pr(desc, wanted) and _status_at_or_after_implement(
                ticket.get("status") or "", project_key=pk
            ):
                return ticket
    return None


def base_branch_auto_allowed(repo: str, base_ref: str) -> bool:
    ref = (base_ref or "").strip()
    if not ref:
        return False
    patterns = autofix_auto_bases_for_repo(repo)
    return any(fnmatchcase(ref, pattern) for pattern in patterns)


def _pr_label_names(pr: Dict[str, Any]) -> List[str]:
    names: List[str] = []
    for raw in pr.get("labels") or []:
        if isinstance(raw, dict):
            name = (raw.get("name") or "").strip()
        else:
            name = str(raw).strip()
        if name:
            names.append(name)
    return names


def pr_has_pipeline_label(pr: Dict[str, Any]) -> bool:
    return PIPELINE_PR_LABEL in _pr_label_names(pr)


def _fetch_pr(repo: str, pr_number: int) -> Optional[Dict[str, Any]]:
    owner, name = repo.split("/", 1)
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if not token:
        return None
    try:
        from bigas.resources.cto.pr_review.github_client import GitHubPRCommentClient

        return GitHubPRCommentClient(token=token).get_pull_request(owner, name, pr_number)
    except Exception:
        logger.warning("autofix gateway policy: could not load PR %s#%s", repo, pr_number, exc_info=True)
        return None


def autofix_loop_or_cooldown_blocks(repo: str, pr_number: int, *, force: bool) -> bool:
    """True when the CTO autofix endpoint would refuse launch without ``force``."""
    if force:
        return False
    owner, name = repo.split("/", 1)
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if not token:
        return True
    try:
        from bigas.resources.cto.autofix.heuristics import (
            autofix_cooldown_seconds,
            autofix_max_iterations,
            latest_commit_is_autofix,
        )
        from bigas.resources.cto.pr_review.github_client import GitHubPRCommentClient

        gh = GitHubPRCommentClient(token=token)
        autofix_count, _minor = gh.count_autofix_rounds(owner, name, pr_number)
        if autofix_count >= autofix_max_iterations():
            return True
        _head_sha, head_message, committed_at = gh.get_pr_head_commit_meta(owner, name, pr_number)
        cooldown = autofix_cooldown_seconds()
        if cooldown > 0 and latest_commit_is_autofix(head_message or ""):
            age = _age_seconds_since(committed_at)
            # Missing or unparseable commit time cannot prove the cooldown elapsed.
            if age is None or age < cooldown:
                return True
    except Exception:
        logger.warning(
            "autofix gateway policy: guard check failed for %s#%s",
            repo,
            pr_number,
            exc_info=True,
        )
        return True
    return False


def evaluate_autofix_pr_auto_run(
    agent: Dict[str, Any],
    arguments: Dict[str, Any],
) -> Tuple[bool, str]:
    """Return (may_run_without_approval, detail). Fails closed."""
    args = arguments or {}
    if bool(args.get("force")):
        return False, "force=true requires owner approval"

    repo, pr_number = resolve_repo_and_pr(
        repo=str(args.get("repo") or ""),
        pr_number=args.get("pr_number"),
        text=str(args.get("pr_url") or ""),
    )
    if not is_owner_repo(repo) or pr_number is None:
        return False, "repo and pr_number (or pr_url) are required"

    explicit_keys, _hint = gw_services.extract_project_keys("autofix_pr", args)
    repo_keys = _repo_project_keys(repo)
    if not repo_keys:
        return False, "repository is not in the agent portfolio"
    if explicit_keys:
        repo_key_set = {(key or "").strip().upper() for key in repo_keys}
        if not any((key or "").strip().upper() in repo_key_set for key in explicit_keys):
            return False, "project_key does not match this repository"
    # Authorize against the portfolio project that owns ``repo``, not a caller hint.
    project_keys = repo_keys

    modes = [
        gw_services.project_mode(agent, pk)
        for pk in project_keys
        if gw_services.project_mode(agent, pk) != gw_services.PROJECT_OFF
    ]
    if not modes:
        return False, "agent is not authorized for this repository project"
    if any(m in ("look", "") or not m for m in modes):
        return False, "autofix_pr needs Propose access on the project"

    pr = _fetch_pr(repo, pr_number)
    if not pr:
        return False, "could not verify pull request on GitHub"
    base_ref = str(((pr.get("base") or {}).get("ref") or "")).strip()
    if not base_branch_auto_allowed(repo, base_ref):
        return False, f"base branch {base_ref!r} is not in autofix_auto_bases"

    pr_url = _normalize_pr_url(str(pr.get("html_url") or f"https://github.com/{repo}/pull/{pr_number}"))
    ticket = find_pipeline_ticket_for_pr(pr_url, project_keys=project_keys)
    if not ticket and not pr_has_pipeline_label(pr):
        return False, "pull request is not linked to a pipeline board card or missing bigas-pipeline label"

    if autofix_loop_or_cooldown_blocks(repo, pr_number, force=False):
        return False, "autofix iteration or cooldown guard is active"

    return True, AUTO_ALLOW_AUDIT_REASON


def autofix_pr_hold_reason(detail: str) -> str:
    text = (detail or "").strip()
    if not text:
        return "autofix_pr needs the owner's approval for this pull request."
    return f"autofix_pr needs the owner's approval: {text}"