from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

from bigas.resources.product.create_release_notes.jira_client import (
    JiraClient,
    JiraConfig,
    JiraError,
    normalize_parent_epic_key,
    normalize_project_keys,
)
from bigas.tickets.constants import CREATABLE_ISSUE_TYPES, normalize_issue_type
from bigas.tickets.labels import normalize_labels

ALLOWED_ISSUE_TYPES = CREATABLE_ISSUE_TYPES


class CreateJiraIssueError(RuntimeError):
    pass


def _format_jira_error(exc: JiraError, *, project_key: str) -> str:
    msg = str(exc)
    lower = msg.lower()
    if "404" in msg or "does not exist" in lower or "not found" in lower:
        if project_key:
            return f"Project key {project_key!r} not found or not accessible."
    if "401" in msg or "403" in msg or "authentication" in lower or "authorization" in lower:
        return (
            "Jira authentication or authorization failed. "
            "Check JIRA_EMAIL and JIRA_API_TOKEN."
        )
    return msg


class CreateJiraIssueService:
    """Create Jira issues via the shared JiraClient, or internal board when Jira is off."""

    def create(
        self,
        *,
        project_key: str,
        summary: str,
        description: str,
        issue_type: str = "Task",
        marketing: bool = False,
        labels: Optional[List[Any]] = None,
        parent_epic_key: Optional[str] = None,
        user_id: Optional[str] = None,
        status: Optional[str] = None,
        assignee: Any = None,
        reporter: Any = None,
    ) -> Dict[str, Any]:
        from bigas.tickets.config import use_internal_board

        keys = normalize_project_keys(project_key)
        if not keys:
            raise CreateJiraIssueError("project_key is required")
        proj = keys[0]

        title = str(summary or "").strip()
        if not title:
            raise CreateJiraIssueError("summary is required")

        body = str(description or "").strip()
        if not body:
            raise CreateJiraIssueError("description is required")

        itype = normalize_issue_type(issue_type)
        if itype not in ALLOWED_ISSUE_TYPES:
            allowed = ", ".join(sorted(ALLOWED_ISSUE_TYPES))
            raise CreateJiraIssueError(
                f"issue_type must be one of: {allowed} (got {issue_type!r})"
            )

        resolved_labels = normalize_labels(labels, marketing=marketing)

        if use_internal_board():
            from bigas.tickets.service import TicketService

            epic = normalize_parent_epic_key(parent_epic_key, project_key=proj)
            try:
                ticket = TicketService().create_ticket_for_project(
                    proj,
                    title=title,
                    description=body,
                    issue_type=itype,
                    marketing=marketing,
                    labels=resolved_labels or None,
                    parent_key=epic,
                    user_id=user_id,
                    status=(status or "").strip() or "To Do",
                    assignee=assignee,
                    reporter=reporter,
                )
            except ValueError as exc:
                raise CreateJiraIssueError(str(exc)) from exc
            out: Dict[str, Any] = {
                "ok": True,
                "key": ticket.get("key"),
                "url": ticket.get("url"),
                "title": ticket.get("title") or title,
                "summary": ticket.get("title") or title,
                "issue_type": itype,
                "status": ticket.get("status"),
                "project_key": proj,
                "source": "internal_board",
            }
            if ticket.get("fix_version"):
                out["fix_version"] = ticket.get("fix_version")
            if ticket.get("labels"):
                out["labels"] = ticket.get("labels")
            if ticket.get("reporter"):
                out["reporter"] = ticket.get("reporter")
            if ticket.get("assignee"):
                out["assignee"] = ticket.get("assignee")
                out["owner"] = ticket.get("assignee")
            if epic:
                out["parent_epic_key"] = epic
            if ticket.get("reused"):
                out["reused"] = True
            return out

        try:
            client = JiraClient(JiraConfig.from_env())
            epic = normalize_parent_epic_key(parent_epic_key, project_key=proj)
            result = client.create_issue(
                project_key=proj,
                summary=title,
                description_markdown=body,
                issue_type=itype,
                labels=resolved_labels or None,
                parent_epic_key=epic,
            )
            issue_key = result.get("key") or ""
            out = {
                "ok": True,
                "key": issue_key,
                "url": result.get("url"),
                "title": title,
                "summary": title,
                "issue_type": itype,
                "project_key": proj,
            }
            wanted = (status or "").strip()

            def _jira_issue_status() -> str:
                try:
                    issue = client.get_issue(issue_key, fields=["status"])
                    return (
                        ((issue.get("fields") or {}).get("status") or {}).get("name")
                        or "To Do"
                    )
                except Exception:
                    return "To Do"

            if wanted:
                from bigas.tickets.constants import resolve_column_status

                resolved = resolve_column_status(wanted, project_key=proj) or wanted
                try:
                    client.transition_issue(
                        issue_key,
                        to_status_name=resolved,
                    )
                    out["status"] = resolved
                except JiraError as exc:
                    logger.warning(
                        "Created Jira issue %s but could not transition to %s: %s",
                        issue_key,
                        resolved,
                        exc,
                    )
                    out["status"] = _jira_issue_status()
                    out["status_warning"] = _format_jira_error(exc, project_key=proj)
            else:
                out["status"] = _jira_issue_status()
            if resolved_labels:
                out["labels"] = resolved_labels
            if result.get("parent_dropped"):
                out["parent_dropped"] = True
            elif result.get("parent_epic_key") or epic:
                out["parent_epic_key"] = result.get("parent_epic_key") or epic
            return out
        except JiraError as e:
            raise CreateJiraIssueError(_format_jira_error(e, project_key=proj)) from e
