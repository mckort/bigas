"""Paginated gateway audit log for the cockpit."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from bigas.gateway.store import format_audit_cursor, get_gateway_store

VALID_DECISIONS = frozenset({"held", "denied", "allowed", "denied_by_owner", "approved"})
VALID_EXEC_STATUSES = frozenset(
    {"pending", "pending_approval", "success", "failure", "aborted"}
)


def list_audit_page(
    *,
    agent_id: Optional[str] = None,
    decision: Optional[str] = None,
    exec_status: Optional[str] = None,
    project_key: Optional[str] = None,
    service: Optional[str] = None,
    since: Optional[float] = None,
    until: Optional[float] = None,
    limit: int = 50,
    cursor: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    limit = min(max(int(limit), 1), 100)
    rows = get_gateway_store().list_audits(
        agent_id=agent_id,
        limit=limit,
        cursor=cursor,
        decision=decision,
        exec_status=exec_status,
        project_key=project_key,
        service=service,
        since=since,
        until=until,
    )
    resume = getattr(rows, "resume_cursor", None)
    has_more = len(rows) > limit
    items = rows[:limit]
    # A short page can still continue: the store stopped at its scan budget and
    # left a cursor on the last document it read, match or not. A full page
    # keeps the usual cursor on the last returned row so the extra match is
    # not skipped.
    if resume and not has_more:
        return items, resume
    next_cursor = None
    if has_more and items:
        next_cursor = format_audit_cursor(items[-1])
    return items, next_cursor
