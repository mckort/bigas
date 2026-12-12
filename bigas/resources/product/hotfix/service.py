"""Hotfix: cherry-pick a staging merge to main for a Jira issue (BIG-42)."""
from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, Optional

from bigas.portfolio import ISSUE_KEY_RE as _ISSUE_KEY_RE
from bigas.resources.devops.github_actions import GitHubActionsClient, GitHubActionsError
from bigas.resources.product.hotfix.cherry_pick import CherryPickError, find_merged_pr_for_issue
from bigas.resources.product.jira_automation.config import JiraAutomationConfig
from bigas.resources.product.release_workflow import (
    feature_branch_prefix,
    project_branch_mapping_from_env,
    resolve_automerge_branch,
    resolve_production_branch,
)

logger = logging.getLogger(__name__)

_CHERRY_PICK_WORKFLOW = "cherry_pick.yml"


class HotfixError(RuntimeError):
    pass


def _github_token() -> str:
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if not token:
        raise HotfixError("GITHUB_TOKEN is required")
    return token


def _parse_repo(repo: str) -> tuple[str, str]:
    text = (repo or "").strip()
    if "/" not in text:
        raise HotfixError(f"Invalid repo: {repo!r}")
    owner, name = text.split("/", 1)
    return owner.strip(), name.strip()


def _issue_key_from_input(raw: str) -> str:
    key = (raw or "").strip().upper()
    if not _ISSUE_KEY_RE.match(key):
        raise HotfixError(f"Invalid issue key: {raw!r}")
    return key


def _ticket_fix_version(issue_key: str) -> Optional[str]:
    try:
        from bigas.tickets.store import get_ticket_store

        ticket = get_ticket_store().get_ticket_by_key(issue_key)
    except Exception:
        return None
    if not ticket:
        return None
    return (ticket.get("fix_version") or "").strip() or None


class HotfixService:
    def __init__(self, *, config: Optional[JiraAutomationConfig] = None) -> None:
        self._config = config or JiraAutomationConfig.from_env()

    def cherry_pick_to_main(
        self,
        *,
        issue_key: str,
        repo: Optional[str] = None,
        staging_branch: Optional[str] = None,
        production_branch: Optional[str] = None,
        use_workflow: bool = True,
    ) -> Dict[str, Any]:
        """
        Cherry-pick a merged staging PR for issue_key onto main and open a hotfix PR.

        Chat / MCP: `@bigas hotfix ACME-123`
        """
        key = _issue_key_from_input(issue_key)
        from bigas.portfolio import project_key_from_issue_key

        project_key = project_key_from_issue_key(key)
        mapped_repo = repo or self._config.repo_for_project(project_key)
        if not mapped_repo:
            raise HotfixError(f"No GitHub repo mapped for project {project_key}")

        owner, name = _parse_repo(mapped_repo)
        branch_map = self._config.project_branch_map or project_branch_mapping_from_env()
        production = (
            (production_branch or "").strip()
            or resolve_production_branch(
                project_key=project_key,
                repo=mapped_repo,
                repo_base_branches=self._config.repo_base_branches,
                default_base_branch=self._config.default_base_branch,
            )
        )
        ticket_version = _ticket_fix_version(key)
        staging = (staging_branch or "").strip() or resolve_automerge_branch(
            project_key=project_key,
            repo=mapped_repo,
            project_branch_map=branch_map,
            repo_base_branches=self._config.repo_base_branches,
            default_base_branch=self._config.default_base_branch,
            fix_version=ticket_version,
        )
        prefix = feature_branch_prefix(
            branch_map.get(project_key) or branch_map.get("DEFAULT") or "staging"
        )
        if staging == production:
            raise HotfixError(
                f"Project {project_key} does not use a staging branch "
                f"(both staging and production are `{production}`)"
            )

        token = _github_token()
        bases = [staging]
        if prefix and prefix not in bases and prefix != production:
            bases.append(prefix)
        pr = None
        last_error = None
        for base in bases:
            try:
                pr = find_merged_pr_for_issue(
                    token=token,
                    owner=owner,
                    repo=name,
                    issue_key=key,
                    base_branch=base,
                )
                staging = base
                break
            except CherryPickError as exc:
                last_error = exc
        if pr is None:
            raise HotfixError(str(last_error) if last_error else f"No merged PR for {key}")
        merge_sha = (pr.get("merge_commit_sha") or "").strip()
        pr_number = pr.get("number")
        source_pr_url = (pr.get("html_url") or "").strip()
        if not merge_sha:
            raise HotfixError(f"Merged PR for {key} has no merge_commit_sha")

        if not use_workflow:
            raise HotfixError(
                f"Cherry-pick requires the {_CHERRY_PICK_WORKFLOW} GitHub Actions workflow"
            )

        dispatched = self._try_dispatch_workflow(
            owner=owner,
            repo=name,
            ref=production,
            issue_key=key,
            merge_sha=merge_sha,
            production_branch=production,
        )
        if not dispatched:
            raise HotfixError(
                f"Could not dispatch {_CHERRY_PICK_WORKFLOW} on {mapped_repo} "
                f"(ref `{production}`). Copy the workflow into the repo and ensure "
                "it exists on the production branch."
            )

        return {
            "ok": True,
            "mode": "workflow_dispatch",
            "issue_key": key,
            "repo": mapped_repo,
            "staging_branch": staging,
            "production_branch": production,
            "source_pr_url": source_pr_url,
            "source_pr_number": pr_number,
            "merge_commit_sha": merge_sha,
            **dispatched,
        }

    def _try_dispatch_workflow(
        self,
        *,
        owner: str,
        repo: str,
        ref: str,
        issue_key: str,
        merge_sha: str,
        production_branch: str,
    ) -> Optional[Dict[str, Any]]:
        token = _github_token()
        try:
            client = GitHubActionsClient(token=token)
            client.trigger_workflow(
                owner=owner,
                repo=repo,
                workflow_id=_CHERRY_PICK_WORKFLOW,
                ref=ref,
                inputs={
                    "issue_key": issue_key,
                    "commit_sha": merge_sha,
                    "production_branch": production_branch,
                },
            )
            return {
                "workflow": _CHERRY_PICK_WORKFLOW,
                "workflow_ref": ref,
            }
        except GitHubActionsError as exc:
            logger.info(
                "Cherry-pick workflow dispatch unavailable for %s/%s: %s",
                owner,
                repo,
                exc,
            )
            return None
