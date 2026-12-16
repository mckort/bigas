"""Subset JQL matching for the internal Bigas board (no Jira Cloud required)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

from bigas.tickets.actors import actor_matches_filter
from bigas.tickets.claims import claim_is_active, ticket_is_unclaimed
from bigas.tickets.labels import resolve_ticket_labels
from bigas.tickets.service import ticket_url
from bigas.tickets.store import get_ticket_store

from .service import SearchJiraError, extract_jql_project_keys

_ORDER_BY_RE = re.compile(r"\bORDER\s+BY\b", re.IGNORECASE)
_TEXT_RE = re.compile(
    r"""\b(?:text|summary|description)\s*~\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
_TYPE_RE = re.compile(
    r"""\b(?:type|issuetype)\s*=\s*["']?([A-Za-z]+)["']?""",
    re.IGNORECASE,
)
_STATUS_QUOTED_RE = re.compile(
    r"""\bstatus\s*=\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
_STATUS_BARE_RE = re.compile(
    r"""\bstatus\s*=\s*([A-Za-z]+(?:\s+[A-Za-z]+)?)(?=\s+(?:AND|OR|ORDER)\b|$)""",
    re.IGNORECASE,
)
_STATUS_CAT_RE = re.compile(
    r"""\bstatusCategory\s*(=|!=)\s*["']?([A-Za-z]+(?:\s+[A-Za-z]+)?)["']?(?=\s+(?:AND|OR|ORDER)\b|$)""",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"""\b(created|updated|resolved|resolutiondate)\s*>=\s*["']?(-?\d+d|\d{4}-\d{2}-\d{2})["']?""",
    re.IGNORECASE,
)
_LABEL_EQ_RE = re.compile(
    r"""\blabels\s*=\s*["']?([A-Za-z0-9._-]+)["']?""",
    re.IGNORECASE,
)
_LABEL_IN_RE = re.compile(
    r"""\blabels\s+in\s*\(([^)]+)\)""",
    re.IGNORECASE,
)
_UP_NEXT_RE = re.compile(
    r"""\bup_next\s*=\s*["']?(true|false|yes|no|1|0)["']?""",
    re.IGNORECASE,
)
# Quoted names keep their spaces; a bare value is one token.
_ASSIGNEE_RE = re.compile(
    r"""\bassignee\s*=\s*(?:"([^"]+)"|'([^']+)'|(\S+))""",
    re.IGNORECASE,
)
_REPORTER_RE = re.compile(
    r"""\breporter\s*=\s*(?:"([^"]+)"|'([^']+)'|(\S+))""",
    re.IGNORECASE,
)

_DONE_STATUSES = frozenset({"done"})
_TODO_STATUSES = frozenset({"to do", "todo", "backlog"})


def _actor_clause_value(match: Optional[re.Match]) -> Optional[str]:
    """Return the quoted or bare value from an assignee/reporter clause."""
    if match is None:
        return None
    for group in match.groups():
        if group and group.strip():
            return group.strip()
    return None


def _strip_order_by(jql: str) -> str:
    match = _ORDER_BY_RE.search(jql or "")
    if not match:
        return (jql or "").strip()
    return (jql or "")[: match.start()].strip()


def _parse_date_token(raw: str) -> datetime:
    token = (raw or "").strip()
    now = datetime.now(timezone.utc)
    if re.fullmatch(r"-?\d+d", token, re.IGNORECASE):
        days = abs(int(token[:-1]))
        return now - timedelta(days=max(1, days))
    try:
        parsed = datetime.strptime(token[:10], "%Y-%m-%d")
    except ValueError as exc:
        raise SearchJiraError(f"Invalid date in JQL: {token}") from exc
    return parsed.replace(tzinfo=timezone.utc)


def parse_internal_filters(jql: str) -> Dict[str, Any]:
    """Extract a conjunctive subset of JQL that the internal board can apply."""
    body = _strip_order_by(jql)
    filters: Dict[str, Any] = {
        "text": None,
        "issue_type": None,
        "status": None,
        "status_category": None,
        "status_category_not": False,
        "since": {},
        "labels": [],
        "up_next": None,
        "assignee": None,
        "reporter": None,
        "project_keys": extract_jql_project_keys(body),
    }
    text = _TEXT_RE.search(body)
    if text:
        filters["text"] = text.group(1).strip().lower()
    itype = _TYPE_RE.search(body)
    if itype:
        filters["issue_type"] = itype.group(1).strip()
    status = _STATUS_QUOTED_RE.search(body) or _STATUS_BARE_RE.search(body)
    if status:
        filters["status"] = status.group(1).strip()
    cat = _STATUS_CAT_RE.search(body)
    if cat:
        filters["status_category_not"] = cat.group(1) == "!="
        filters["status_category"] = cat.group(2).strip()
    for match in _DATE_RE.finditer(body):
        field = match.group(1).lower()
        if field == "resolutiondate":
            field = "resolved"
        filters["since"][field] = _parse_date_token(match.group(2))
    labels: List[str] = []
    eq = _LABEL_EQ_RE.search(body)
    if eq:
        labels.append(eq.group(1).strip().lower())
    inn = _LABEL_IN_RE.search(body)
    if inn:
        for part in inn.group(1).split(","):
            token = part.strip().strip("\"'").lower()
            if token:
                labels.append(token)
    filters["labels"] = labels
    up_next = _UP_NEXT_RE.search(body)
    if up_next:
        token = up_next.group(1).strip().lower()
        filters["up_next"] = token in {"true", "yes", "1"}
    filters["assignee"] = _actor_clause_value(_ASSIGNEE_RE.search(body))
    filters["reporter"] = _actor_clause_value(_REPORTER_RE.search(body))
    return filters


def _status_category(status: str) -> str:
    lower = (status or "").strip().lower()
    if lower in _DONE_STATUSES:
        return "done"
    if lower in _TODO_STATUSES:
        return "to do"
    return "in progress"


def _serialize_datetime(raw: Any) -> Any:
    if isinstance(raw, datetime):
        return raw.isoformat()
    return raw


def _ticket_stamp(ticket: Dict[str, Any], field: str) -> Optional[datetime]:
    raw = None
    if field == "created":
        raw = ticket.get("created_at")
    elif field == "updated":
        raw = ticket.get("updated_at") or ticket.get("created_at")
    elif field == "resolved":
        raw = ticket.get("done_at")
    if raw is None:
        return None
    if isinstance(raw, datetime):
        parsed = raw
    else:
        text = str(raw).strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def ticket_matches_filters(ticket: Dict[str, Any], filters: Dict[str, Any]) -> bool:
    status = str(ticket.get("status") or "").strip()
    if filters.get("status") and status.lower() != str(filters["status"]).strip().lower():
        return False
    cat = filters.get("status_category")
    if cat:
        wanted = _status_category(cat)
        actual = _status_category(status)
        matches = actual == wanted
        if filters.get("status_category_not"):
            matches = not matches
        if not matches:
            return False
    itype = filters.get("issue_type")
    if itype and str(ticket.get("issue_type") or "").strip().lower() != itype.lower():
        return False
    needle = filters.get("text")
    if needle:
        hay = f"{ticket.get('title') or ''} {ticket.get('description') or ''}".lower()
        if needle not in hay:
            return False
    wanted_labels = filters.get("labels") or []
    if wanted_labels:
        have = {str(label).strip().lower() for label in resolve_ticket_labels(ticket)}
        if not have.intersection(wanted_labels):
            return False
    if filters.get("up_next") is not None:
        if bool(ticket.get("up_next")) != bool(filters["up_next"]):
            return False
    for field, cutoff in (filters.get("since") or {}).items():
        stamp = _ticket_stamp(ticket, field)
        if stamp is None or stamp < cutoff:
            return False
    assignee = filters.get("assignee")
    if assignee and not actor_matches_filter(ticket.get("assignee"), assignee):
        return False
    reporter = filters.get("reporter")
    if reporter and not actor_matches_filter(ticket.get("reporter"), reporter):
        return False
    if filters.get("unclaimed_only") and not ticket_is_unclaimed(ticket):
        return False
    return True


def compact_internal_ticket(ticket: Dict[str, Any], *, project_key: str = "") -> Dict[str, Any]:
    key = str(ticket.get("key") or "").strip().upper()
    proj = (project_key or ticket.get("project_key") or "").strip().upper()
    claimed_by = str(ticket.get("claimed_by") or "").strip() or None
    return {
        "key": key,
        "summary": str(ticket.get("title") or key).strip(),
        "issue_type": str(ticket.get("issue_type") or "Task").strip() or "Task",
        "status": str(ticket.get("status") or "").strip(),
        "project_key": proj,
        "url": ticket_url(key) if key else "",
        "labels": resolve_ticket_labels(ticket),
        "up_next": bool(ticket.get("up_next")),
        "created": _serialize_datetime(ticket.get("created_at")),
        "updated": _serialize_datetime(ticket.get("updated_at")),
        "done_at": _serialize_datetime(ticket.get("done_at")),
        "reporter": ticket.get("reporter"),
        "assignee": ticket.get("assignee"),
        "owner": ticket.get("assignee"),
        "claimed_by": claimed_by,
        "implementer": claimed_by if claim_is_active(ticket) else None,
        "claim_expires_at": str(ticket.get("claim_expires_at") or "").strip() or None,
    }


def search_internal_board(
    *,
    jql: str,
    allowed_keys: Sequence[str],
    max_results: int,
    scope_project_keys: Optional[Sequence[str]] = None,
    assignee: Optional[str] = None,
    reporter: Optional[str] = None,
    unclaimed_only: bool = False,
) -> Dict[str, Any]:
    filters = parse_internal_filters(jql)
    if assignee:
        filters["assignee"] = assignee.strip()
    if reporter:
        filters["reporter"] = reporter.strip()
    if unclaimed_only:
        filters["unclaimed_only"] = True
    allowed = [k.strip().upper() for k in allowed_keys if str(k).strip()]
    if scope_project_keys is not None:
        projects = [k.strip().upper() for k in scope_project_keys if str(k).strip()]
    else:
        mentioned = filters.get("project_keys") or []
        if mentioned:
            unknown = [k for k in mentioned if k not in set(allowed)]
            if unknown:
                raise SearchJiraError(
                    "JQL references projects outside the portfolio: "
                    + ", ".join(unknown)
                    + ". Allowed: "
                    + ", ".join(allowed)
                )
            projects = mentioned
        else:
            projects = allowed
    store = get_ticket_store()
    rows: List[Dict[str, Any]] = []
    for key in projects:
        for ticket in store.list_tickets_by_project(key):
            if not ticket_matches_filters(ticket, filters):
                continue
            compact = compact_internal_ticket(ticket, project_key=key)
            if compact.get("key"):
                rows.append(compact)
    rows.sort(key=lambda row: str(row.get("updated") or row.get("created") or ""), reverse=True)
    issues = rows[: max(1, int(max_results))]
    return {
        "ok": True,
        "jql": jql,
        "source": "internal_board",
        "issues": issues,
        "count": len(issues),
    }
