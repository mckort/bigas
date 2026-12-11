from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Union

from bigas.portfolio import (
    ISSUE_KEY_PATTERN,
    ISSUE_KEY_SEARCH_RE as _ISSUE_KEY_SEARCH_RE,
    issue_number_from_key,
    project_key_from_issue_key,
)
from bigas.resources.product.create_release_notes.jira_client import (
    JiraClient,
    JiraConfig,
    JiraError,
    compact_jira_issue,
    issue_lookup_fields,
    normalize_issue_key,
    normalize_project_keys,
)

MAX_LOOKUP_KEYS = 40

_RANGE_RE = re.compile(
    rf"\b({ISSUE_KEY_PATTERN})\s*(?:to|through|–|—|-|\.\.)\s*(?:({ISSUE_KEY_PATTERN})|(\d+))\b",
    re.IGNORECASE,
)


class LookupJiraError(RuntimeError):
    pass


def _format_jira_error(exc: JiraError, *, issue_key: str = "", project_key: str = "") -> str:
    msg = str(exc)
    lower = msg.lower()
    if "404" in msg or "does not exist" in lower or "not found" in lower:
        if issue_key:
            return f"Issue {issue_key!r} not found or not accessible."
        if project_key:
            return f"Project key {project_key!r} not found or not accessible."
    if "401" in msg or "403" in msg or "authentication" in lower or "authorization" in lower:
        return (
            "Jira authentication or authorization failed. "
            "Check JIRA_EMAIL and JIRA_API_TOKEN."
        )
    return msg


def _flatten_key_values(*values: Any) -> List[str]:
    texts: List[str] = []
    for value in values:
        if value is None:
            continue
        if isinstance(value, str):
            texts.append(value)
            continue
        if isinstance(value, (list, tuple)):
            for item in value:
                texts.extend(_flatten_key_values(item))
    return texts


def parse_issue_keys(*values: Any, max_keys: int = MAX_LOOKUP_KEYS) -> List[str]:
    """Extract Jira keys from strings/lists, expanding ranges like BIG-15 to BIG-18.

    A range wider than ``max_keys`` is skipped. Deploy tags such as
    ``deploy-app-20261014-123106`` look like huge ticket ranges; expanding them
    used to fill the budget and drop real keys later in the same text.
    Literal keys that are not part of a kept range are recorded first.
    """
    found: List[str] = []
    seen = set()

    def _add(key: Optional[str]) -> None:
        normalized = normalize_issue_key(key)
        if not normalized or normalized in seen or len(found) >= max_keys:
            return
        seen.add(normalized)
        found.append(normalized)

    for text in _flatten_key_values(*values):
        range_keys: List[str] = []
        for match in _RANGE_RE.finditer(text):
            start_key = match.group(1)
            end_key = match.group(2)
            end_number_only = match.group(3)
            project_a = project_key_from_issue_key(start_key)
            start = issue_number_from_key(start_key, project_a)
            if not project_a or start is None:
                continue
            if end_key:
                project_b = project_key_from_issue_key(end_key)
                end = issue_number_from_key(end_key, project_b)
                if not project_b or end is None:
                    continue
            elif end_number_only is not None:
                project_b = project_a
                end = int(end_number_only)
            else:
                continue
            if project_a.upper() != project_b.upper():
                continue
            lo, hi = (start, end) if start <= end else (end, start)
            if hi - lo + 1 > max_keys:
                continue
            for number in range(lo, hi + 1):
                range_keys.append(f"{project_a}-{number}")

        range_seen = set()
        for key in range_keys:
            normalized = normalize_issue_key(key)
            if normalized:
                range_seen.add(normalized)
        extra_literals: List[str] = []
        extra_seen = set()
        for match in _ISSUE_KEY_SEARCH_RE.finditer(text):
            normalized = normalize_issue_key(match.group(1))
            if not normalized or normalized in range_seen or normalized in extra_seen:
                continue
            extra_seen.add(normalized)
            extra_literals.append(normalized)

        for key in extra_literals:
            _add(key)
        for key in range_keys:
            _add(key)
    return found


class LookupJiraService:
    """Read-only Jira lookup for chat agents: issues (with parent) and/or open Epics."""

    def lookup(
        self,
        *,
        issue_key: Optional[str] = None,
        issue_keys: Optional[Union[str, Sequence[str]]] = None,
        project_key: Optional[str] = None,
        include_description: Optional[bool] = None,
        include_comments: Optional[bool] = None,
        max_comments: int = 5,
    ) -> Dict[str, Any]:
        keys = parse_issue_keys(issue_key, issue_keys)
        projects = normalize_project_keys(project_key)
        explicit_project = bool(projects)
        if not keys and not projects:
            raise LookupJiraError("issue_key or project_key is required")

        multi = len(keys) > 1
        if include_description is None:
            include_description = not multi and bool(keys)
        if include_comments is None:
            include_comments = not multi and bool(keys)
        comment_limit = max(1, min(int(max_comments or 5), 20))

        from bigas.tickets.config import use_internal_board

        parent_guidance = (
            "A referenced ticket's parent is context only. "
            "Set parent_epic_key on create_ticket only if the new work "
            "belongs under that Epic's goal; otherwise create a standalone Task/Bug."
        )

        if use_internal_board():
            from bigas.tickets.service import TicketService

            service = TicketService()
            out: Dict[str, Any] = {"ok": True, "parent_guidance": parent_guidance}
            if keys:
                issues = service.lookup_tickets(
                    keys,
                    include_description=bool(include_description),
                    include_comments=bool(include_comments),
                    max_comments=comment_limit,
                )
                if issues:
                    out["issues"] = issues
                    out["issue"] = issues[0]
                missing = [k for k in keys if k not in {i["key"] for i in issues}]
                if missing:
                    out["missing"] = missing
            if projects and (explicit_project or len(keys) <= 1):
                proj = projects[0]
                out["project_key"] = proj
                out["epics"] = service.list_epics(proj)
            return out

        try:
            client = JiraClient(JiraConfig.from_env())
            out = {"ok": True, "parent_guidance": parent_guidance}
            if keys:
                issues, missing = self._load_issues(
                    client,
                    keys,
                    include_description=bool(include_description),
                    include_comments=bool(include_comments),
                    max_comments=comment_limit,
                )
                if issues:
                    out["issues"] = issues
                    out["issue"] = issues[0]
                    if issues[0].get("parent"):
                        out["parent"] = issues[0]["parent"]
                    if not explicit_project:
                        proj = str(issues[0].get("project_key") or "").strip()
                        if proj:
                            projects.append(proj)
                if missing:
                    out["missing"] = missing
            # Open Epics are for filing context. Skip them on a multi-issue status lookup
            # unless the caller asked for a project explicitly.
            if projects and (explicit_project or len(keys) <= 1):
                proj = projects[0]
                out["project_key"] = proj
                out["epics"] = client.list_open_epics(proj)
            return out
        except JiraError as e:
            raise LookupJiraError(
                _format_jira_error(
                    e,
                    issue_key=(keys[0] if keys else ""),
                    project_key=(projects[0] if projects else ""),
                )
            ) from e

    def _load_issues(
        self,
        client: JiraClient,
        keys: Iterable[str],
        *,
        include_description: bool = False,
        include_comments: bool = False,
        max_comments: int = 5,
    ) -> tuple[List[Dict[str, Any]], List[str]]:
        key_list = [k for k in keys if normalize_issue_key(k)]
        if not key_list:
            return [], []

        fields = list(issue_lookup_fields())
        if "labels" not in fields:
            fields.append("labels")
        if include_description and "description" not in fields:
            fields.append("description")
        raw_issues = client.search_issues_by_keys(key_list, fields=fields)
        by_key: Dict[str, Dict[str, Any]] = {}
        for raw in raw_issues:
            compact = compact_jira_issue(raw, base_url=client._config.base_url)
            key = compact.get("key")
            if key:
                by_key[key] = compact

        from bigas.gateway.mcp_text import COMMENT_BODY_MAX, DESCRIPTION_MAX, clip_text
        from bigas.resources.product.create_release_notes.jira_client import adf_to_plain_text

        issues: List[Dict[str, Any]] = []
        missing: List[str] = []
        for key in key_list:
            compact = by_key.get(normalize_issue_key(key) or "")
            if compact:
                raw_issue = next(
                    (
                        item
                        for item in raw_issues
                        if normalize_issue_key(item.get("key")) == normalize_issue_key(key)
                    ),
                    None,
                )
                issue_fields: Dict[str, Any] = {}
                if isinstance(raw_issue, dict):
                    raw_fields = raw_issue.get("fields")
                    if isinstance(raw_fields, dict):
                        issue_fields = raw_fields
                labels = issue_fields.get("labels")
                if isinstance(labels, list):
                    compact["labels"] = [
                        str(item).strip().lower()
                        for item in labels
                        if str(item).strip()
                    ]
                else:
                    compact["labels"] = []
                if (
                    include_description
                    and isinstance(raw_issue, dict)
                    and isinstance(raw_issue.get("fields"), dict)
                ):
                    compact["description"] = clip_text(
                        adf_to_plain_text(issue_fields.get("description")),
                        DESCRIPTION_MAX,
                    )
                compact["title"] = compact.get("summary") or compact.get("key")
                if include_comments:
                    list_comments = getattr(client, "list_comments", None)
                    raw_comments: List[Dict[str, Any]] = []
                    if callable(list_comments):
                        try:
                            raw_comments = list_comments(
                                compact["key"],
                                max_results=max_comments,
                            )
                        except JiraError:
                            raw_comments = []
                    trimmed = raw_comments[-max_comments:] if len(raw_comments) > max_comments else raw_comments
                    compact["comments"] = []
                    for item in trimmed:
                        if not isinstance(item, dict):
                            continue
                        author_field = item.get("author")
                        author = "Jira"
                        if isinstance(author_field, dict):
                            author = str(author_field.get("displayName") or author).strip()
                        compact["comments"].append(
                            {
                                "author": author,
                                "created_at": str(item.get("created") or "").strip(),
                                "body": clip_text(
                                    adf_to_plain_text(item.get("body")),
                                    COMMENT_BODY_MAX,
                                ),
                            }
                        )
                issues.append(compact)
            else:
                missing.append(key)
        return issues, missing
