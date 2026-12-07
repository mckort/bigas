"""Paginated gateway audit log for the cockpit."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from bigas.gateway.store import as_epoch, get_gateway_store

logger = logging.getLogger(__name__)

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
    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor = None
    if has_more and items:
        last = items[-1]
        next_cursor = f"{as_epoch(last.get('ts')):.6f}:{last.get('id')}"
    return items, next_cursor