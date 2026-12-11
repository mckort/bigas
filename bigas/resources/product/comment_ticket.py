from __future__ import annotations

from typing import Dict, Optional

from bigas.resources.product.create_release_notes.jira_client import (
    JiraClient,
    JiraConfig,
    JiraError,
    normalize_issue_key,
)
from bigas.resources.product.update_ticket import _format_jira_error


class CommentTicketError(RuntimeError):
    pass


class CommentTicketService:
    def comment(
        self,
        *,
        issue_key: str,
        comment: str,
        author_name: Optional[str] = None,
        author_id: Optional[str] = None,
    ) -> Dict[str, object]:
        key = normalize_issue_key(issue_key)
        body = str(comment or "").strip()
        if not key:
            raise CommentTicketError("issue_key is required")
        if not body:
            raise CommentTicketError("comment is required")

        from bigas.tickets.config import use_internal_board
        from bigas.tickets.store import get_ticket_store

        stored = get_ticket_store().get_ticket_by_key(key)
        if use_internal_board() or stored:
            if not stored:
                raise CommentTicketError(f"Ticket {key} not found")
            from bigas.tickets.service import TicketService

            saved = TicketService().add_comment(
                stored["ticket_id"],
                body=body,
                author_name=author_name,
                author_id=author_id,
            )
            if not saved:
                raise CommentTicketError("Could not add comment")
            from bigas.tickets.service import ticket_url

            return {
                "ok": True,
                "key": key,
                "url": ticket_url(key),
                "comment": saved,
                "comment_preview": body[:200],
                "source": "internal_board",
            }

        try:
            config = JiraConfig.from_env()
            client = JiraClient(config)
            client.add_comment(key, body)
        except JiraError as exc:
            raise CommentTicketError(_format_jira_error(exc, issue_key=key)) from exc
        return {
            "ok": True,
            "key": key,
            "url": f"{config.base_url.rstrip('/')}/browse/{key}",
            "comment_preview": body[:200],
            "source": "jira",
        }