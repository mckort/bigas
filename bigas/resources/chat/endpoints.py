"""Flask blueprint for the Bigas chat web interface API."""
from __future__ import annotations

import logging
import os
from pathlib import Path

from bigas.features import features_payload, filter_agents, modules_payload
from flask import Blueprint, g, jsonify, request, send_file, send_from_directory

from bigas.access import require_bigas_access_key
from bigas.heartbeats import scheduled_heartbeat
from bigas.agents.chief_of_staff import handle_chat_message, post_agent_callback
from bigas.agents.proactive_engine import ProactiveGoalEngineError, run_evaluation_loop
from bigas.auth.endpoints import magic_link_configured
from bigas.chat.auth import chat_auth_mode, is_chat_admin, require_chat_auth, verify_callback_secret
from bigas.chat.db import (
    CHAT_LATEST_FALLBACK_LIMIT,
    CHAT_LLM_HISTORY_LIMIT,
    DEFAULT_ACTIVITY_KEEP_DAYS,
    DEFAULT_ACTIVITY_MAX_DELETE,
    DEFAULT_MESSAGE_KEEP_DAYS,
    MAX_CLEANUP_DELETE_BATCHES,
    get_chat_store,
    visible_history_cutoff_iso,
)
from bigas.resources.devops.pipeline import poll_deploy_postcheck

logger = logging.getLogger(__name__)

chat_bp = Blueprint("chat", __name__)

FRONTEND_DIST = Path(__file__).resolve().parents[3] / "frontend" / "dist"
FRONTEND_PUBLIC = Path(__file__).resolve().parents[3] / "frontend" / "public"
BRAND_ICON_FILES = {
    "favicon.ico",
    "favicon.png",
    "favicon-16x16.png",
    "favicon-32x32.png",
    "favicon-48x48.png",
    "apple-touch-icon.png",
    "bigas-logo.png",
}


def chat_enabled() -> bool:
    return os.environ.get("CHAT_ENABLED", "true").strip().lower() in ("1", "true", "yes")


@chat_bp.route("/api/auth/verify", methods=["POST"])
@require_chat_auth
def verify_auth():
    store = get_chat_store()
    user = g.chat_user
    profile = store.upsert_user(user["uid"], user.get("email") or "")
    return jsonify({"user": profile, "ok": True})


@chat_bp.route("/api/auth/config", methods=["GET"])
def auth_config():
    """Public config for the frontend auth UI."""
    measurement_id = (
        os.environ.get("GA4_MEASUREMENT_ID")
        or os.environ.get("VITE_GA4_MEASUREMENT_ID")
        or ""
    ).strip()
    mode = chat_auth_mode()
    payload = {
        "auth_mode": mode,
        "firebase": {
            "apiKey": os.environ.get("VITE_FIREBASE_API_KEY") or os.environ.get("FIREBASE_WEB_API_KEY"),
            "authDomain": os.environ.get("VITE_FIREBASE_AUTH_DOMAIN"),
            "projectId": os.environ.get("VITE_FIREBASE_PROJECT_ID") or os.environ.get("FIREBASE_PROJECT_ID"),
        },
        "analytics": {"measurementId": measurement_id} if measurement_id else {},
        "features": features_payload(),
        "modules": modules_payload(),
    }
    if mode == "local":
        payload["local_auth"] = {"magic_link": magic_link_configured()}
    return jsonify(payload)


@chat_bp.route("/api/agents", methods=["GET"])
@require_chat_auth
def list_agents():
    store = get_chat_store()
    return jsonify({"agents": filter_agents(store.list_agents())})


@chat_bp.route("/api/chat/projects", methods=["GET"])
@require_chat_auth
def list_chat_projects():
    from bigas.resources.devops.gpw_pipeline import list_gpw_command_shortcuts
    from bigas.resources.devops.prepare import list_shortcut_projects

    return jsonify({
        "projects": list_shortcut_projects(),
        "command_groups": list_gpw_command_shortcuts(),
    })


@chat_bp.route("/api/agents/<agent_id>", methods=["PUT"])
@require_chat_auth
def update_agent(agent_id: str):
    if not is_chat_admin(g.chat_user):
        return jsonify({"error": "Admin access required to update agent configuration"}), 403
    body = request.get_json(silent=True) or {}
    name = (body.get("name") or "").strip()
    goals = (body.get("system_prompt_goals") or "").strip()
    if not name or not goals:
        return jsonify({"error": "name and system_prompt_goals are required"}), 400
    store = get_chat_store()
    agent = store.update_agent(agent_id, name=name, system_prompt_goals=goals)
    return jsonify({"agent": agent})


@chat_bp.route("/api/chat/threads", methods=["GET", "POST"])
@require_chat_auth
def threads():
    store = get_chat_store()
    user_id = g.chat_user["uid"]
    if request.method == "GET":
        return jsonify({"threads": store.list_threads(user_id)})

    body = request.get_json(silent=True) or {}
    agent_id = (body.get("agent_id") or "chief").strip()
    thread = store.create_thread(user_id, agent_id)
    return jsonify({"thread": thread}), 201


@chat_bp.route("/api/chat/threads/<thread_id>/messages", methods=["GET", "POST"])
@require_chat_auth
def thread_messages(thread_id: str):
    store = get_chat_store()
    user_id = g.chat_user["uid"]
    thread = store.get_thread(thread_id)
    if not thread or thread.get("user_id") != user_id:
        return jsonify({"error": "Thread not found"}), 404

    if request.method == "GET":
        since = (request.args.get("since") or "").strip() or None
        latest = _parse_latest(request.args.get("latest"))
        from bigas.resources.devops.pipeline import schedule_expire_stale_deploy_poll

        schedule_expire_stale_deploy_poll(thread_id)
        messages, has_older = _visible_thread_messages(
            store, thread_id, since=since, latest=latest
        )
        thread_data = store.get_thread(thread_id) or {}
        from bigas.resources.devops.pipeline import thread_has_active_deploy_poll

        deploy_poll_active = thread_has_active_deploy_poll(thread_data)
        return jsonify({
            "messages": messages,
            "deploy_poll_active": deploy_poll_active,
            "has_older": has_older,
        })

    from bigas.tickets.attachments import (
        AttachmentError,
        message_text_for_llm,
        process_chat_files,
    )

    try:
        content, client_id, uploads = _parse_chat_message_request()
        if not content and not uploads:
            return jsonify({"error": "content or file is required"}), 400
        attachments = process_chat_files(
            uploads,
            thread_id=thread_id,
            uploaded_by=user_id,
        )
    except AttachmentError as exc:
        return jsonify({"error": str(exc)}), 400

    history = _llm_history(store, thread_id, message_text_for_llm)

    try:
        result = handle_chat_message(
            thread_id=thread_id,
            user_id=user_id,
            user_message=content,
            history=history,
            client_id=client_id,
            attachments=attachments or None,
        )
        return jsonify(result)
    except Exception as e:
        logger.exception("Chat message handling failed")
        return jsonify({"error": str(e)}), 500


def _parse_latest(raw: str | None) -> int | None:
    if raw is None or not str(raw).strip():
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return CHAT_LATEST_FALLBACK_LIMIT
    return max(1, min(value, 20))


def _visible_thread_messages(store, thread_id: str, *, since: str | None, latest: int | None):
    """What the chat screen should show.

    A plain load is the last hour. `since` is the incremental poll cursor and is
    not clipped to that hour. `latest` is the explicit "Get 5 latest messages" load.
    """
    if latest is not None:
        messages = store.list_messages(thread_id, limit=latest)
        oldest = (messages[0].get("created_at") or "") if messages else ""
        has_older = store.has_messages_before(thread_id, oldest or "9999")
        return messages, has_older
    if since:
        return store.list_messages(thread_id, since=since), False
    cutoff = visible_history_cutoff_iso()
    messages = store.list_messages(thread_id, since=cutoff)
    has_older = False if messages else store.has_messages_before(thread_id, cutoff)
    return messages, has_older


def _llm_history(store, thread_id: str, message_text_for_llm) -> list:
    """Last few conversational turns, without reading the whole thread into the model."""
    pool = store.list_messages(thread_id, limit=CHAT_LLM_HISTORY_LIMIT * 4)
    history = [
        {"role": m["role"], "content": message_text_for_llm(m)}
        for m in pool
        if m.get("role") in ("user", "assistant")
    ]
    return history[-CHAT_LLM_HISTORY_LIMIT:]


def _parse_chat_message_request():
    """Return (content, client_id, [(filename, content_type, data), ...])."""
    from bigas.tickets.attachments import (
        AttachmentError,
        MAX_ATTACHMENTS_PER_CHAT_MESSAGE,
        read_upload_body,
    )

    ctype = (request.content_type or "").lower()
    if "multipart/form-data" in ctype:
        content = (request.form.get("content") or "").strip()
        client_id = (request.form.get("client_id") or "").strip() or None
        named_uploads = [
            uploaded
            for uploaded in request.files.getlist("file")
            if uploaded is not None and (uploaded.filename or "").strip()
        ]
        if len(named_uploads) > MAX_ATTACHMENTS_PER_CHAT_MESSAGE:
            raise AttachmentError(
                f"At most {MAX_ATTACHMENTS_PER_CHAT_MESSAGE} attachments per message"
            )
        uploads = []
        for uploaded in named_uploads:
            try:
                data = read_upload_body(uploaded.stream)
            except AttachmentError:
                raise
            uploads.append((uploaded.filename or "attachment", uploaded.mimetype, data))
        return content, client_id, uploads

    body = request.get_json(silent=True) or {}
    content = (body.get("content") or "").strip()
    client_id = (body.get("client_id") or "").strip() or None
    return content, client_id, []


@chat_bp.route(
    "/api/chat/threads/<thread_id>/attachments/<attachment_id>",
    methods=["GET"],
)
@require_chat_auth
def chat_attachment_detail(thread_id: str, attachment_id: str):
    from io import BytesIO

    from bigas.tickets.attachments import (
        IMAGE_MIME_TYPES,
        find_message_attachment,
        get_attachment_blob_store,
    )

    store = get_chat_store()
    user_id = g.chat_user["uid"]
    thread = store.get_thread(thread_id)
    if not thread or thread.get("user_id") != user_id:
        return jsonify({"error": "Thread not found"}), 404
    record = find_message_attachment(store.list_messages(thread_id), attachment_id)
    if not record:
        return jsonify({"error": "Attachment not found"}), 404
    path = (record.get("storage_path") or "").strip()
    data = get_attachment_blob_store().get(path) if path else None
    if data is None:
        return jsonify({"error": "Attachment not found"}), 404
    content_type = record.get("content_type") or "application/octet-stream"
    return send_file(
        BytesIO(data),
        mimetype=content_type,
        as_attachment=content_type not in IMAGE_MIME_TYPES,
        download_name=record.get("filename") or "attachment",
    )


@chat_bp.route("/api/chat/threads/<thread_id>/deploy-poll", methods=["POST"])
@require_chat_auth
def deploy_poll(thread_id: str):
    """Client-driven poll step for DevOps deploy post-check (GitHub Actions + health)."""
    store = get_chat_store()
    user_id = g.chat_user["uid"]
    thread = store.get_thread(thread_id)
    if not thread or thread.get("user_id") != user_id:
        return jsonify({"error": "Thread not found"}), 404
    try:
        result = poll_deploy_postcheck(thread_id)
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            body = {}
        since = (body.get("since") or "").strip()
        if since:
            messages = store.list_messages(thread_id, since=since)
        else:
            messages = store.list_messages(thread_id, since=visible_history_cutoff_iso())
        return jsonify({**result, "messages": messages})
    except Exception as e:
        logger.exception("Deploy post-check poll failed")
        return jsonify({"error": str(e)}), 500


@chat_bp.route("/api/chat/callback", methods=["POST"])
def chat_callback():
    """Sub-agents report async task completion here."""
    if not verify_callback_secret():
        return jsonify({"error": "Unauthorized"}), 401
    body = request.get_json(silent=True) or {}
    thread_id = (body.get("thread_id") or "").strip()
    content = (body.get("content") or "").strip()
    agent_id = (body.get("agent_id") or "system").strip()
    if not thread_id or not content:
        return jsonify({"error": "thread_id and content are required"}), 400
    message = post_agent_callback(thread_id, content, agent_id=agent_id)
    return jsonify({"message": message})


@chat_bp.route("/api/jira/transition", methods=["POST"])
@require_chat_auth
def jira_transition():
    """Move a Jira issue to the next workflow column (chat UI button action)."""
    from bigas.resources.product.jira_transition.service import (
        JiraTransitionError,
        transition_issue_to_next_column,
    )

    body = request.get_json(silent=True) or {}
    issue_key = (body.get("issue_key") or "").strip()
    if not issue_key:
        return jsonify({"error": "issue_key is required"}), 400
    try:
        result = transition_issue_to_next_column(issue_key)
        return jsonify(result)
    except JiraTransitionError as exc:
        return jsonify({"error": str(exc), "success": False}), 400
    except Exception:
        logger.exception("Jira transition failed for %s", issue_key)
        return jsonify({"error": "Failed to transition Jira issue", "success": False}), 500


@chat_bp.route("/api/feed", methods=["GET"])
@require_chat_auth
def activity_feed():
    store = get_chat_store()
    since = request.args.get("since")
    limit = min(int(request.args.get("limit", 50)), 100)
    events = store.list_activity(since=since, limit=limit)
    return jsonify({"events": events})


@chat_bp.route("/api/agents/evaluate-goals", methods=["POST"])
@scheduled_heartbeat("bigas-evaluate-goals")
def evaluate_goals():
    """
    Proactive Goal Engine — scheduled Epic evaluation (Cloud Scheduler).

    Auth: always required — X-Bigas-Access-Key or Authorization: Bearer (BIGAS_ACCESS_KEY),
    or legacy CRON_SECRET via Bearer / X-Cron-Secret. Enforced in app middleware.

    Body JSON:
      { "timeframe_days": 7 }  — lookback for progress; tasks target the next N days.
    """
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        data = {}
    timeframe_days = _int_param(data, "timeframe_days", 7, minimum=1, maximum=365)

    try:
        job_result = run_evaluation_loop(timeframe_days=timeframe_days)
    except ProactiveGoalEngineError as e:
        logger.error("evaluate-goals failed: %s", e)
        return jsonify({"ok": False, "error": str(e)}), 500
    except Exception:
        logger.exception("evaluate-goals unexpected failure")
        return jsonify({"ok": False, "error": "Internal error"}), 500

    status = 200 if job_result.get("ok") else 500
    return jsonify(job_result), status


def _int_param(data: dict, name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = data.get(name, default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


@chat_bp.route("/mcp/tools/cleanup_old_activity", methods=["POST"])
@require_bigas_access_key
def cleanup_old_activity():
    """Delete activity events older than keep_days and chat messages older than 7 days."""
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        data = {}
    keep_days = _int_param(data, "keep_days", DEFAULT_ACTIVITY_KEEP_DAYS, minimum=1, maximum=365)
    max_to_delete = _int_param(
        data, "max_to_delete", DEFAULT_ACTIVITY_MAX_DELETE, minimum=1, maximum=500
    )
    try:
        store = get_chat_store()
        total_deleted = 0
        for _ in range(MAX_CLEANUP_DELETE_BATCHES):
            deleted = store.delete_old_activity(
                keep_days=keep_days, max_to_delete=max_to_delete
            )
            total_deleted += deleted
            if deleted < max_to_delete:
                break
        messages_deleted = 0
        for _ in range(MAX_CLEANUP_DELETE_BATCHES):
            deleted_messages = store.delete_old_messages(
                keep_days=DEFAULT_MESSAGE_KEEP_DAYS,
                max_to_delete=max_to_delete,
            )
            messages_deleted += deleted_messages
            if deleted_messages < max_to_delete:
                break
        return jsonify(
            {
                "status": "success",
                "deleted": total_deleted,
                "messages_deleted": messages_deleted,
                "keep_days": keep_days,
                "message_keep_days": DEFAULT_MESSAGE_KEEP_DAYS,
                "max_to_delete": max_to_delete,
                "message": (
                    f"Deleted {total_deleted} activity events older than {keep_days} days "
                    f"and {messages_deleted} chat messages older than {DEFAULT_MESSAGE_KEEP_DAYS} days"
                ),
            }
        )
    except Exception:
        logger.exception("Failed to clean up old chat activity")
        return jsonify({"error": "Failed to clean up old chat activity"}), 500


def get_manifest():
    """Return chat housekeeping tools for the combined MCP manifest."""
    return {
        "name": "Chat Tools",
        "description": "Housekeeping for the Bigas chat activity feed and chat messages.",
        "tools": [
            {
                "name": "cleanup_old_activity",
                "description": (
                    "Delete chat activity-feed events older than keep_days (default 7) "
                    "and chat messages older than 7 days, for every agent. "
                    "Intended for a weekly Cloud Scheduler job."
                ),
                "path": "/mcp/tools/cleanup_old_activity",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "keep_days": {
                            "type": "integer",
                            "description": "Keep events from the last N days.",
                            "default": DEFAULT_ACTIVITY_KEEP_DAYS,
                            "minimum": 1,
                            "maximum": 365,
                        },
                        "max_to_delete": {
                            "type": "integer",
                            "description": (
                                "Max events to delete per batch (Firestore batch limit 500). "
                                f"Each run deletes at most {MAX_CLEANUP_DELETE_BATCHES} batches; "
                                "later weekly runs finish any remainder."
                            ),
                            "default": DEFAULT_ACTIVITY_MAX_DELETE,
                            "minimum": 1,
                            "maximum": 500,
                        },
                    },
                },
            }
        ],
    }


@chat_bp.route("/")
def serve_frontend_root():
    """Serve the React SPA entrypoint when built; fall back to API-only message."""
    if not FRONTEND_DIST.is_dir():
        return jsonify(
            {
                "service": "bigas-chat",
                "message": "Chat API is available at /api/*. Build frontend with `cd frontend && npm run build`.",
            }
        )
    response = send_from_directory(FRONTEND_DIST, "index.html")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


@chat_bp.route("/robots.txt")
def serve_robots():
    """Public crawl rules: index `/`, hide login and app routes."""
    for folder in (FRONTEND_DIST, FRONTEND_PUBLIC):
        path = folder / "robots.txt"
        if path.is_file():
            return send_from_directory(folder, "robots.txt", mimetype="text/plain")
    return (
        "User-agent: *\nAllow: /\nDisallow: /login\nDisallow: /board\nDisallow: /objectives\nDisallow: /learnings\nDisallow: /social-posts\nDisallow: /cockpit\nDisallow: /chat\n",
        200,
        {"Content-Type": "text/plain; charset=utf-8"},
    )


def _send_brand_icon(filename: str):
    for folder in (FRONTEND_DIST, FRONTEND_PUBLIC):
        path = folder / filename
        if path.is_file():
            return send_from_directory(folder, filename)
    return jsonify({"error": "Not found"}), 404


@chat_bp.route("/favicon.ico")
@chat_bp.route("/favicon.png")
@chat_bp.route("/favicon-16x16.png")
@chat_bp.route("/favicon-32x32.png")
@chat_bp.route("/favicon-48x48.png")
@chat_bp.route("/apple-touch-icon.png")
@chat_bp.route("/bigas-logo.png")
def serve_brand_icon():
    """Serve tab/app icons and the chat logo from the Vite build, falling back to frontend/public."""
    name = (request.path or "").lstrip("/")
    if name not in BRAND_ICON_FILES:
        return jsonify({"error": "Not found"}), 404
    return _send_brand_icon(name)


@chat_bp.route("/assets/<path:path>")
def serve_frontend_assets(path: str):
    """Serve built frontend static assets."""
    if not FRONTEND_DIST.is_dir():
        return jsonify({"error": "Not found"}), 404
    asset_path = FRONTEND_DIST / "assets" / path
    if not asset_path.is_file():
        return jsonify({"error": "Not found"}), 404
    return send_from_directory(FRONTEND_DIST / "assets", path)


@chat_bp.route("/<path:path>")
def serve_frontend_static(path: str):
    """Serve other built frontend files; never swallow API or MCP routes."""
    if path.startswith(("api/", "mcp/", "oauth/", ".well-known/")):
        return jsonify({"error": "Not found"}), 404
    if not FRONTEND_DIST.is_dir():
        return jsonify({"error": "Not found"}), 404
    file_path = FRONTEND_DIST / path
    if file_path.is_file():
        response = send_from_directory(FRONTEND_DIST, path)
        if path == "sw.js":
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        return response
    # Fallback for SPA client-side routing (e.g. /thread/123)
    response = send_from_directory(FRONTEND_DIST, "index.html")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response
