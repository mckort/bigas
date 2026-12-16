"""Business logic for internal ticket boards."""
from __future__ import annotations

import logging
import os
import threading
from typing import Any, Dict, List, Optional

import requests

from bigas.tickets.constants import (
    AI_TRIGGER_STATUSES,
    columns_for_board,
    resolve_column_status,
    unknown_column_error,
)
from bigas.tickets.dedup import find_open_duplicate_ticket
from bigas.tickets.labels import resolve_ticket_labels
from bigas.tickets.store import get_ticket_store

logger = logging.getLogger(__name__)

SYNC_USER_ENV = "BIGAS_EMAIL_SYNC_USER_EMAIL"


def _sync_user_id() -> str:
    """User id for agent-created tickets (first admin or dev-user)."""
    from bigas.chat.db import get_chat_store

    email = (
        os.environ.get(SYNC_USER_ENV)
        or os.environ.get("CHAT_ADMIN_EMAILS", "").split(",")[0].strip()
        or "dev@localhost"
    )
    store = get_chat_store()
    user = store.find_user_by_email(email)
    if user:
        return user["uid"]
    return "dev-user"


def _should_run_interpretation_inline() -> bool:
    """Run screenshot interpretation inline in tests."""
    try:
        from flask import current_app, has_app_context

        if has_app_context() and current_app.config.get("TESTING"):
            return True
    except Exception:
        pass
    return False


def ticket_url(key: str) -> str:
    return f"/board?ticket={key}"


def _ticket_automation_worker_url() -> str:
    """Loopback only — do not use public SERVER_URL (e.g. https://bigas.me)."""
    port = (os.environ.get("PORT") or "8080").strip() or "8080"
    return f"http://127.0.0.1:{port}/api/tickets/automation-worker"


def _request_authorization() -> str:
    try:
        from flask import has_request_context, request

        if has_request_context():
            return (request.headers.get("Authorization") or "").strip()
    except Exception:
        pass
    return ""


def _ticket_automation_dispatch_headers() -> Dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "bigas-core/1.0 (ticket-automation-worker)",
    }
    auth = _request_authorization()
    if auth:
        headers["Authorization"] = auth
    return headers


def _should_run_automation_inline() -> bool:
    """Skip HTTP dispatch in tests, or when there is no logged-in request to forward."""
    try:
        from flask import current_app, has_app_context

        if has_app_context() and current_app.config.get("TESTING"):
            return True
    except Exception:
        pass
    return not _request_authorization()


def run_ticket_status_automation(
    ticket: Dict[str, Any],
    *,
    old_status: str,
    new_status: str,
    project_key: str,
) -> None:
    """Run AI automation and Done-side effects for a status change."""
    service = TicketService()
    try:
        if new_status in AI_TRIGGER_STATUSES:
            from bigas.tickets.automation import InternalTicketAutomation

            InternalTicketAutomation().handle_status_change(
                issue_key=ticket.get("key") or "",
                to_status=new_status,
                from_status=old_status,
                project_key=project_key,
            )
        elif new_status == "Done" and not ticket.get("done_processed"):
            service._handle_done(ticket, project_key=project_key)
    except Exception as exc:
        logger.exception(
            "Ticket automation failed for %s → %s",
            ticket.get("key"),
            new_status,
        )
        # Safety net: claim/handler bugs used to leave AI columns silent.
        key = (ticket.get("key") or "").strip()
        if key and new_status in AI_TRIGGER_STATUSES:
            try:
                from bigas.resources.product.jira_automation.config import (
                    BIGAS_COMMENT_MARKER,
                )
                from bigas.tickets.jira_adapter import TicketJiraAdapter

                TicketJiraAdapter().add_comment(
                    key,
                    f"{BIGAS_COMMENT_MARKER} Automation error: {exc}",
                )
            except Exception:
                logger.warning(
                    "Failed to post automation error comment on %s",
                    key,
                    exc_info=True,
                )


def dispatch_ticket_status_automation(
    ticket: Dict[str, Any],
    *,
    old_status: str,
    new_status: str,
    project_key: str,
) -> None:
    """Dispatch status automation via loopback HTTP so Cloud Run allocates CPU."""
    payload = {
        "ticket_id": ticket.get("ticket_id") or "",
        "issue_key": ticket.get("key") or "",
        "old_status": old_status,
        "new_status": new_status,
        "project_key": project_key,
        "done_processed": bool(ticket.get("done_processed")),
    }
    if _should_run_automation_inline():
        run_ticket_status_automation(
            ticket,
            old_status=old_status,
            new_status=new_status,
            project_key=project_key,
        )
        return

    try:
        requests.post(
            _ticket_automation_worker_url(),
            json=payload,
            headers=_ticket_automation_dispatch_headers(),
            timeout=(10, 1),
        )
    except requests.exceptions.ReadTimeout:
        return
    except (
        requests.exceptions.ConnectionError,
        requests.exceptions.ConnectTimeout,
    ) as e:
        logger.warning(
            "Ticket automation worker dispatch failed for %s; running inline: %s",
            ticket.get("key"),
            e,
        )
        run_ticket_status_automation(
            ticket,
            old_status=old_status,
            new_status=new_status,
            project_key=project_key,
        )
    except requests.exceptions.RequestException as e:
        logger.warning(
            "Ticket automation worker dispatch failed for %s: %s",
            ticket.get("key"),
            e,
        )


def comment_author_name(user: Optional[Dict[str, Any]]) -> str:
    if not user:
        return "Someone"
    email = (user.get("email") or "").strip()
    if "@" in email:
        return email.split("@", 1)[0]
    if email:
        return email
    return (user.get("uid") or "Someone").strip() or "Someone"


def ticket_to_api(ticket: Dict[str, Any], *, include_comments: bool = True) -> Dict[str, Any]:
    from bigas.tickets.actors import normalize_ticket_actors
    from bigas.tickets.claims import claim_display_name, claim_is_active
    from bigas.tickets.review import infer_agent_url, normalize_review

    ticket = normalize_ticket_actors(ticket)
    key = ticket.get("key") or ""
    comments = list(ticket.get("comments") or [])
    attachments = list(ticket.get("attachments") or [])
    labels = resolve_ticket_labels(ticket)
    claimed_by = str(ticket.get("claimed_by") or "").strip()
    # Expired leases keep claimed_by on the document. Implementer is only the
    # holder of a lease that has not expired.
    implementer = claimed_by if claim_is_active(ticket) else None
    assignee = ticket.get("assignee")
    payload = {
        **ticket,
        "labels": labels,
        "marketing": any(label == "marketing" for label in labels),
        "up_next": bool(ticket.get("up_next")),
        "url": ticket_url(key),
        "summary": ticket.get("title") or key,
        "agent_url": infer_agent_url(ticket),
        "review": normalize_review(ticket.get("review")),
        # Owner is stored as assignee; Implementer is the active claim holder.
        "owner": assignee,
        "assignee": assignee,
        "implementer": implementer,
        "claimed_by_label": claim_display_name(claimed_by, ticket=ticket) if implementer else "",
    }
    if include_comments:
        payload["comments"] = comments
        payload["attachments"] = attachments
    else:
        payload.pop("comments", None)
        payload.pop("attachments", None)
        payload["comment_count"] = len(comments)
        payload["attachment_count"] = len(attachments)
    return payload


class TicketService:
    def __init__(self) -> None:
        self._store = get_ticket_store()

    def list_boards(self, user_id: str) -> List[Dict[str, Any]]:
        boards = self._store.ensure_default_boards(user_id)
        return [
            {
                **b,
                "columns": columns_for_board(project_key=b.get("project_key")),
                "workflow_enabled": bool(b.get("project_key")),
            }
            for b in boards
        ]

    def create_board(
        self,
        user_id: str,
        *,
        name: str,
        project_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        board = self._store.create_board(user_id, name=name, project_key=project_key)
        return {
            **board,
            "columns": columns_for_board(project_key=board.get("project_key")),
            "workflow_enabled": bool(board.get("project_key")),
        }

    def delete_board(self, board_id: str, *, user_id: str) -> bool:
        tickets = self._store.list_tickets(board_id, user_id=user_id)
        if not self._store.delete_board(board_id, user_id=user_id):
            return False
        for ticket in tickets:
            self._delete_ticket_attachment_blobs(ticket)
        return True

    def delete_ticket(self, ticket_id: str, *, user_id: str, delete_children: bool = False) -> bool:
        ticket = self._store.get_ticket(ticket_id)
        if not ticket:
            return False
        board = self._store.get_board(ticket.get("board_id") or "")
        if board and board.get("user_id") != user_id:
            return False
        parent_key = (ticket.get("key") or "").strip().upper()
        children = list(self._store.list_tickets_for_parent(parent_key) if parent_key else [])
        if not self._store.delete_ticket(ticket_id, user_id=user_id):
            return False
        self._delete_ticket_attachment_blobs(ticket)
        if delete_children:
            for child in children:
                child_id = child.get("ticket_id") or ""
                if child_id:
                    self.delete_ticket(child_id, user_id=user_id, delete_children=False)
        else:
            for child in children:
                child_id = child.get("ticket_id") or ""
                if child_id:
                    self._store.update_ticket(
                        child_id,
                        user_id=user_id,
                        parent_key="",
                        parent_kr_id="",
                    )
        return True

    def _delete_ticket_attachment_blobs(self, ticket: Dict[str, Any]) -> None:
        from bigas.tickets.attachments import delete_attachment_blobs

        delete_attachment_blobs(list(ticket.get("attachments") or []))

    def list_tickets(
        self,
        board_id: str,
        *,
        user_id: str,
        updated_since: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        tickets = self._store.list_tickets(
            board_id, user_id=user_id, updated_since=updated_since
        )
        return [ticket_to_api(ticket, include_comments=False) for ticket in tickets]

    def add_comment(
        self,
        ticket_id: str,
        *,
        body: str,
        author_name: Optional[str] = None,
        author_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        return self._store.add_comment(
            ticket_id,
            body,
            author_name=author_name,
            author_id=author_id,
        )

    def add_attachment(
        self,
        ticket_id: str,
        *,
        filename: str,
        content_type: Optional[str],
        data: bytes,
        uploaded_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        from bigas.tickets.attachments import (
            AttachmentError,
            IMAGE_MIME_TYPES,
            attachment_blob_name,
            build_attachment_record,
            extract_attachment_text,
            get_attachment_blob_store,
            validate_upload,
        )

        ticket = self._store.get_ticket(ticket_id)
        if not ticket:
            raise AttachmentError("Ticket not found")
        existing = list(ticket.get("attachments") or [])
        safe_name, mime = validate_upload(
            filename=filename,
            content_type=content_type,
            size_bytes=len(data or b""),
            existing_count=len(existing),
        )
        defer_image_llm = mime in IMAGE_MIME_TYPES and not _should_run_interpretation_inline()
        extracted = extract_attachment_text(
            data=data,
            filename=safe_name,
            content_type=mime,
            defer_image_llm=defer_image_llm,
        )
        record = build_attachment_record(
            filename=safe_name,
            content_type=mime,
            size_bytes=len(data),
            storage_path="",
            extracted_text=extracted,
            uploaded_by=uploaded_by,
        )
        path = attachment_blob_name(ticket_id, record["id"], safe_name)
        record["storage_path"] = path
        blobs = get_attachment_blob_store()
        blobs.put(path, data, mime)
        saved = self._store.add_attachment(ticket_id, record)
        if not saved:
            blobs.delete(path)
            raise AttachmentError("Could not save attachment")
        if defer_image_llm:
            self._dispatch_attachment_interpretation(
                ticket_id=ticket_id,
                attachment_id=record["id"],
                data=data,
                filename=safe_name,
                content_type=mime,
            )
        return saved

    def _dispatch_attachment_interpretation(
        self,
        *,
        ticket_id: str,
        attachment_id: str,
        data: bytes,
        filename: str,
        content_type: str,
    ) -> None:
        thread = threading.Thread(
            target=self._interpret_attachment_background,
            kwargs={
                "ticket_id": ticket_id,
                "attachment_id": attachment_id,
                "data": data,
                "filename": filename,
                "content_type": content_type,
            },
            daemon=True,
        )
        thread.start()

    def _interpret_attachment_background(
        self,
        *,
        ticket_id: str,
        attachment_id: str,
        data: bytes,
        filename: str,
        content_type: str,
    ) -> None:
        from bigas.tickets.attachments import clip_extracted_text, describe_image, _image_fallback

        try:
            extracted = clip_extracted_text(
                describe_image(data, content_type, filename),
            )
            self._store.update_attachment(
                ticket_id,
                attachment_id,
                extracted_text=extracted,
            )
        except Exception:
            logger.warning(
                "Background screenshot interpretation failed for ticket %s attachment %s",
                ticket_id,
                attachment_id,
                exc_info=True,
            )
            try:
                failure_text = clip_extracted_text(
                    _image_fallback(filename, "interpretation failed"),
                )
                self._store.update_attachment(
                    ticket_id,
                    attachment_id,
                    extracted_text=failure_text,
                )
            except Exception:
                logger.warning(
                    "Could not mark attachment interpretation failure for ticket %s attachment %s",
                    ticket_id,
                    attachment_id,
                    exc_info=True,
                )

    def delete_attachment(self, ticket_id: str, attachment_id: str) -> Optional[Dict[str, Any]]:
        from bigas.tickets.attachments import get_attachment_blob_store

        removed = self._store.remove_attachment(ticket_id, attachment_id)
        if not removed:
            return None
        path = (removed.get("storage_path") or "").strip()
        if path:
            get_attachment_blob_store().delete(path)
        return removed

    def get_attachment_bytes(
        self,
        ticket_id: str,
        attachment_id: str,
    ) -> Optional[tuple]:
        from bigas.tickets.attachments import get_attachment_blob_store

        items = self._store.list_attachments(ticket_id)
        record = next((a for a in items if (a.get("id") or "") == attachment_id), None)
        if not record:
            return None
        path = (record.get("storage_path") or "").strip()
        if not path:
            return None
        data = get_attachment_blob_store().get(path)
        if data is None:
            return None
        return record, data

    def create_ticket(
        self,
        board_id: str,
        *,
        user_id: Optional[str] = None,
        title: str,
        description: str = "",
        status: str = "To Do",
        issue_type: str = "Task",
        assignee: Any = None,
        reporter: Any = None,
        fix_version: Optional[str] = None,
        marketing: bool = False,
        labels: Optional[List[Any]] = None,
        parent_key: Optional[str] = None,
        parent_kr_id: Optional[str] = None,
        thread_id: Optional[str] = None,
        key: Optional[str] = None,
        key_results: Optional[List[Any]] = None,
        okr_cycle: Optional[str] = None,
        okr_owner: Optional[str] = None,
        okr_briefing: Optional[str] = None,
        okr_phase: Optional[str] = None,
        start_automation: bool = True,
    ) -> Dict[str, Any]:
        ticket = self._store.create_ticket(
            board_id,
            title=title,
            description=description,
            status=status,
            issue_type=issue_type,
            assignee=assignee,
            reporter=reporter,
            fix_version=fix_version,
            marketing=marketing,
            labels=labels,
            parent_key=parent_key,
            parent_kr_id=parent_kr_id,
            thread_id=thread_id,
            user_id=user_id,
            key=key,
            key_results=key_results,
            okr_cycle=okr_cycle,
            okr_owner=okr_owner,
            okr_briefing=okr_briefing,
            okr_phase=okr_phase,
        )
        if start_automation:
            self._maybe_dispatch_create_automation(ticket)
            refreshed = self._store.get_ticket(ticket["ticket_id"])
            if refreshed:
                ticket = refreshed
        return ticket_to_api(ticket)

    def update_ticket(
        self,
        ticket_id: str,
        *,
        user_id: str,
        previous_status: Optional[str] = None,
        **fields: Any,
    ) -> Optional[Dict[str, Any]]:
        existing = self._store.get_ticket(ticket_id)
        if not existing:
            return None
        old_status = previous_status or existing.get("status")
        ticket = self._store.update_ticket(ticket_id, user_id=user_id, **fields)
        if not ticket:
            return None
        new_status = ticket.get("status")
        if new_status and new_status != old_status:
            self._on_status_change(ticket, old_status=old_status or "", new_status=new_status)
            ticket = self._store.get_ticket(ticket_id) or ticket
        return ticket_to_api(ticket)

    def create_ticket_for_project(
        self,
        project_key: str,
        *,
        title: str,
        description: str,
        issue_type: str = "Task",
        marketing: bool = False,
        labels: Optional[List[Any]] = None,
        parent_key: Optional[str] = None,
        parent_kr_id: Optional[str] = None,
        user_id: Optional[str] = None,
        assignee: Any = None,
        reporter: Any = None,
        key: Optional[str] = None,
        status: str = "To Do",
        git_ref: Optional[str] = None,
        start_automation: bool = True,
    ) -> Dict[str, Any]:
        uid = user_id or _sync_user_id()
        project_key = (project_key or "").strip().upper()
        board = self._store.find_board_for_project(project_key, uid)
        if not board:
            from bigas.portfolio import board_name_for_project

            board = self._store.create_board(
                uid,
                name=board_name_for_project(project_key),
                project_key=project_key,
            )
        from bigas.tickets.releases import fix_version_for_new_ticket

        resolved = (status or "").strip() or "To Do"
        if resolved != "To Do":
            mapped = resolve_column_status(resolved, project_key=project_key)
            if not mapped:
                raise ValueError(unknown_column_error(resolved, project_key=project_key))
            resolved = mapped
        if not (key or "").strip():
            existing = find_open_duplicate_ticket(
                self._store.list_tickets_by_project(
                    project_key,
                    issue_type=issue_type,
                ),
                title=title,
                issue_type=issue_type,
            )
            if existing:
                logger.info(
                    "Reusing open ticket %s instead of creating a duplicate title",
                    existing.get("key"),
                )
                reused = ticket_to_api(existing)
                reused["reused"] = True
                return reused
        ticket = self._store.create_ticket(
            board["board_id"],
            title=title,
            description=description,
            issue_type=issue_type,
            marketing=marketing,
            labels=labels,
            parent_key=parent_key,
            parent_kr_id=parent_kr_id,
            user_id=uid,
            assignee=assignee,
            reporter=reporter,
            key=key,
            status=resolved,
            fix_version=fix_version_for_new_ticket(project_key, git_ref=git_ref),
        )
        if start_automation:
            self._maybe_dispatch_create_automation(ticket)
            refreshed = self._store.get_ticket(ticket["ticket_id"])
            if refreshed:
                ticket = refreshed
        return ticket_to_api(ticket)

    def set_status(
        self,
        issue_key: str,
        status: str,
        *,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Move a ticket to a board column. Accepts aliases like 'Final Review'."""
        key = (issue_key or "").strip().upper()
        raw = (status or "").strip()
        if not key:
            raise ValueError("issue_key is required")
        if not raw:
            raise ValueError("status is required")
        ticket = self._store.get_ticket_by_key(key)
        if not ticket:
            raise ValueError(f"Ticket {key} not found")
        board = self._store.get_board(ticket.get("board_id") or "")
        proj = (board or {}).get("project_key") or ticket.get("project_key")
        resolved = resolve_column_status(raw, project_key=proj)
        if not resolved:
            raise ValueError(unknown_column_error(raw, project_key=proj))
        old_status = ticket.get("status") or ""
        if resolved == old_status:
            return ticket_to_api(ticket)
        actor = user_id or (board or {}).get("user_id") or _sync_user_id()
        updated = self.update_ticket(
            ticket["ticket_id"],
            user_id=actor,
            previous_status=old_status,
            status=resolved,
        )
        if not updated:
            raise ValueError(f"Ticket {key} not found")
        return updated

    def set_description(
        self,
        issue_key: str,
        description: str,
        *,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Replace the ticket description (markdown)."""
        key = (issue_key or "").strip().upper()
        if not key:
            raise ValueError("issue_key is required")
        ticket = self._store.get_ticket_by_key(key)
        if not ticket:
            raise ValueError(f"Ticket {key} not found")
        board = self._store.get_board(ticket.get("board_id") or "")
        actor = user_id or (board or {}).get("user_id") or _sync_user_id()
        updated = self.update_ticket(
            ticket["ticket_id"],
            user_id=actor,
            description=description if description is not None else "",
        )
        if not updated:
            raise ValueError(f"Ticket {key} not found")
        return updated

    def transition_to_next(self, issue_key: str) -> Dict[str, Any]:
        from bigas.tickets.jira_adapter import TicketJiraAdapter

        adapter = TicketJiraAdapter()
        result = adapter.transition_issue_to_next(issue_key)
        ticket = self._store.get_ticket_by_key(issue_key)
        if ticket:
            self._on_status_change(
                ticket,
                old_status=result.get("previous_status") or "",
                new_status=result.get("new_status") or "",
            )
        return result

    def _on_status_change(
        self,
        ticket: Dict[str, Any],
        *,
        old_status: str,
        new_status: str,
    ) -> None:
        from bigas.okr.model import is_objective

        board = self._store.get_board(ticket.get("board_id") or "")
        if new_status == old_status:
            return

        if is_objective(ticket) and new_status in AI_TRIGGER_STATUSES:
            dispatch_ticket_status_automation(
                ticket,
                old_status=old_status or "",
                new_status=new_status,
                project_key=(board or {}).get("project_key") or "",
            )
            return

        if not board or not board.get("project_key"):
            return

        project_key = board.get("project_key") or ""

        dispatch_ticket_status_automation(
            ticket,
            old_status=old_status or "",
            new_status=new_status,
            project_key=project_key,
        )

    def _maybe_dispatch_create_automation(self, ticket: Dict[str, Any]) -> None:
        status = (ticket.get("status") or "").strip()
        if status not in AI_TRIGGER_STATUSES:
            return
        self._on_status_change(ticket, old_status="", new_status=status)

    def _handle_done(self, ticket: Dict[str, Any], *, project_key: str) -> None:
        from bigas.chat.activity import mirror_to_activity_feed, post_to_agent_thread

        key = ticket.get("key") or ""
        title = ticket.get("title") or key
        msg = f"Ticket **{key}** ({title}) moved to Done on the {project_key} board."
        mirror_to_activity_feed(msg, type_="ticket", source="product")
        post_to_agent_thread(
            "product",
            f"Progress note: {msg}\n\nConsider drafting a progress update or release notes if this completes a batch.",
        )
        self._store.update_ticket(ticket["ticket_id"], done_processed=True)

    def lookup_ticket(self, key: str) -> Optional[Dict[str, Any]]:
        ticket = self._store.get_ticket_by_key(key)
        return ticket_to_api(ticket) if ticket else None

    def lookup_tickets(
        self,
        keys: List[str],
        *,
        include_description: bool = False,
        include_comments: bool = False,
        max_comments: int = 5,
    ) -> List[Dict[str, Any]]:
        from bigas.gateway.mcp_text import COMMENT_BODY_MAX, DESCRIPTION_MAX, clip_text
        from bigas.tickets.claims import claim_display_name, claim_is_active
        from bigas.tickets.review import infer_agent_url, normalize_review

        out = []
        from bigas.okr.kr_context import format_okr_context_block, resolve_kr_link_context

        objectives_by_project: Dict[str, List[Dict[str, Any]]] = {}
        comment_limit = max(1, min(int(max_comments or 5), 20))
        for key in keys:
            raw = self._store.get_ticket_by_key(key)
            if raw:
                ticket = ticket_to_api(
                    raw,
                    include_comments=include_comments,
                )
                review = normalize_review(ticket.get("review"))
                okr_ctx = resolve_kr_link_context(
                    self._store,
                    raw,
                    objectives_by_project=objectives_by_project,
                )
                okr_text = format_okr_context_block(okr_ctx)
                row = {
                    "key": ticket["key"],
                    "title": ticket.get("title") or ticket["key"],
                    "summary": ticket.get("title") or ticket["key"],
                    "status": ticket.get("status"),
                    "url": ticket.get("url"),
                    "issue_type": ticket.get("issue_type"),
                    "fix_version": ticket.get("fix_version"),
                    "labels": ticket.get("labels") or [],
                    "up_next": bool(ticket.get("up_next")),
                    "agent_url": infer_agent_url(ticket) or "",
                    "pr_url": review.get("pr_url") or "",
                    "pr_title": review.get("pr_title") or "",
                }
                if claim_is_active(raw):
                    claimed_by = str(raw.get("claimed_by") or "").strip()
                    row["claim"] = {
                        "claimed_by": claimed_by,
                        "claimed_by_label": ticket.get("claimed_by_label")
                        or claim_display_name(claimed_by, ticket=raw),
                        "claim_expires_at": str(raw.get("claim_expires_at") or "").strip(),
                    }
                if include_description:
                    row["description"] = clip_text(ticket.get("description"), DESCRIPTION_MAX)
                if include_comments:
                    comments = list(ticket.get("comments") or [])
                    trimmed = comments[-comment_limit:] if len(comments) > comment_limit else comments
                    row["comments"] = [
                        {
                            "author": (c.get("author_name") or "Bigas").strip(),
                            "created_at": c.get("created_at"),
                            "body": clip_text(c.get("body"), COMMENT_BODY_MAX),
                        }
                        for c in trimmed
                        if isinstance(c, dict)
                    ]
                if ticket.get("parent_kr_id"):
                    row["parent_kr_id"] = ticket.get("parent_kr_id")
                if okr_text:
                    row["okr_context"] = okr_text
                    if okr_ctx:
                        row["objective_title"] = okr_ctx.get("objective_title")
                        row["key_result_title"] = okr_ctx.get("kr_title")
                out.append(row)
        return out

    def list_epics(self, project_key: str) -> List[Dict[str, Any]]:
        epics = self._store.list_epics(project_key)
        return [
            {
                "key": e["key"],
                "summary": e.get("title") or e["key"],
                "status": e.get("status"),
                "url": ticket_url(e["key"]),
            }
            for e in epics
        ]
