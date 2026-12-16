"""In progress (AI) handler — launch Cursor cloud agent to implement + open PR."""

from __future__ import annotations

import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

import requests

from bigas.discord_webhook import post_to_discord
from bigas.github_refs import (
    coerce_pr_number,
    ensure_pipeline_pr_label,
    format_pr_discord_line,
    parse_github_pr,
)
from bigas.resources.cto.autofix.cursor_client import (
    CursorCloudAgentClient,
    CursorCloudAgentError,
)
from bigas.resources.cto.usage.pricing import default_implement_model
from bigas.resources.product.create_release_notes.jira_client import (
    JiraClient,
    JiraError,
    adf_to_plain_text,
)
from bigas.resources.product.jira_automation.comments import (
    format_human_comments,
    issue_discord_label,
)
from bigas.tickets.attachments import attachments_text_for_issue
from bigas.resources.product.fix_version import ensure_active_fix_version
from bigas.resources.product.jira_automation.config import (
    BIGAS_COMMENT_MARKER,
    JiraAutomationConfig,
)
from bigas.resources.product.jira_automation.delivery import (
    DELIVERY_MODE_EXTERNAL,
    parse_delivery_mode,
)
from bigas.resources.product.jira_automation.description import (
    PLAN_HEADING,
    RESEARCH_HEADING,
    extract_brief,
    extract_section,
    upsert_deliverable_section,
)
from bigas.resources.product.jira_automation.prompts import (
    build_implement_prompt_product,
    implement_prompt_for,
    resolve_workstream,
)

logger = logging.getLogger(__name__)

_GITHUB_API_VERSION = "2022-11-28"
_PULL_NEW_RE = re.compile(
    r"https?://github\.com/[^/\s]+/[^/\s]+/pull/new/([^\s?#]+)",
    re.I,
)
_SKIP_PR_FALLBACK_STATUSES = frozenset({"CANCELLED", "EXPIRED"})
_GITHUB_PR_TITLE_MAX = 256


class ImplementHandlerError(RuntimeError):
    pass


def _slugify(text: str, *, max_len: int = 40) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return (s or "work")[:max_len].strip("-") or "work"


def _monitor_seconds() -> int:
    raw = (os.environ.get("BIGAS_JIRA_IMPLEMENT_MONITOR_SECONDS") or "900").strip()
    try:
        return max(60, int(raw))
    except ValueError:
        return 900


def _poll_budget_seconds() -> int:
    """
    Inline poll budget after launch.

    Cloud Run only keeps CPU for the HTTP request (automation-worker / webhook).
    A daemon thread dies when that request returns, so we wait here — long enough
    to see FINISHED and open the fallback PR. Cap below the 900s Cloud Run timeout
    so `ensure_implement_pr` still has time to run.
    """
    cap = 840
    raw = (os.environ.get("BIGAS_JIRA_IMPLEMENT_SYNC_WAIT_SECONDS") or "").strip()
    if raw:
        try:
            return max(0, min(int(raw), cap))
        except ValueError:
            pass
    return max(60, min(_monitor_seconds(), cap))


def _monitor_interval_seconds() -> int:
    raw = (os.environ.get("BIGAS_JIRA_IMPLEMENT_MONITOR_INTERVAL_SECONDS") or "30").strip()
    try:
        return max(10, int(raw))
    except ValueError:
        return 30


# Backward-compatible alias (product workstream).
build_implement_prompt = build_implement_prompt_product

def _github_headers(token: str) -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": _GITHUB_API_VERSION,
    }


def lookup_pr_for_branch(*, repo: str, branch_name: str) -> tuple[str, str]:
    """Return (html_url, title) for an open PR on branch, or ("", "")."""
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    branch = (branch_name or "").strip()
    if not token or not branch or "/" not in repo:
        return "", ""
    owner, name = repo.split("/", 1)
    try:
        resp = requests.get(
            f"https://api.github.com/repos/{owner}/{name}/pulls",
            headers=_github_headers(token),
            params={"state": "open", "head": f"{owner}:{branch}", "per_page": 5},
            timeout=30,
        )
        if resp.status_code >= 400:
            return "", ""
        items = resp.json() if resp.text else []
        if isinstance(items, list) and items:
            url = (items[0].get("html_url") or "").strip()
            title = (items[0].get("title") or "").strip()
            return url, title
    except Exception:
        logger.warning("GitHub PR lookup failed for %s@%s", repo, branch, exc_info=True)
    return "", ""


def lookup_pr_url_for_branch(*, repo: str, branch_name: str) -> str:
    """Return open PR URL for branch if found via GitHub API."""
    url, _title = lookup_pr_for_branch(repo=repo, branch_name=branch_name)
    return url


def lookup_implement_branch(*, repo: str, issue_key: str) -> str:
    """Find a Cursor implement branch already pushed for this ticket."""
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    key = (issue_key or "").strip().lower()
    if not token or not key or "/" not in repo:
        return ""
    owner, name = repo.split("/", 1)
    prefixes = (
        f"cursor/bigas-implement-{key}",
        f"cursor/{key}",
        key,
    )
    for prefix in prefixes:
        try:
            resp = requests.get(
                f"https://api.github.com/repos/{owner}/{name}/git/matching-refs/heads/{prefix}",
                headers=_github_headers(token),
                timeout=30,
            )
            try:
                items = resp.json() if resp.text else []
            except (ValueError, requests.exceptions.JSONDecodeError):
                logger.warning(
                    "GitHub implement-branch lookup returned non-JSON for %s %s",
                    repo,
                    issue_key,
                    exc_info=True,
                )
                continue
        except Exception:
            logger.warning(
                "GitHub implement-branch lookup failed for %s %s",
                repo,
                issue_key,
                exc_info=True,
            )
            continue
        if resp.status_code >= 400:
            continue
        if not isinstance(items, list):
            continue
        prefix_matches: list[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            ref = str(item.get("ref") or "")
            if not ref.startswith("refs/heads/"):
                continue
            branch = ref[len("refs/heads/") :]
            if (
                re.search(
                    rf"(?:^|[^a-z0-9]){re.escape(key)}(?:[^a-z0-9]|$)",
                    branch.lower(),
                )
                and branch not in prefix_matches
            ):
                prefix_matches.append(branch)
        if prefix_matches:
            return prefix_matches[-1]
    return ""


def ensure_implement_pr_from_branch_hint(
    *,
    repo: str,
    base_branch: str,
    issue_key: str,
    summary: str,
    agent_url: str = "",
    status: Optional[Dict[str, Any]] = None,
    branch_name: str = "",
) -> Optional[Dict[str, Any]]:
    """Open a fallback PR when Cursor left a branch but no pull request."""
    branch = (branch_name or "").strip()
    if not branch and status:
        branch = branch_from_implement_status(status)
    if not branch:
        branch = lookup_implement_branch(repo=repo, issue_key=issue_key)
    if not branch:
        return None
    st = str((status or {}).get("status") or "").strip().upper()
    if st in _SKIP_PR_FALLBACK_STATUSES:
        return None
    outcome = {
        "kind": "finished_no_pr",
        "pr_url": "",
        "status": st or "RUNNING",
        "branch_name": branch,
        "agent_url": agent_url,
        "detail": "Opened a PR from the branch Cursor already pushed.",
    }
    result = ensure_implement_pr(
        outcome,
        repo=repo,
        base_branch=base_branch,
        issue_key=issue_key,
        summary=summary,
        agent_url=agent_url,
    )
    if isinstance(result, dict) and (result.get("pr_url") or "").strip():
        return result
    return None


def branch_from_implement_status(status: Dict[str, Any]) -> str:
    """Branch Cursor pushed, including pull/new URLs when autoCreatePR fails."""
    branch = (status.get("branch_name") or "").strip().rstrip("/")
    if branch:
        return branch
    blob = " ".join(
        str(status.get(key) or "")
        for key in ("result_text", "detail")
    )
    match = _PULL_NEW_RE.search(blob)
    if not match:
        return ""
    return match.group(1).strip().rstrip("/").rstrip(").,")


def implement_pr_title(*, issue_key: str, summary: str) -> str:
    key = (issue_key or "").strip() or "Ticket"
    text = (summary or "").strip() or "Implementation"
    title = f"{key}: {text}"
    return title[:_GITHUB_PR_TITLE_MAX].rstrip()


def open_pr_from_branch(
    *,
    repo: str,
    head_branch: str,
    base_branch: str,
    title: str,
    body: str,
) -> tuple[str, str, str]:
    """Open a PR from an existing branch. Return (html_url, title, error)."""
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    branch = (head_branch or "").strip()
    base = (base_branch or "main").strip() or "main"
    if not token:
        return "", "", "GITHUB_TOKEN is required to open the PR"
    if not branch or "/" not in repo:
        return "", "", "repo and head branch are required"
    owner, name = repo.split("/", 1)
    try:
        resp = requests.post(
            f"https://api.github.com/repos/{owner}/{name}/pulls",
            headers=_github_headers(token),
            json={
                "title": (title or "").strip() or branch,
                "body": (body or "").strip(),
                "head": branch,
                "base": base,
                "draft": False,
            },
            timeout=60,
        )
    except requests.RequestException as e:
        logger.warning("GitHub PR create failed for %s@%s", repo, branch, exc_info=True)
        return "", "", str(e)
    if resp.status_code in (401, 403):
        return "", "", f"GitHub auth failed ({resp.status_code}): {(resp.text or '')[:200]}"
    if resp.status_code == 422:
        existing_url, existing_title = lookup_pr_for_branch(
            repo=repo, branch_name=branch
        )
        if existing_url:
            return existing_url, existing_title or title, ""
        return "", "", f"Pull request rejected: {(resp.text or '')[:300]}"
    if resp.status_code >= 400:
        return "", "", f"GitHub PR create error {resp.status_code}: {(resp.text or '')[:300]}"
    data = resp.json() if resp.text else {}
    if not isinstance(data, dict):
        return "", "", "GitHub PR create returned unexpected payload"
    url = (data.get("html_url") or "").strip()
    pr_title = (data.get("title") or title or "").strip()
    if not url:
        return "", "", "GitHub PR create returned no html_url"
    pr_number = coerce_pr_number(data.get("number"))
    if pr_number:
        ensure_pipeline_pr_label(repo=repo, pr_number=pr_number, github_token=token)
    return url, pr_title, ""


def ensure_implement_pr(
    outcome: Dict[str, Any],
    *,
    repo: str,
    base_branch: str,
    issue_key: str,
    summary: str,
    agent_url: str = "",
) -> Dict[str, Any]:
    """
    If Cursor finished with a branch but no PR, open one with GITHUB_TOKEN.

    Cursor autoCreatePR often fails with repository permissions even after the
    branch is pushed. Bigas then creates the PR so the board flow can continue.
    """
    if (outcome.get("pr_url") or "").strip():
        return outcome
    status = (outcome.get("status") or "").strip().upper()
    if status in _SKIP_PR_FALLBACK_STATUSES:
        return outcome
    branch = (outcome.get("branch_name") or "").strip()
    if not branch:
        return outcome

    existing_url, existing_title = lookup_pr_for_branch(repo=repo, branch_name=branch)
    if existing_url:
        updated = dict(outcome)
        updated["kind"] = "pr_opened"
        updated["pr_url"] = existing_url
        updated["pr_title"] = existing_title or updated.get("pr_title") or ""
        updated["detail"] = ""
        return updated

    title = implement_pr_title(issue_key=issue_key, summary=summary)
    agent = (agent_url or outcome.get("agent_url") or "").strip()
    body_lines = [
        f"Jira: {issue_key}",
        "",
        (summary or "").strip(),
        "",
        "Opened by Bigas after Cursor autoCreatePR failed (repository permissions).",
    ]
    if agent:
        body_lines.extend(["", f"Agent: {agent}"])
    url, pr_title, error = open_pr_from_branch(
        repo=repo,
        head_branch=branch,
        base_branch=base_branch,
        title=title,
        body="\n".join(body_lines).strip() + "\n",
    )
    if url:
        updated = dict(outcome)
        updated["kind"] = "pr_opened"
        updated["pr_url"] = url
        updated["pr_title"] = pr_title or title
        updated["pr_opened_by"] = "bigas"
        updated["detail"] = ""
        return updated

    extra = f" Bigas could not open a PR from `{branch}`: {error or 'unknown error'}."
    updated = dict(outcome)
    updated["detail"] = ((outcome.get("detail") or "").rstrip() + extra).strip()
    return updated


def _has_text(value: str) -> bool:
    text = (value or "").strip()
    return bool(text) and text not in ("(none)", "(empty)")


def can_launch_implement(
    *,
    summary: str,
    brief: str,
    research: str,
    plan: str,
    comments_text: str = "",
    attachments_text: str = "",
) -> bool:
    """True when Implement has enough context — full Research/Plan or a simple ticket."""
    if _has_text(research) or _has_text(plan):
        return True
    return any(
        _has_text(value)
        for value in (summary, brief, comments_text, attachments_text)
    )


def _github_pr_title(pr_url: str) -> str:
    parsed = parse_github_pr(pr_url)
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if not parsed or not token:
        return ""
    repo, number = parsed
    owner, name = repo.split("/", 1)
    try:
        resp = requests.get(
            f"https://api.github.com/repos/{owner}/{name}/pulls/{number}",
            headers=_github_headers(token),
            timeout=30,
        )
        if resp.status_code >= 400:
            return ""
        data = resp.json() if resp.text else {}
        if not isinstance(data, dict):
            return ""
        return (data.get("title") or "").strip()
    except Exception:
        logger.warning("GitHub PR title fetch failed for %s", pr_url, exc_info=True)
        return ""


def evaluate_implementation_outcome(status: Dict[str, Any], *, repo: str) -> Dict[str, Any]:
    """
    Classify a terminal Cursor run for implement monitoring.

    Returns keys: kind (pr_opened|finished_no_pr|failed), pr_url, pr_title, status, agent_url, detail
    """
    st = (status.get("status") or "").strip().upper()
    agent_url = (status.get("agent_url") or "").strip()
    pr_url = (status.get("pr_url") or "").strip()
    pr_title = (status.get("pr_title") or "").strip()
    branch = branch_from_implement_status(status)
    if not pr_url and branch:
        pr_url, looked_title = lookup_pr_for_branch(repo=repo, branch_name=branch)
        pr_title = pr_title or looked_title
    elif pr_url and not pr_title:
        pr_title = _github_pr_title(pr_url)

    if st == "FINISHED" and pr_url:
        return {
            "kind": "pr_opened",
            "pr_url": pr_url,
            "pr_title": pr_title,
            "status": st,
            "agent_url": agent_url,
            "branch_name": branch,
            "detail": "",
        }
    if st == "FINISHED":
        return {
            "kind": "finished_no_pr",
            "pr_url": "",
            "status": st,
            "agent_url": agent_url,
            "branch_name": branch,
            "detail": (
                "Cursor agent finished without opening a PR "
                "(often stopped to ask for confirmation)."
            ),
        }
    return {
        "kind": "failed",
        "pr_url": pr_url,
        "status": st or "UNKNOWN",
        "agent_url": agent_url,
        "branch_name": branch,
        "detail": f"Cursor agent ended with status {st or 'UNKNOWN'}.",
    }


def _post_discord_cto(message: str) -> None:
    url = (os.environ.get("DISCORD_WEBHOOK_URL_CTO") or "").strip()
    post_to_discord(url, (message or "").strip(), chat_agent_id="cto")


class ImplementHandler:
    def __init__(
        self,
        *,
        jira: JiraClient,
        cursor_api_key: Optional[str] = None,
        cursor_model: Optional[str] = None,
    ):
        self._jira = jira
        key = (
            (cursor_api_key or "").strip()
            or (os.environ.get("CURSOR_API_KEY") or "").strip()
        )
        if not key:
            raise ImplementHandlerError("CURSOR_API_KEY is required for implement")
        self._cursor = CursorCloudAgentClient(api_key=key)
        self._cursor_model = (cursor_model or "").strip() or default_implement_model()

    def run(
        self,
        *,
        issue_key: str,
        repo: str,
        base_branch: str = "main",
    ) -> Dict[str, Any]:
        try:
            issue = self._jira.get_issue(
                issue_key,
                fields=[
                    "summary",
                    "description",
                    "status",
                    "labels",
                    "issuelinks",
                    "parent",
                    "project",
                ],
            )
        except JiraError as e:
            raise ImplementHandlerError(str(e)) from e

        fields = issue.get("fields") or {}
        summary = (fields.get("summary") or "").strip()
        project = fields.get("project") if isinstance(fields.get("project"), dict) else {}
        project_key = (project.get("key") or "").strip().upper()
        if not project_key and issue_key and "-" in issue_key:
            from bigas.portfolio import project_key_from_issue_key

            project_key = project_key_from_issue_key(issue_key)
        labels = fields.get("labels") or []
        description_plain = adf_to_plain_text(fields.get("description"))
        brief = extract_brief(description_plain) or description_plain or summary
        research = extract_section(description_plain, RESEARCH_HEADING)
        plan = extract_section(description_plain, PLAN_HEADING)
        workstream = resolve_workstream(labels)
        delivery = parse_delivery_mode(
            description_plain,
            labels,
            research_text=research,
            plan_text=plan,
        )
        if delivery.get("mode") == DELIVERY_MODE_EXTERNAL:
            return self._run_external_publish(
                issue_key=issue_key,
                summary=summary,
                brief=brief,
                research=research,
                plan=plan,
                description_plain=description_plain,
                labels=labels,
                delivery=delivery,
                workstream=workstream,
                repo=repo,
            )

        build_prompt = implement_prompt_for(workstream)

        fix_version = ensure_active_fix_version(
            self._jira,
            issue_key=issue_key,
            project_key=project_key,
        )
        from bigas.resources.product.release_branches import resolve_implement_base_branch

        base_branch = resolve_implement_base_branch(
            project_key=project_key,
            repo=repo,
            labels=labels,
            fix_version=fix_version,
            mapped_branch=base_branch,
        )

        try:
            raw_comments = self._jira.list_comments(issue_key, max_results=50)
        except JiraError:
            logger.warning("Failed to load comments for %s", issue_key, exc_info=True)
            raw_comments = []
        comments_text = format_human_comments(raw_comments)
        attachments_text = attachments_text_for_issue(self._jira, issue_key)
        from bigas.okr.kr_context import okr_context_for_issue_key

        okr_context = okr_context_for_issue_key(issue_key)
        direct_implement = not _has_text(plan) and not _has_text(research)

        if not can_launch_implement(
            summary=summary,
            brief=brief,
            research=research,
            plan=plan,
            comments_text=comments_text,
            attachments_text=attachments_text,
        ):
            raise ImplementHandlerError(
                "Nothing to implement — add a title, a short brief, or a screenshot, "
                "or run Research and Design first."
            )

        prompt = build_prompt(
            issue_key=issue_key,
            summary=summary,
            brief=brief,
            research=research,
            plan=plan,
            comments_text=comments_text,
            repo=repo,
            attachments_text=attachments_text,
            base_branch=base_branch,
            okr_context=okr_context,
        )
        repo_url = f"https://github.com/{repo}"
        agent_name = f"Bigas implement {issue_key} {_slugify(summary)}"[:100]

        from bigas.gateway import budget as gateway_budget

        cap_message = gateway_budget.check_cursor_implement_launch()
        if cap_message:
            raise ImplementHandlerError(cap_message)

        try:
            launched = self._cursor.launch_implementation(
                repo_url=repo_url,
                prompt_text=prompt,
                starting_ref=base_branch,
                name=agent_name,
                model_id=self._cursor_model,
            )
        except CursorCloudAgentError as e:
            raise ImplementHandlerError(str(e)) from e

        try:
            gateway_budget.record_cursor_implement_launch()
        except Exception:
            logger.warning("Cursor implement cap record failed", exc_info=True)

        agent_url = launched.get("agent_url") or ""
        agent_id = launched.get("agent_id") or ""
        run_id = launched.get("run_id") or ""
        try:
            from bigas.tickets.review import attach_implement_agent

            attach_implement_agent(
                issue_key, agent_url=agent_url, agent_id=agent_id
            )
        except Exception:
            logger.warning(
                "Failed to persist implement agent URL on %s", issue_key, exc_info=True
            )

        skip_note = (
            " Direct implement from title/brief/screenshot (no Research/Plan)."
            if direct_implement
            else ""
        )
        comment = (
            f"{BIGAS_COMMENT_MARKER} Implementation started via Cursor cloud agent "
            f"(workstream={workstream}).{skip_note}\n"
            f"Repo: `{repo}` (base `{base_branch}`)\n"
        )
        if fix_version:
            comment += f"Fix version: `{fix_version}`\n"
        comment += (
            f"Agent: {agent_url or agent_id}\n"
            f"agent_id={agent_id} run_id={run_id}\n"
            f"Left in In Progress (AI) until the PR is merged."
        )
        try:
            self._jira.add_comment(issue_key, comment)
        except JiraError as e:
            raise ImplementHandlerError(
                f"Agent launched but failed to comment on Jira: {e}"
            ) from e

        outcome: Optional[Dict[str, Any]] = None
        if agent_id:
            # Stay on this request so Cloud Run keeps CPU until FINISHED + fallback PR.
            outcome = self._poll_until_terminal(
                agent_id=agent_id,
                run_id=run_id,
                repo=repo,
                base_branch=base_branch,
                issue_key=issue_key,
                summary=summary,
                agent_url=agent_url,
                timeout_seconds=_poll_budget_seconds(),
            )
            if outcome and not outcome.get("pr_url"):
                status = outcome.get("status") or ""
                if str(status).upper() not in _SKIP_PR_FALLBACK_STATUSES:
                    fallback = ensure_implement_pr_from_branch_hint(
                        repo=repo,
                        base_branch=base_branch,
                        issue_key=issue_key,
                        summary=summary,
                        agent_url=agent_url or agent_id,
                        status={"status": status} if status else None,
                        branch_name=str(outcome.get("branch_name") or ""),
                    )
                    if fallback:
                        outcome = fallback
            if outcome:
                self._report_implementation_outcome(
                    issue_key=issue_key,
                    label=issue_discord_label(issue_key, summary),
                    outcome=outcome,
                    agent_url=agent_url,
                    agent_id=agent_id,
                )
            else:
                recovered = self._recover_after_monitor_timeout(
                    agent_id=agent_id,
                    run_id=run_id,
                    repo=repo,
                    base_branch=base_branch,
                    issue_key=issue_key,
                    summary=summary,
                    agent_url=agent_url,
                )
                if recovered:
                    recovered_status = (recovered.get("status") or "").strip().upper()
                    still_running = recovered_status == "RUNNING"
                    if recovered.get("kind") == "pr_opened" or not still_running:
                        self._report_implementation_outcome(
                            issue_key=issue_key,
                            label=issue_discord_label(issue_key, summary),
                            outcome=recovered,
                            agent_url=(
                                recovered.get("agent_url") or agent_url or agent_id
                            ),
                            agent_id=agent_id,
                        )
                        outcome = recovered
                    else:
                        self._report_implementation_timeout(
                            issue_key=issue_key,
                            summary=summary,
                            agent_url=(
                                recovered.get("agent_url") or agent_url or agent_id
                            ),
                        )
                else:
                    self._report_implementation_timeout(
                        issue_key=issue_key,
                        summary=summary,
                        agent_url=agent_url or agent_id,
                    )

        return {
            "ok": True,
            "handler": "implement",
            "issue_key": issue_key,
            "summary": summary,
            "repo": repo,
            "workstream": workstream,
            "base_branch": base_branch,
            "fix_version": fix_version,
            "agent_id": agent_id,
            "agent_url": agent_url,
            "run_id": run_id,
            "left_in_status": "In Progress (AI)",
            "direct_implement": direct_implement,
            "had_plan_section": _has_text(plan),
            "had_research_section": _has_text(research),
            "human_comments_included": _has_text(comments_text),
            "outcome": outcome,
        }

    def _run_external_publish(
        self,
        *,
        issue_key: str,
        summary: str,
        brief: str,
        research: str,
        plan: str,
        description_plain: str,
        labels: Any,
        delivery: Dict[str, Any],
        workstream: str,
        repo: str,
    ) -> Dict[str, Any]:
        """Write AI Deliverable, optional Discord publish gate, move to Final approval."""
        from bigas.okr.kr_context import okr_context_for_issue_key
        from bigas.resources.product.external_publish.service import (
            ExternalPublishError,
            ExternalPublishService,
        )

        try:
            raw_comments = self._jira.list_comments(issue_key, max_results=50)
        except JiraError:
            logger.warning("Failed to load comments for %s", issue_key, exc_info=True)
            raw_comments = []
        comments_text = format_human_comments(raw_comments)
        attachments_text = attachments_text_for_issue(self._jira, issue_key)
        okr_context = okr_context_for_issue_key(issue_key)
        channels = list(delivery.get("channels") or [])

        if not (
            _has_text(summary)
            or _has_text(brief)
            or _has_text(research)
            or _has_text(plan)
            or _has_text(comments_text)
            or _has_text(attachments_text)
        ):
            raise ImplementHandlerError(
                "Nothing to draft — add a brief, research, or plan first."
            )

        service = ExternalPublishService()
        try:
            deliverable = service.draft_deliverable(
                issue_key=issue_key,
                summary=summary,
                brief=brief,
                research=research,
                plan=plan,
                comments_text=comments_text,
                attachments_text=attachments_text,
                channels=channels,
                okr_context=okr_context,
            )
        except ExternalPublishError as e:
            raise ImplementHandlerError(str(e)) from e

        new_description = upsert_deliverable_section(
            description_plain,
            deliverable_markdown=deliverable,
            brief_fallback=brief,
        )
        cfg = JiraAutomationConfig.from_env()
        pending: Dict[str, Any] = {}
        try:
            pending = service.create_pending_publish(
                issue_key=issue_key,
                summary=summary,
                deliverable=deliverable,
                channels=channels,
            )
        except Exception:
            logger.warning(
                "Failed to create pending publish for %s", issue_key, exc_info=True
            )
            pending = {
                "publishable_channels": [],
                "manual_channels": channels or ["hn"],
                "review_url": "",
            }

        discord_ok = service.notify_discord(
            issue_key=issue_key,
            summary=summary,
            deliverable_preview=deliverable,
            pending=pending,
        )

        publishable = list(pending.get("publishable_channels") or [])
        review_url = str(pending.get("review_url") or "").strip()
        if publishable and review_url:
            # Wait on Discord Approve; stay in In Progress until approve/decline.
            left_in = "In Progress (AI)"
            move_to_final = False
        else:
            left_in = cfg.status_final_approval
            move_to_final = True

        comment = (
            f"{BIGAS_COMMENT_MARKER} External deliverable drafted "
            f"(workstream={workstream}; delivery_mode=external_publish).\n"
            f"Channels: {', '.join(channels) or '(none listed)'}\n"
        )
        if publishable and review_url:
            comment += (
                f"Publishable via Discord Approve: {', '.join(publishable)}\n"
                f"Review: {review_url}\n"
                "Left in In Progress (AI) until Approve/Decline.\n"
            )
        else:
            comment += (
                "No auto-publish credentials for listed channels "
                "(or missing public URL / signing secret). "
                f"Moved to {cfg.status_final_approval} — copy from AI Deliverable.\n"
            )
        if discord_ok:
            comment += "Discord notified.\n"

        try:
            self._jira.update_description(issue_key, new_description)
            if move_to_final:
                self._jira.transition_issue(
                    issue_key,
                    to_status_name=cfg.status_final_approval,
                    comment=comment,
                )
            else:
                self._jira.add_comment(issue_key, comment)
        except JiraError as e:
            raise ImplementHandlerError(str(e)) from e

        return {
            "ok": True,
            "handler": "implement",
            "implement_kind": "external_publish",
            "issue_key": issue_key,
            "summary": summary,
            "repo": repo,
            "workstream": workstream,
            "delivery_mode": DELIVERY_MODE_EXTERNAL,
            "channels": channels,
            "publishable_channels": publishable,
            "manual_channels": pending.get("manual_channels") or [],
            "review_url": review_url,
            "draft_id": pending.get("draft_id") or "",
            "discord_notified": discord_ok,
            "deliverable_chars": len(deliverable),
            "left_in_status": left_in,
            "moved_to": cfg.status_final_approval if move_to_final else None,
            "agent_id": "",
            "agent_url": "",
            "cursor_skipped": True,
        }

    def _poll_until_terminal(
        self,
        *,
        agent_id: str,
        run_id: str,
        repo: str,
        base_branch: str,
        issue_key: str,
        summary: str,
        agent_url: str,
        timeout_seconds: int,
    ) -> Optional[Dict[str, Any]]:
        if timeout_seconds <= 0:
            return None
        deadline = time.time() + timeout_seconds
        interval = _monitor_interval_seconds()
        last_status: Optional[Dict[str, Any]] = None
        # First poll after a short delay so launch can register.
        time.sleep(min(15, interval))
        while time.time() < deadline:
            try:
                status = self._cursor.get_run_status(
                    agent_id=agent_id, run_id=run_id or None
                )
            except CursorCloudAgentError as e:
                logger.warning(
                    "Implement sync poll failed for %s: %s", agent_id, e
                )
                time.sleep(interval)
                continue
            last_status = status
            if status.get("done"):
                outcome = evaluate_implementation_outcome(status, repo=repo)
                return ensure_implement_pr(
                    outcome,
                    repo=repo,
                    base_branch=base_branch,
                    issue_key=issue_key,
                    summary=summary,
                    agent_url=agent_url or (status.get("agent_url") or ""),
                )
            time.sleep(interval)
        return ensure_implement_pr_from_branch_hint(
            repo=repo,
            base_branch=base_branch,
            issue_key=issue_key,
            summary=summary,
            agent_url=agent_url or ((last_status or {}).get("agent_url") or ""),
            status=last_status,
        )

    def _recover_after_monitor_timeout(
        self,
        *,
        agent_id: str,
        run_id: str,
        repo: str,
        base_branch: str,
        issue_key: str,
        summary: str,
        agent_url: str,
    ) -> Optional[Dict[str, Any]]:
        """One final Cursor poll after inline monitor timeout; open fallback PR if needed."""
        if not (agent_id or "").strip():
            return None
        try:
            status = self._cursor.get_run_status(
                agent_id=agent_id, run_id=run_id or None
            )
        except CursorCloudAgentError as exc:
            logger.warning(
                "Implement timeout recovery failed for %s: %s", agent_id, exc
            )
            return None

        resolved_agent_url = (agent_url or status.get("agent_url") or "").strip()
        try:
            from bigas.tickets.review import attach_implement_agent

            attach_implement_agent(
                issue_key,
                agent_url=resolved_agent_url,
                agent_id=agent_id,
            )
        except Exception:
            logger.warning(
                "Failed to refresh implement agent URL on %s after timeout",
                issue_key,
                exc_info=True,
            )

        if status.get("done"):
            outcome = evaluate_implementation_outcome(status, repo=repo)
            return ensure_implement_pr(
                outcome,
                repo=repo,
                base_branch=base_branch,
                issue_key=issue_key,
                summary=summary,
                agent_url=resolved_agent_url,
            )

        branch = branch_from_implement_status(status)
        pr_url = (status.get("pr_url") or "").strip()
        if pr_url:
            return {
                "kind": "pr_opened",
                "pr_url": pr_url,
                "pr_title": _github_pr_title(pr_url),
                "status": status.get("status") or "UNKNOWN",
                "agent_url": resolved_agent_url,
                "branch_name": branch,
                "detail": "",
            }
        if not branch:
            return None

        interim: Dict[str, Any] = {
            "kind": "finished_no_pr",
            "pr_url": "",
            "status": (status.get("status") or "RUNNING").strip().upper(),
            "agent_url": resolved_agent_url,
            "branch_name": branch,
            "detail": (
                "Monitor timed out while the Cursor agent was still running; "
                "opening a PR from the pushed branch."
            ),
        }
        return ensure_implement_pr(
            interim,
            repo=repo,
            base_branch=base_branch,
            issue_key=issue_key,
            summary=summary,
            agent_url=resolved_agent_url,
        )

    def _report_implementation_timeout(
        self,
        *,
        issue_key: str,
        summary: str,
        agent_url: str,
    ) -> None:
        label = issue_discord_label(issue_key, summary)
        detail = f"still running after ~{_poll_budget_seconds()}s"
        comment = (
            f"{BIGAS_COMMENT_MARKER} Implementation still in progress "
            f"(monitor timed out).\n"
            f"Agent: {agent_url}\n"
            f"Detail: {detail}\n"
            f"Left in In Progress (AI). Re-check the agent or move the card manually."
        )
        try:
            self._jira.add_comment(issue_key, comment)
        except JiraError:
            logger.warning(
                "Failed to write implement monitor timeout comment on %s",
                issue_key,
                exc_info=True,
            )
        _post_discord_cto(
            f"**Implementation monitor timeout** {label}\n"
            f"Left in **In Progress (AI)**.\n"
            f"Agent: {agent_url}\n"
            f"{detail}"
        )

    def _report_implementation_outcome(
        self,
        *,
        issue_key: str,
        label: str,
        outcome: Dict[str, Any],
        agent_url: str,
        agent_id: str,
    ) -> None:
        kind = outcome.get("kind")
        pr_url = (outcome.get("pr_url") or "").strip()
        detail = (outcome.get("detail") or "").strip()
        st = outcome.get("status") or ""

        if kind == "pr_opened":
            opened_by = (outcome.get("pr_opened_by") or "").strip()
            if opened_by == "bigas":
                intro = (
                    "Cursor could not auto-create the PR; Bigas opened one from "
                    f"`{outcome.get('branch_name') or 'branch'}`."
                )
                discord_title = "**Implementation PR opened (Bigas fallback)**"
            else:
                intro = "Implementation agent opened a PR."
                discord_title = "**Implementation PR opened**"
            comment = (
                f"{BIGAS_COMMENT_MARKER} {intro}\n"
                f"PR: {pr_url}\n"
                f"Agent: {agent_url or agent_id}\n"
                f"Left in In Progress (AI) until the PR is merged."
            )
            try:
                self._jira.add_comment(issue_key, comment)
            except JiraError:
                logger.warning(
                    "Failed to write PR-opened comment on %s", issue_key, exc_info=True
                )
            if pr_url:
                try:
                    from bigas.tickets.review import attach_review_from_pr

                    attach_review_from_pr(
                        issue_key,
                        pr_url=pr_url,
                        pr_title=str(outcome.get("pr_title") or ""),
                        comment=False,
                    )
                except Exception:
                    logger.warning(
                        "Failed to persist implement PR on %s", issue_key, exc_info=True
                    )
            _post_discord_cto(
                f"{discord_title} {label}\n"
                f"{format_pr_discord_line(pr_url, outcome.get('pr_title') or '')}\n"
                f"Agent: {agent_url or agent_id}"
            )
            return

        # finished_no_pr or failed — leave in column, surface clearly
        comment = (
            f"{BIGAS_COMMENT_MARKER} Implementation agent ended without a usable PR; "
            f"left in In Progress (AI).\n"
            f"Status: {st}\n"
            f"Agent: {agent_url or agent_id}\n"
            f"{detail}\n"
            f"Re-run In Progress (AI) after fixing, or continue the agent manually."
        )
        try:
            self._jira.add_comment(issue_key, comment)
        except JiraError:
            logger.warning(
                "Failed to write implement stuck comment on %s", issue_key, exc_info=True
            )
        title = (
            "**Implementation stuck (no PR)**"
            if kind == "finished_no_pr"
            else "**Implementation failed**"
        )
        _post_discord_cto(
            f"{title} {label}\n"
            f"Left in **In Progress (AI)**.\n"
            f"Status: `{st}`\n"
            f"Agent: {agent_url or agent_id}\n"
            f"{detail}"
        )
