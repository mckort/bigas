from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from bigas.resources.product.create_release_notes.jira_client import (
    JiraClient,
    JiraConfig,
    JiraError,
    adf_to_plain_text,
    normalize_issue_key,
)
from bigas.tickets.constants import resolve_column_status, unknown_column_error

logger = logging.getLogger(__name__)


class UpdateTicketError(RuntimeError):
    pass


def _format_jira_error(exc: JiraError, *, issue_key: str) -> str:
    msg = str(exc)
    lower = msg.lower()
    if "404" in msg or "does not exist" in lower or "not found" in lower:
        return f"Issue {issue_key!r} not found or not accessible."
    if "401" in msg or "403" in msg or "authentication" in lower or "authorization" in lower:
        return (
            "Jira authentication or authorization failed. "
            "Check JIRA_EMAIL and JIRA_API_TOKEN."
        )
    return msg


def _result_from_ticket(updated: Dict[str, Any], *, key: str) -> Dict[str, Any]:
    from bigas.tickets.claims import claim_is_active

    title = updated.get("title") or updated.get("summary") or key
    owner = updated.get("assignee")
    claimed_by = str(updated.get("claimed_by") or "").strip() or None
    return {
        "ok": True,
        "key": updated.get("key") or key,
        "url": updated.get("url"),
        "title": title,
        "summary": title,
        "status": updated.get("status"),
        "description": updated.get("description") or "",
        "labels": updated.get("labels") or [],
        "reporter": updated.get("reporter"),
        "assignee": owner,
        "owner": owner,
        "implementer": claimed_by if claim_is_active(updated) else None,
        "claimed_by": claimed_by,
        "claim_expires_at": str(updated.get("claim_expires_at") or "").strip() or None,
        "up_next": bool(updated.get("up_next")),
        "source": "internal_board",
    }


def _jira_snapshot(
    client: JiraClient,
    *,
    key: str,
    base_url: str,
    resolved_status: Optional[str],
    written_description: Optional[str],
    written_labels: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Same keys as the internal-board payload, including unchanged fields.

    ``written_description`` is None when this call did not replace the body.
    ``written_labels`` is the list this call wrote, used when the re-read
    does not include labels. A failed re-read keeps the values this call
    wrote and still returns ``status``, ``description``, and ``labels``.
    """
    from bigas.tickets.labels import normalize_labels

    summary: Optional[str] = None
    status = resolved_status
    description = "" if written_description is None else written_description
    labels: List[str] = list(written_labels) if written_labels is not None else []
    try:
        issue = client.get_issue(
            key,
            fields=["summary", "status", "description", "labels"],
        )
    except JiraError as exc:
        logger.warning(
            "Updated Jira issue %s but could not re-read it: %s",
            key,
            exc,
        )
    else:
        fields: Dict[str, Any] = {}
        if isinstance(issue, dict):
            raw_fields = issue.get("fields")
            if isinstance(raw_fields, dict):
                fields = raw_fields
        fetched_summary = str(fields.get("summary") or "").strip()
        if fetched_summary:
            summary = fetched_summary
        status_field = fields.get("status")
        status_name = ""
        if isinstance(status_field, dict):
            status_name = str(status_field.get("name") or "").strip()
        if status_name:
            status = status_name
        if written_description is None:
            description = adf_to_plain_text(fields.get("description"))
        fetched_labels = fields.get("labels")
        if isinstance(fetched_labels, list):
            labels = normalize_labels(fetched_labels)
    root = (base_url or "").rstrip("/")
    title = summary or key
    return {
        "ok": True,
        "key": key,
        "url": f"{root}/browse/{key}" if root else None,
        "title": title,
        "summary": title,
        "status": status,
        "description": description or "",
        "labels": labels,
        "source": "jira",
    }


class UpdateTicketService:
    """Update board column and/or description on an existing ticket.

    The internal board and Jira both return ``status`` and ``description``
    (current values, including fields this call did not change).
    """

    def validate(
        self,
        *,
        issue_key: str,
        status: Optional[str] = None,
        description: Optional[str] = None,
        assignee_set: bool = False,
        up_next_set: bool = False,
        labels_set: bool = False,
    ) -> None:
        """Reject an update that cannot be applied, without writing.

        A missing card is not an error here. Callers that auto-claim report
        not-found themselves, and ``update`` still does when the card is gone.
        Unknown columns, disallowed Objective transitions, and an empty
        payload fail here so a claim is not taken for a request that will
        be rejected.
        """
        key = normalize_issue_key(issue_key)
        if not key:
            raise UpdateTicketError("issue_key is required")
        raw_status = str(status or "").strip()
        has_description = description is not None
        if (
            not raw_status
            and not has_description
            and not assignee_set
            and not up_next_set
            and not labels_set
        ):
            raise UpdateTicketError(
                "status, description, assignee, up_next, or labels is required"
            )

        from bigas.tickets.config import use_internal_board
        from bigas.tickets.store import get_ticket_store

        ticket = get_ticket_store().get_ticket_by_key(key)
        if use_internal_board() or ticket:
            if not ticket or not raw_status:
                return
            board = get_ticket_store().get_board(ticket.get("board_id") or "")
            proj = (board or {}).get("project_key") or ticket.get("project_key")
            resolved = resolve_column_status(raw_status, project_key=proj)
            if not resolved:
                raise UpdateTicketError(unknown_column_error(raw_status, project_key=proj))
            from bigas.okr.model import objective_terminal_block_reason

            blocked = objective_terminal_block_reason(ticket, resolved)
            if blocked:
                raise UpdateTicketError(blocked)
            return

        if up_next_set:
            raise UpdateTicketError("up_next is only supported on the internal board")

    def update(
        self,
        *,
        issue_key: str,
        status: Optional[str] = None,
        description: Optional[str] = None,
        assignee: Any = None,
        assignee_set: bool = False,
        up_next: Optional[bool] = None,
        up_next_set: bool = False,
        labels: Optional[List[Any]] = None,
        add_labels: Optional[List[Any]] = None,
        remove_labels: Optional[List[Any]] = None,
        labels_set: bool = False,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.validate(
            issue_key=issue_key,
            status=status,
            description=description,
            assignee_set=assignee_set,
            up_next_set=up_next_set,
            labels_set=labels_set,
        )
        key = normalize_issue_key(issue_key)
        raw_status = str(status or "").strip()
        has_description = description is not None

        from bigas.tickets.config import use_internal_board
        from bigas.tickets.store import get_ticket_store

        ticket = get_ticket_store().get_ticket_by_key(key)
        if use_internal_board() or ticket:
            from bigas.tickets.service import TicketService

            svc = TicketService()
            updated: Optional[Dict[str, Any]] = None
            try:
                if raw_status:
                    updated = svc.set_status(key, raw_status, user_id=user_id)
                if has_description:
                    updated = svc.set_description(
                        key,
                        str(description or ""),
                        user_id=user_id,
                    )
                if (assignee_set or up_next_set or labels_set) and ticket:
                    board = svc._store.get_board(ticket.get("board_id") or "")
                    from bigas.tickets.service import _sync_user_id

                    owner_id = user_id or (board or {}).get("user_id") or _sync_user_id()
                    fields: Dict[str, Any] = {}
                    if assignee_set:
                        fields["assignee"] = assignee
                    if up_next_set:
                        fields["up_next"] = bool(up_next)
                    if labels_set:
                        from bigas.tickets.labels import apply_label_delta, resolve_ticket_labels

                        current = resolve_ticket_labels(ticket)
                        next_labels = apply_label_delta(
                            current,
                            labels=labels,
                            add_labels=add_labels,
                            remove_labels=remove_labels,
                        )
                        fields["labels"] = next_labels
                    updated = svc.update_ticket(
                        ticket["ticket_id"],
                        user_id=owner_id,
                        **fields,
                    )
            except ValueError as exc:
                raise UpdateTicketError(str(exc)) from exc
            if not updated:
                raise UpdateTicketError(f"Ticket {key} not found")
            return _result_from_ticket(updated, key=key)

        if up_next_set:
            raise UpdateTicketError("up_next is only supported on the internal board")

        from bigas.portfolio import project_key_from_issue_key
        from bigas.tickets.labels import apply_label_delta, normalize_labels

        proj = project_key_from_issue_key(key)
        resolved_status: Optional[str] = None
        written_labels: Optional[List[str]] = None
        try:
            config = JiraConfig.from_env()
            client = JiraClient(config)
            if raw_status:
                resolved_status = resolve_column_status(raw_status, project_key=proj) or raw_status
                client.transition_issue(key, to_status_name=resolved_status)
            if has_description:
                client.update_description(key, str(description or ""))
            if labels_set:
                issue = client.get_issue(key, fields=["labels"])
                fields = issue.get("fields") if isinstance(issue, dict) else {}
                if not isinstance(fields, dict):
                    fields = {}
                current = normalize_labels(fields.get("labels"))
                next_labels = apply_label_delta(
                    current,
                    labels=labels,
                    add_labels=add_labels,
                    remove_labels=remove_labels,
                )
                client.update_labels(key, next_labels)
                written_labels = next_labels
        except JiraError as exc:
            raise UpdateTicketError(_format_jira_error(exc, issue_key=key)) from exc
        else:
            return _jira_snapshot(
                client,
                key=key,
                base_url=config.base_url,
                resolved_status=resolved_status,
                written_description=str(description or "") if has_description else None,
                written_labels=written_labels,
            )
