"""REST API for internal Kanban boards and tickets."""
from __future__ import annotations

import logging

from flask import Blueprint, g, jsonify, request

from bigas.chat.auth import require_chat_auth
from bigas.portfolio import project_key_from_issue_key
from bigas.tickets.config import jira_configured, use_internal_board
from bigas.tickets.constants import columns_for_board
from bigas.tickets.attachments import AttachmentError
from bigas.tickets.actors import parse_assignee_input, request_creation_reporter
from bigas.tickets.service import (
    TicketService,
    comment_author_name,
    run_ticket_status_automation,
    ticket_to_api,
)
from bigas.tickets.store import normalize_updated_since

logger = logging.getLogger(__name__)

tickets_bp = Blueprint("tickets", __name__)


@tickets_bp.route("/api/boards", methods=["GET", "POST"])
@require_chat_auth
def boards():
    user_id = g.chat_user["uid"]
    service = TicketService()
    if request.method == "GET":
        return jsonify(
            {
                "boards": service.list_boards(user_id),
                "jira_import_available": jira_configured() and not use_internal_board(),
            }
        )

    body = request.get_json(silent=True) or {}
    name = (body.get("name") or "").strip()
    project_key = (body.get("project_key") or "").strip().upper() or None
    if not name:
        return jsonify({"error": "name is required"}), 400
    try:
        board = service.create_board(user_id, name=name, project_key=project_key)
        return jsonify({"board": board}), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@tickets_bp.route("/api/boards/<board_id>", methods=["DELETE", "PUT"])
@require_chat_auth
def board_detail(board_id: str):
    user_id = g.chat_user["uid"]
    service = TicketService()
    if request.method == "DELETE":
        if service.delete_board(board_id, user_id=user_id):
            return jsonify({"ok": True})
        return jsonify({"error": "Board not found"}), 404

    body = request.get_json(silent=True) or {}
    name = (body.get("name") or "").strip() or None
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    board = store.update_board(board_id, user_id=user_id, name=name)
    if not board:
        return jsonify({"error": "Board not found"}), 404
    return jsonify(
        {
            "board": {
                **board,
                "columns": columns_for_board(project_key=board.get("project_key")),
                "workflow_enabled": bool(board.get("project_key")),
            }
        }
    )


@tickets_bp.route("/api/boards/<board_id>/tickets", methods=["GET", "POST"])
@require_chat_auth
def board_tickets(board_id: str):
    user_id = g.chat_user["uid"]
    service = TicketService()
    if request.method == "GET":
        updated_since = normalize_updated_since(request.args.get("updated_since"))
        tickets = service.list_tickets(
            board_id, user_id=user_id, updated_since=updated_since
        )
        payload: dict = {"tickets": tickets}
        if updated_since:
            payload["incremental"] = True
        return jsonify(payload)

    body = request.get_json(silent=True) or {}
    title = (body.get("title") or body.get("summary") or "").strip()
    if not title:
        return jsonify({"error": "title is required"}), 400
    try:
        ticket = service.create_ticket(
            board_id,
            user_id=user_id,
            title=title,
            description=(body.get("description") or "").strip(),
            status=(body.get("status") or "To Do").strip(),
            issue_type=(body.get("issue_type") or "Task").strip(),
            assignee=parse_assignee_input(body.get("assignee")),
            reporter=request_creation_reporter(body.get("reporter")),
            fix_version=(body.get("fix_version") or "").strip() or None,
            marketing=bool(body.get("marketing")),
            labels=body.get("labels"),
            parent_key=(body.get("parent_key") or body.get("parent_epic_key") or "").strip()
            or None,
            parent_kr_id=(body.get("parent_kr_id") or "").strip() or None,
            thread_id=(body.get("thread_id") or "").strip() or None,
            key_results=body.get("key_results"),
            okr_cycle=(body.get("okr_cycle") or "").strip() or None,
            okr_owner=(body.get("okr_owner") or "").strip() or None,
            okr_briefing=(body.get("okr_briefing") or "").strip() or None,
            okr_phase=(body.get("okr_phase") or "").strip() or None,
        )
        return jsonify({"ticket": ticket}), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@tickets_bp.route("/api/boards/<board_id>/sync-jira", methods=["POST"])
@require_chat_auth
def board_sync_jira(board_id: str):
    from bigas.tickets.jira_import import JiraImportError, dispatch_jira_board_sync
    from bigas.tickets.store import get_ticket_store

    user_id = g.chat_user["uid"]
    store = get_ticket_store()
    board = store.get_board(board_id)
    if not board or board.get("user_id") != user_id:
        return jsonify({"error": "Board not found"}), 404
    if use_internal_board():
        return jsonify({"error": "Jira sync is disabled. This board is internal-only."}), 400
    if not store.try_begin_jira_sync(board_id, user_id=user_id):
        return jsonify({"ok": False, "status": "running", "error": "Jira sync already in progress"}), 409

    try:
        result = dispatch_jira_board_sync(user_id=user_id, board_id=board_id)
    except JiraImportError as exc:
        store.finish_jira_sync(board_id, user_id=user_id, status="failed", error=str(exc))
        return jsonify({"error": str(exc)}), 400

    if result.get("status") != "started":
        store.finish_jira_sync(board_id, user_id=user_id, status="completed", result=result)
    status_code = 202 if result.get("status") == "started" else 200
    return jsonify(result), status_code


@tickets_bp.route("/api/boards/<board_id>/jira-sync-status", methods=["GET"])
@require_chat_auth
def board_jira_sync_status(board_id: str):
    from bigas.tickets.store import get_ticket_store

    user_id = g.chat_user["uid"]
    store = get_ticket_store()
    board = store.get_board(board_id)
    if not board or board.get("user_id") != user_id:
        return jsonify({"error": "Board not found"}), 404
    sync = store.get_jira_sync(board_id) or {"status": "idle"}
    return jsonify({"jira_sync": sync})


@tickets_bp.route("/api/boards/<board_id>/sync-jira-worker", methods=["POST"])
@require_chat_auth
def board_sync_jira_worker(board_id: str):
    """Loopback worker for long-running Jira imports."""
    from bigas.tickets.jira_import import JiraImportError, sync_jira_board

    user_id = g.chat_user["uid"]
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    board = store.get_board(board_id)
    if not board or board.get("user_id") != user_id:
        return jsonify({"error": "Board not found"}), 404

    try:
        result = sync_jira_board(user_id=user_id, board_id=board_id)
    except JiraImportError as exc:
        store.finish_jira_sync(board_id, user_id=user_id, status="failed", error=str(exc))
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        store.finish_jira_sync(board_id, user_id=user_id, status="failed", error=str(exc))
        logger.exception("Jira sync worker failed for board %s", board_id)
        raise

    store.finish_jira_sync(board_id, user_id=user_id, status="completed", result=result)
    return jsonify(result)


@tickets_bp.route("/api/tickets/by-key/<key>/release-claim", methods=["POST"])
@require_chat_auth
def ticket_release_claim(key: str):
    """Force-release an active claim on a card (board owner)."""
    from bigas.tickets.actors import human_actor_from_user
    from bigas.tickets.claims import TicketClaimError, TicketClaimService

    user_id = g.chat_user["uid"]
    service = TicketService()
    ticket = service.lookup_ticket(key)
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404
    from bigas.tickets.store import get_ticket_store

    board = get_ticket_store().get_board(ticket.get("board_id") or "")
    if not board or board.get("user_id") != user_id:
        return jsonify({"error": "Forbidden"}), 403
    body = request.get_json(silent=True) or {}
    force = str(body.get("force", "true")).strip().lower() not in {"0", "false", "no"}
    actor = human_actor_from_user(g.chat_user)
    caller_id = str(actor.get("id") or "owner").strip().lower()
    try:
        updated = TicketClaimService().release(
            ticket.get("key") or key,
            caller_id=caller_id,
            force=force,
        )
        return jsonify({"ok": True, "ticket": ticket_to_api(updated)})
    except TicketClaimError as exc:
        return jsonify({"error": str(exc)}), 400


@tickets_bp.route("/api/tickets/by-key/<key>", methods=["GET"])
@require_chat_auth
def ticket_by_key(key: str):
    user_id = g.chat_user["uid"]
    service = TicketService()
    ticket = service.lookup_ticket(key)
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404
    from bigas.tickets.store import get_ticket_store

    board = get_ticket_store().get_board(ticket.get("board_id") or "")
    if board and board.get("user_id") != user_id:
        return jsonify({"error": "Forbidden"}), 403
    return jsonify({"ticket": ticket})


@tickets_bp.route("/api/tickets/by-key/<key>/agent-runs", methods=["GET"])
@require_chat_auth
def ticket_agent_runs(key: str):
    from bigas.gateway import receipts
    from bigas.gateway import service as gw

    user_id = g.chat_user["uid"]
    service = TicketService()
    ticket = service.lookup_ticket(key)
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404
    from bigas.tickets.store import get_ticket_store

    board = get_ticket_store().get_board(ticket.get("board_id") or "")
    if board and board.get("user_id") != user_id:
        return jsonify({"error": "Forbidden"}), 403
    if not gw.gateway_enabled():
        return jsonify({"runs": []})
    issue_key = (ticket.get("key") or key).strip().upper()
    try:
        limit = int(request.args.get("limit") or 20)
    except (TypeError, ValueError):
        limit = 20
    items, _ = receipts.list_receipts(card_id=issue_key, limit=limit)
    return jsonify({"runs": items, "card_id": issue_key})


@tickets_bp.route("/api/tickets/automation-worker", methods=["POST"])
@require_chat_auth
def ticket_automation_worker():
    """
    Loopback worker for ticket status automation after an authenticated drag.

    Dispatched to 127.0.0.1 so Cloud Run allocates CPU for AI handlers.
    Requires the same chat login as the board — not a public webhook.
    """
    user_id = g.chat_user["uid"]
    data = request.get_json(silent=True) or {}
    ticket_id = (data.get("ticket_id") or "").strip()
    issue_key = (data.get("issue_key") or "").strip()
    new_status = (data.get("new_status") or "").strip()
    old_status = (data.get("old_status") or "").strip()
    project_key = (data.get("project_key") or "").strip()
    if not ticket_id or not new_status:
        return jsonify({"error": "ticket_id and new_status are required"}), 400

    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    ticket = store.get_ticket(ticket_id)
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404
    board = store.get_board(ticket.get("board_id") or "")
    if not board or board.get("user_id") != user_id:
        return jsonify({"error": "Forbidden"}), 403

    run_ticket_status_automation(
        ticket,
        old_status=old_status,
        new_status=new_status,
        project_key=project_key or project_key_from_issue_key(issue_key),
    )
    return jsonify({"ok": True, "issue_key": issue_key or ticket.get("key")})


@tickets_bp.route("/api/tickets/<ticket_id>", methods=["GET", "PUT", "DELETE"])
@require_chat_auth
def ticket_detail(ticket_id: str):
    user_id = g.chat_user["uid"]
    service = TicketService()
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()

    if request.method == "GET":
        ticket = store.get_ticket(ticket_id)
        if not ticket:
            return jsonify({"error": "Ticket not found"}), 404
        board = store.get_board(ticket.get("board_id") or "")
        if board and board.get("user_id") != user_id:
            return jsonify({"error": "Forbidden"}), 403
        return jsonify({"ticket": ticket_to_api(ticket)})

    if request.method == "DELETE":
        delete_children = str(request.args.get("delete_children") or "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        if service.delete_ticket(ticket_id, user_id=user_id, delete_children=delete_children):
            return jsonify({"ok": True})
        return jsonify({"error": "Ticket not found"}), 404

    body = request.get_json(silent=True) or {}
    existing = store.get_ticket(ticket_id)
    if not existing:
        return jsonify({"error": "Ticket not found"}), 404
    fields = {}
    for key in (
        "title",
        "description",
        "status",
        "issue_type",
        "assignee",
        "fix_version",
        "thread_id",
        "marketing",
        "labels",
        "up_next",
        "parent_key",
        "parent_kr_id",
        "kr_link_source",
        "key_results",
        "okr_cycle",
        "okr_owner",
        "okr_briefing",
        "okr_phase",
    ):
        if key in body:
            fields[key] = body[key]
    # A parent_kr_id change is a human link. An explicit kr_link_source
    # (including null) wins so a caller can clear a manual stamp and let
    # auto-link run again.
    if "parent_kr_id" in body and "kr_link_source" not in body:
        from bigas.okr.auto_link import KR_LINK_SOURCE_MANUAL

        fields["kr_link_source"] = KR_LINK_SOURCE_MANUAL
    try:
        ticket = service.update_ticket(
            ticket_id,
            user_id=user_id,
            previous_status=existing.get("status"),
            **fields,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404
    return jsonify({"ticket": ticket})


@tickets_bp.route("/api/tickets/<ticket_id>/attachments", methods=["POST"])
@require_chat_auth
def ticket_attachments(ticket_id: str):
    user_id = g.chat_user["uid"]
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    ticket = store.get_ticket(ticket_id)
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404
    board = store.get_board(ticket.get("board_id") or "")
    if board and board.get("user_id") != user_id:
        return jsonify({"error": "Forbidden"}), 403

    from bigas.tickets.attachments import MAX_ATTACHMENT_BYTES, read_upload_body

    uploaded = request.files.get("file")
    if uploaded is None or not (uploaded.filename or "").strip():
        return jsonify({"error": "file is required"}), 400
    if request.content_length is not None and request.content_length > MAX_ATTACHMENT_BYTES:
        return jsonify({"error": "File is larger than 10 MB"}), 400
    try:
        data = read_upload_body(uploaded)
    except AttachmentError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        attachment = TicketService().add_attachment(
            ticket_id,
            filename=uploaded.filename or "attachment",
            content_type=uploaded.mimetype,
            data=data,
            uploaded_by=user_id,
        )
    except AttachmentError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"attachment": attachment}), 201


@tickets_bp.route(
    "/api/tickets/<ticket_id>/attachments/<attachment_id>",
    methods=["GET", "DELETE"],
)
@require_chat_auth
def ticket_attachment_detail(ticket_id: str, attachment_id: str):
    user_id = g.chat_user["uid"]
    from io import BytesIO

    from flask import send_file

    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    ticket = store.get_ticket(ticket_id)
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404
    board = store.get_board(ticket.get("board_id") or "")
    if board and board.get("user_id") != user_id:
        return jsonify({"error": "Forbidden"}), 403

    service = TicketService()
    if request.method == "DELETE":
        removed = service.delete_attachment(ticket_id, attachment_id)
        if not removed:
            return jsonify({"error": "Attachment not found"}), 404
        return jsonify({"ok": True, "attachment": removed})

    loaded = service.get_attachment_bytes(ticket_id, attachment_id)
    if not loaded:
        return jsonify({"error": "Attachment not found"}), 404
    record, data = loaded
    return send_file(
        BytesIO(data),
        mimetype=record.get("content_type") or "application/octet-stream",
        as_attachment=False,
        download_name=record.get("filename") or "attachment",
    )


@tickets_bp.route("/api/tickets/<ticket_id>/comments", methods=["POST"])
@require_chat_auth
def ticket_comments(ticket_id: str):
    user_id = g.chat_user["uid"]
    body = request.get_json(silent=True) or {}
    text = (body.get("body") or "").strip()
    if not text:
        return jsonify({"error": "body is required"}), 400

    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    ticket = store.get_ticket(ticket_id)
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404
    board = store.get_board(ticket.get("board_id") or "")
    if board and board.get("user_id") != user_id:
        return jsonify({"error": "Forbidden"}), 403

    comment = TicketService().add_comment(
        ticket_id,
        body=text,
        author_name=comment_author_name(g.chat_user),
        author_id=user_id,
    )
    if not comment:
        return jsonify({"error": "Could not add comment"}), 400
    return jsonify({"comment": comment}), 201


@tickets_bp.route("/api/tickets/<ticket_id>/transition", methods=["POST"])
@require_chat_auth
def ticket_transition(ticket_id: str):
    """Move ticket to the next column."""
    user_id = g.chat_user["uid"]
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    ticket = store.get_ticket(ticket_id)
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404
    board = store.get_board(ticket.get("board_id") or "")
    if board and board.get("user_id") != user_id:
        return jsonify({"error": "Forbidden"}), 403
    try:
        result = TicketService().transition_to_next(ticket.get("key") or "")
        return jsonify(result)
    except Exception as exc:
        return jsonify({"error": str(exc), "success": False}), 400


@tickets_bp.route("/api/objectives", methods=["GET"])
@require_chat_auth
def okr_dashboard():
    from bigas.okr.dashboard import build_okr_dashboard
    from bigas.tickets.store import get_ticket_store

    user_id = g.chat_user["uid"]
    payload = build_okr_dashboard(get_ticket_store(), user_id=user_id)
    return jsonify(payload)


@tickets_bp.route("/api/objectives/<ticket_id>/evaluate", methods=["POST"])
@require_chat_auth
def okr_evaluate_objective(ticket_id: str):
    """On-demand OKR evaluate: briefing, next steps, and optional new To Do cards."""
    from bigas.okr.engine import okr_evaluate_block_reason, run_okr_in_progress
    from bigas.okr.model import is_objective
    from bigas.tickets.store import get_ticket_store

    user_id = g.chat_user["uid"]
    store = get_ticket_store()
    ticket = store.get_ticket(ticket_id)
    if not ticket:
        return jsonify({"error": "Ticket not found"}), 404
    board = store.get_board(ticket.get("board_id") or "")
    if board and board.get("user_id") != user_id:
        return jsonify({"error": "Forbidden"}), 403
    if not is_objective(ticket):
        return jsonify({"error": "Not an Objective"}), 400
    blocked = okr_evaluate_block_reason(ticket)
    if blocked:
        return jsonify({"error": blocked, "ok": False}), 400
    try:
        result = run_okr_in_progress(
            ticket,
            create_tasks=True,
            llm_feature="okr_evaluate",
        )
    except Exception as exc:
        return jsonify({"error": str(exc), "ok": False}), 500
    status = 200 if result.get("ok") else 400
    return jsonify(result), status


@tickets_bp.route("/api/okr/impact-review/run", methods=["POST"])
@require_chat_auth
def okr_impact_review_run():
    from bigas.okr.impact_review import run_impact_review_batch

    user_id = g.chat_user["uid"]
    body = request.get_json(silent=True) or {}
    days = body.get("days_after_done")
    try:
        days_int = int(days) if days is not None else None
    except (TypeError, ValueError):
        return jsonify({"error": "days_after_done must be an integer"}), 400
    result = run_impact_review_batch(
        user_id=user_id,
        days_after_done=days_int,
        project_keys=body.get("project_keys"),
        card_id=(body.get("card_id") or "").strip() or None,
        force=bool(body.get("force")),
    )
    status = 400 if result.get("error") else 200
    return jsonify(result), status


@tickets_bp.route("/api/okr/learnings", methods=["GET"])
@require_chat_auth
def okr_learnings_list():
    from bigas.okr.learning_log import (
        get_learning_store,
        learning_matches_ticket_keys,
        ticket_keys_for_user,
    )
    from bigas.tickets.store import get_ticket_store

    user_id = g.chat_user["uid"]
    store = get_ticket_store()
    keys_for_user = ticket_keys_for_user(store.list_tickets_for_user(user_id))
    entries = [
        e
        for e in get_learning_store().list_all()
        if learning_matches_ticket_keys(e, keys_for_user)
    ]
    return jsonify({"learnings": entries})


@tickets_bp.route("/api/okr/learnings/<entry_id>", methods=["PATCH"])
@require_chat_auth
def okr_learnings_patch(entry_id: str):
    from datetime import datetime, timezone

    from bigas.okr.learning_log import (
        append_objective_learning,
        get_learning_store,
        learning_matches_ticket_keys,
        ticket_keys_for_user,
    )
    from bigas.tickets.store import get_ticket_store

    user_id = g.chat_user["uid"]
    body = request.get_json(silent=True) or {}
    store = get_ticket_store()
    keys_for_user = ticket_keys_for_user(store.list_tickets_for_user(user_id))
    learning_store = get_learning_store()
    current = learning_store.get(entry_id)
    if not current:
        return jsonify({"error": "Learning not found"}), 404
    if not learning_matches_ticket_keys(current, keys_for_user):
        return jsonify({"error": "Forbidden"}), 403

    fields = {}
    if "override_verdict" in body:
        override_verdict = str(body.get("override_verdict") or "").strip().lower()
        if override_verdict and override_verdict not in {"keep", "kill", "unclear"}:
            return jsonify({"error": "override_verdict must be keep, kill, or unclear"}), 400
        fields["override_verdict"] = override_verdict or None
    if "override_reason" in body:
        fields["override_reason"] = str(body.get("override_reason") or "").strip()[:500] or None
    if not fields:
        return jsonify({"learning": current})
    fields["override_at"] = datetime.now(timezone.utc).isoformat()
    fields["override_by"] = user_id
    updated = learning_store.patch(entry_id, fields)
    if not updated:
        return jsonify({"error": "Could not update"}), 400
    objective_key = (updated.get("objective_key") or "").strip().upper()
    if objective_key:
        objective = store.get_ticket_by_key(objective_key)
        if objective:
            append_objective_learning(store, objective=objective, entry=updated)
    return jsonify({"learning": updated})


@tickets_bp.route("/api/objectives/demo", methods=["POST"])
@require_chat_auth
def okr_demo_seed():
    from bigas.okr.demo import demo_already_seeded, seed_okr_demo
    from bigas.tickets.store import get_ticket_store

    user_id = g.chat_user["uid"]
    store = get_ticket_store()
    force = bool((request.get_json(silent=True) or {}).get("force"))
    if demo_already_seeded(store, user_id) and not force:
        from bigas.okr.dashboard import build_okr_dashboard

        return jsonify(
            {
                "ok": True,
                "seeded": False,
                "reason": "demo already present",
                "dashboard": build_okr_dashboard(store, user_id=user_id),
            }
        )
    result = seed_okr_demo(store, user_id=user_id)
    from bigas.okr.dashboard import build_okr_dashboard

    return jsonify(
        {
            "ok": True,
            "seeded": True,
            **result,
            "dashboard": build_okr_dashboard(store, user_id=user_id),
        }
    ), 201


def _user_can_access_project(user_id: str, project_key: str) -> bool:
    from bigas.tickets.store import get_ticket_store

    proj = (project_key or "").strip().upper()
    if not proj:
        return False
    store = get_ticket_store()
    return any(board.get("project_key") == proj for board in store.list_boards(user_id))


@tickets_bp.route("/api/projects/<project_key>/releases", methods=["GET", "POST"])
@require_chat_auth
def project_releases(project_key: str):
    from bigas.tickets.releases import ReleaseError, create_release, list_releases

    user_id = g.chat_user["uid"]
    proj = (project_key or "").strip().upper()
    if not _user_can_access_project(user_id, proj):
        return jsonify({"error": "Board not found"}), 404
    if request.method == "GET":
        return jsonify({"releases": list_releases(proj)})

    body = request.get_json(silent=True) or {}
    name = (body.get("name") or "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    try:
        release = create_release(
            proj,
            name=name,
            is_default=bool(body.get("is_default")),
        )
    except ReleaseError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"release": release}), 201


@tickets_bp.route(
    "/api/projects/<project_key>/releases/<release_id>",
    methods=["DELETE", "PUT"],
)
@require_chat_auth
def project_release_detail(project_key: str, release_id: str):
    from bigas.tickets.releases import ReleaseError, delete_release, set_default_release

    user_id = g.chat_user["uid"]
    proj = (project_key or "").strip().upper()
    if not _user_can_access_project(user_id, proj):
        return jsonify({"error": "Board not found"}), 404
    if request.method == "DELETE":
        if delete_release(proj, release_id):
            return jsonify({"ok": True})
        return jsonify({"error": "Release not found"}), 404

    body = request.get_json(silent=True) or {}
    if "is_default" not in body:
        return jsonify({"error": "is_default is required"}), 400
    try:
        release = set_default_release(proj, release_id, bool(body.get("is_default")))
    except ReleaseError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"release": release})


@tickets_bp.route(
    "/api/projects/<project_key>/releases/<release_id>/ship",
    methods=["POST"],
)
@require_chat_auth
def project_release_ship(project_key: str, release_id: str):
    from bigas.tickets.release_store import get_release_store
    from bigas.tickets.releases import ReleaseError, ship_release

    user_id = g.chat_user["uid"]
    proj = (project_key or "").strip().upper()
    if not _user_can_access_project(user_id, proj):
        return jsonify({"error": "Board not found"}), 404
    item = get_release_store().get_release(release_id)
    if not item or (item.get("project_key") or "").upper() != proj:
        return jsonify({"error": "Release not found"}), 404
    body = request.get_json(silent=True) or {}
    try:
        result = ship_release(
            proj,
            item["name"],
            target_ref=(body.get("target_ref") or "").strip() or None,
            deploy=body.get("deploy", True),
        )
    except ReleaseError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(result)


@tickets_bp.route(
    "/api/projects/<project_key>/releases/<release_id>/mark-released",
    methods=["POST"],
)
@require_chat_auth
def project_release_mark_released(project_key: str, release_id: str):
    from bigas.tickets.release_store import get_release_store
    from bigas.tickets.releases import ReleaseError, mark_release_released

    user_id = g.chat_user["uid"]
    proj = (project_key or "").strip().upper()
    if not _user_can_access_project(user_id, proj):
        return jsonify({"error": "Board not found"}), 404
    item = get_release_store().get_release(release_id)
    if not item or (item.get("project_key") or "").upper() != proj:
        return jsonify({"error": "Release not found"}), 404
    body = request.get_json(silent=True) or {}
    try:
        result = mark_release_released(
            proj,
            item["name"],
            target_ref=(body.get("target_ref") or "").strip() or None,
        )
    except ReleaseError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(result)


@tickets_bp.route("/api/cockpit", methods=["GET"])
@require_chat_auth
def cockpit():
    """Start-page read model: what needs you, what the AI is doing, what can ship.

    ``part=shell`` skips the board scan and the git compare so the page can
    paint This week, Ship, and AI working. ``part=needs`` loads the board
    without waiting on GitHub. ``part=freshness`` runs the git compare for
    Ship → Next deploy (merge into ship on the client). For a same-repo
    project Bigas has deployed, that compare uses the SHA stored after the
    last Bigas production deploy. A deploy started in GitHub Actions does not
    move it until Bigas deploys production again. ``part=all`` (default)
    still loads both. ``refresh_goals=1`` bypasses the daily Goals strip cache
    (same cadence as money).
    """
    from bigas.cockpit import load_cockpit

    part = (request.args.get("part") or "all").strip().lower()
    if part not in {"all", "shell", "needs", "freshness"}:
        return jsonify({"error": "part must be all, shell, needs, or freshness"}), 400
    refresh_goals = str(request.args.get("refresh_goals") or "").lower() in {
        "1",
        "true",
        "yes",
    }
    if part == "shell":
        return jsonify(
            load_cockpit(
                g.chat_user["uid"],
                include_tickets=False,
                include_freshness=False,
                refresh_goals=refresh_goals,
            )
        )
    if part == "needs":
        return jsonify(
            load_cockpit(
                g.chat_user["uid"],
                include_tickets=True,
                include_freshness=False,
                refresh_goals=refresh_goals,
            )
        )
    if part == "freshness":
        return jsonify(
            load_cockpit(
                g.chat_user["uid"],
                include_tickets=False,
                include_freshness=True,
                refresh_goals=False,
            )
        )
    return jsonify(load_cockpit(g.chat_user["uid"], refresh_goals=refresh_goals))


def _cockpit_owner_error():
    from bigas.chat.auth import chat_admin_emails, is_chat_admin

    user = getattr(g, "chat_user", None) or {}
    if chat_admin_emails() and not is_chat_admin(user):
        return jsonify({"error": "Only an admin can manage cockpit heartbeats."}), 403
    return None


@tickets_bp.route("/api/cockpit/heartbeats", methods=["GET"])
@require_chat_auth
def cockpit_heartbeats():
    """Scheduled jobs and monitored outside agents (any signed-in chat user)."""
    from bigas.heartbeats import list_heartbeats

    return jsonify({"heartbeats": list_heartbeats()})


@tickets_bp.route("/api/cockpit/heartbeats/<job_id>/toggle", methods=["POST"])
@require_chat_auth
def cockpit_heartbeats_toggle(job_id: str):
    err = _cockpit_owner_error()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    if "enabled" not in body:
        return jsonify({"error": "enabled is required"}), 400
    from bigas.heartbeats import toggle_internal_job

    result = toggle_internal_job(job_id, bool(body.get("enabled")))
    if result is None:
        return jsonify({"error": "No such scheduled job."}), 404
    return jsonify(result)


@tickets_bp.route("/api/cockpit/money", methods=["GET"])
@require_chat_auth
def cockpit_money():
    """Month-to-date books and AI spend for the cockpit (cached 24 hours)."""
    from bigas.cockpit_money import money_summary

    refresh = str(request.args.get("refresh") or "").lower() in {"1", "true", "yes"}
    return jsonify(money_summary(refresh=refresh))


@tickets_bp.route("/api/cockpit/agents", methods=["GET"])
@require_chat_auth
def cockpit_agents():
    """Outside agents + MCP analytics + autonomy scorecard for the Agents page."""
    from bigas.cockpit_agents_dashboard import DEFAULT_DAYS, MAX_DAYS, agents_dashboard

    raw_days = request.args.get("days")
    try:
        days = int(raw_days) if raw_days not in (None, "") else DEFAULT_DAYS
    except (TypeError, ValueError):
        return jsonify({"error": "days must be an integer"}), 400
    if days < 1 or days > MAX_DAYS:
        return jsonify({"error": f"days must be between 1 and {MAX_DAYS}"}), 400
    return jsonify(agents_dashboard(days=days, user_id=g.chat_user["uid"]))


@tickets_bp.route("/api/cockpit/shipped", methods=["GET"])
@require_chat_auth
def cockpit_shipped():
    """Cards shipped rollups for the cockpit Cards shipped page."""
    from bigas.cockpit_shipped_dashboard import DEFAULT_DAYS, MAX_DAYS, shipped_dashboard

    raw_days = request.args.get("days")
    try:
        days = int(raw_days) if raw_days not in (None, "") else DEFAULT_DAYS
    except (TypeError, ValueError):
        return jsonify({"error": "days must be an integer"}), 400
    if days < 1 or days > MAX_DAYS:
        return jsonify({"error": f"days must be between 1 and {MAX_DAYS}"}), 400
    try:
        payload = shipped_dashboard(user_id=g.chat_user["uid"], days=days)
    except Exception:
        logger.exception("Shipped dashboard could not load boards or tickets")
        return jsonify({"error": "Could not load shipped cards"}), 500
    return jsonify(payload)


@tickets_bp.route("/api/cockpit/sign-off", methods=["POST"])
@require_chat_auth
def cockpit_sign_off():
    """Mark Final approval tickets done in bulk (one summary note, not one per card)."""
    from bigas.cockpit import MAX_SIGNOFF_BATCH, close_signoff

    body = request.get_json(silent=True) or {}
    ids = body.get("ticket_ids")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i for i in ids):
        return jsonify({"error": "ticket_ids must be a non-empty list of ids"}), 400
    if len(ids) > MAX_SIGNOFF_BATCH:
        return jsonify({"error": f"at most {MAX_SIGNOFF_BATCH} tickets per call"}), 400
    return jsonify(close_signoff(g.chat_user["uid"], ids))


@tickets_bp.route("/api/projects/<project_key>/production", methods=["GET", "POST", "DELETE"])
@require_chat_auth
def project_production(project_key: str):
    """Go to production (versioned releases): GET plan, POST apply, DELETE back to development."""
    from bigas.go_live import GoLiveError, apply, back_to_development, plan

    user = g.chat_user
    proj = (project_key or "").strip().upper()
    if not _user_can_access_project(user["uid"], proj):
        return jsonify({"error": "Board not found"}), 404
    try:
        if request.method == "GET":
            return jsonify(plan(proj, version=(request.args.get("version") or "").strip()))
        by = user.get("email") or user.get("uid") or ""
        if request.method == "DELETE":
            return jsonify(back_to_development(proj, by=by))
        body = request.get_json(silent=True) or {}
        return jsonify(apply(proj, version=str(body.get("version") or "").strip(), by=by))
    except GoLiveError as exc:
        return jsonify({"error": str(exc)}), 400
