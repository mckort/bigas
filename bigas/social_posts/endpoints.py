"""HTTP routes for scheduled social posts."""
from __future__ import annotations

from flask import Blueprint, jsonify, request

from bigas.access import (
    is_valid_mcp_credential,
    provided_mcp_credential,
    unauthorized_response,
    verify_scheduled_task_auth,
)
from bigas.chat.auth import require_chat_auth
from bigas.social_posts.catalog import valid_series_name
from bigas.social_posts.models import SOCIAL_POST_STATUSES
from bigas.social_posts.service import SocialPostsError, SocialPostsService

social_posts_bp = Blueprint("social_posts_bp", __name__)


def _service() -> SocialPostsService:
    return SocialPostsService()


def _require_mcp_owner():
    """Owner access key required even when BIGAS_ACCESS_MODE is open."""
    if not is_valid_mcp_credential(provided_mcp_credential()):
        return unauthorized_response({"detail": "Invalid or missing access key"})
    return None


def _reject_series(series: str):
    """400 when ``series`` is empty or not a catalog slug. None when it is safe."""
    name = (series or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "series is required"}), 400
    if not valid_series_name(name):
        return (
            jsonify(
                {
                    "ok": False,
                    "error": "series must be a catalog slug (letters, numbers, underscore, or hyphen)",
                }
            ),
            400,
        )
    return None


def _reject_status(status: str | None, *, required: bool = False):
    """400 when status is set but not a known queue status. None when ok/empty."""
    raw = (status or "").strip().lower()
    if not raw:
        if required:
            return jsonify({"ok": False, "error": "status is required"}), 400
        return None
    if raw not in SOCIAL_POST_STATUSES:
        return (
            jsonify(
                {
                    "ok": False,
                    "error": (
                        "status must be one of: "
                        + ", ".join(sorted(SOCIAL_POST_STATUSES))
                    ),
                }
            ),
            400,
        )
    return None


@social_posts_bp.route("/api/social-posts", methods=["GET"])
@require_chat_auth
def social_posts_list():
    project_key = (request.args.get("project_key") or "").strip().upper() or None
    channel = (request.args.get("channel") or "").strip().lower() or None
    status = (request.args.get("status") or "").strip().lower() or None
    ensure = str(request.args.get("ensure_catalog") or "").lower() in {"1", "true", "yes"}
    return jsonify(
        {
            "posts": _service().list_posts(
                project_key=project_key,
                channel=channel,
                status=status,
                ensure_catalog=ensure,
            )
        }
    )


@social_posts_bp.route("/api/social-posts/summary", methods=["GET"])
@require_chat_auth
def social_posts_summary():
    return jsonify(_service().summary())


@social_posts_bp.route("/api/social-posts/schedule", methods=["GET", "PATCH"])
@require_chat_auth
def social_posts_schedule():
    project_key = (request.args.get("project_key") or "").strip().upper()
    channel = (request.args.get("channel") or "x").strip().lower()
    if request.method == "GET":
        if not project_key:
            return jsonify({"error": "project_key is required"}), 400
        return jsonify(_service().get_schedule(project_key, channel))
    body = request.get_json(silent=True) or {}
    project_key = str(body.get("project_key") or project_key or "").strip().upper()
    channel = str(body.get("channel") or channel or "x").strip().lower()
    if not project_key:
        return jsonify({"error": "project_key is required"}), 400
    cadence = body.get("cadence") if isinstance(body.get("cadence"), dict) else body
    return jsonify(_service().update_schedule(project_key, channel, cadence))


@social_posts_bp.route("/api/social-posts/seed", methods=["POST"])
@require_chat_auth
def social_posts_seed():
    """Seed from the signed-in cockpit. The browser does not hold the owner access key."""
    body = request.get_json(silent=True) or {}
    series = str(body.get("series") or "ai-team-tips").strip()
    rejected = _reject_series(series)
    if rejected is not None:
        return rejected
    force = bool(body.get("force"))
    try:
        result = _service().seed_series(series, force=force)
    except SocialPostsError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify(result)


@social_posts_bp.route("/api/social-posts/<post_id>", methods=["PATCH"])
@require_chat_auth
def social_posts_patch(post_id: str):
    body = request.get_json(silent=True) or {}
    try:
        row = _service().update_post(post_id, body)
    except SocialPostsError as exc:
        return jsonify({"error": str(exc)}), 404
    return jsonify({"post": row})


@social_posts_bp.route("/api/social-posts/<post_id>/images", methods=["POST"])
@require_chat_auth
def social_posts_upload_image(post_id: str):
    from flask import g

    from bigas.social_posts.images import MAX_IMAGE_BYTES
    from bigas.tickets.attachments import AttachmentError, read_upload_body

    uploaded = request.files.get("file")
    if uploaded is None or not (uploaded.filename or "").strip():
        return jsonify({"error": "file is required"}), 400
    if request.content_length is not None and request.content_length > MAX_IMAGE_BYTES + 1024:
        return jsonify({"error": "Image is larger than 5 MB"}), 400
    try:
        data = read_upload_body(uploaded, max_bytes=MAX_IMAGE_BYTES)
    except AttachmentError as exc:
        return jsonify({"error": str(exc)}), 400
    chat_user = getattr(g, "chat_user", None) or {}
    user_id = str(chat_user.get("uid") or "").strip() or None
    try:
        image = _service().add_image(
            post_id,
            filename=uploaded.filename or "image.jpg",
            content_type=uploaded.mimetype,
            data=data,
            uploaded_by=user_id,
            alt_text=str(request.form.get("alt_text") or ""),
        )
    except SocialPostsError as exc:
        message = str(exc)
        status = 404 if "not found" in message.lower() else 400
        return jsonify({"error": message}), status
    return jsonify({"image": image}), 201


@social_posts_bp.route(
    "/api/social-posts/<post_id>/images/<image_id>",
    methods=["GET", "DELETE"],
)
@require_chat_auth
def social_posts_image_detail(post_id: str, image_id: str):
    from io import BytesIO

    from flask import send_file

    svc = _service()
    if request.method == "DELETE":
        try:
            removed = svc.delete_image(post_id, image_id)
        except SocialPostsError as exc:
            message = str(exc)
            status = 404 if "not found" in message.lower() else 400
            return jsonify({"error": message}), status
        return jsonify({"ok": True, "image": removed})

    try:
        record, data = svc.get_image_bytes(post_id, image_id)
    except SocialPostsError as exc:
        return jsonify({"error": str(exc)}), 404
    return send_file(
        BytesIO(data),
        mimetype=record.get("content_type") or "application/octet-stream",
        as_attachment=False,
        download_name=record.get("filename") or "image",
    )


@social_posts_bp.route("/api/cockpit/marketing", methods=["GET"])
@require_chat_auth
def cockpit_marketing_summary():
    svc = _service()
    if not svc.list_posts():
        try:
            svc.seed_series("ai-team-tips")
        except SocialPostsError:
            pass
    return jsonify(svc.summary())


@social_posts_bp.route("/mcp/tools/post_scheduled_social", methods=["POST"])
def post_scheduled_social_tool():
    err = verify_scheduled_task_auth(task_name="Post-scheduled-social")
    if err is not None:
        return err
    body = request.get_json(silent=True) or {}
    project_key = (body.get("project_key") or "").strip().upper() or None
    try:
        limit = int(body.get("limit", 3))
    except (TypeError, ValueError):
        limit = 3
    dry_run = bool(body.get("dry_run"))
    result = _service().publish_due(project_key=project_key, limit=limit, dry_run=dry_run)
    status = 200 if result.get("ok", True) else 503
    return jsonify(result), status


@social_posts_bp.route("/mcp/tools/seed_social_posts", methods=["POST"])
def seed_social_posts_tool():
    """Load a versioned catalog series into the /social-posts queue (owner access key)."""
    denied = _require_mcp_owner()
    if denied is not None:
        return denied
    body = request.get_json(silent=True) or {}
    series = str(body.get("series") or "").strip()
    rejected = _reject_series(series)
    if rejected is not None:
        return rejected
    force = bool(body.get("force"))
    try:
        result = _service().seed_series(series, force=force)
    except SocialPostsError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify(result)


@social_posts_bp.route("/mcp/tools/list_social_posts", methods=["POST"])
def list_social_posts_tool():
    """List queued social posts (owner access key). Does not publish."""
    denied = _require_mcp_owner()
    if denied is not None:
        return denied
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        body = {}
    project_key = str(body.get("project_key") or "").strip().upper() or None
    channel = str(body.get("channel") or "").strip().lower() or None
    status = str(body.get("status") or "").strip().lower() or None
    bad_status = _reject_status(status)
    if bad_status is not None:
        return bad_status
    posts = _service().list_posts(
        project_key=project_key,
        channel=channel,
        status=status,
        ensure_catalog=False,
    )
    return jsonify({"ok": True, "count": len(posts), "posts": posts})


@social_posts_bp.route("/mcp/tools/update_social_post", methods=["POST"])
def update_social_post_tool():
    """Edit or cancel/pause a queued social post (owner access key). Does not publish."""
    denied = _require_mcp_owner()
    if denied is not None:
        return denied
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        body = {}
    post_id = str(body.get("post_id") or "").strip()
    if not post_id:
        return jsonify({"ok": False, "error": "post_id is required"}), 400
    fields = {
        k: body[k]
        for k in (
            "text",
            "status",
            "scheduled_at",
            "account",
            "tags",
            "pillar",
            "sort_order",
        )
        if k in body
    }
    if not fields:
        return (
            jsonify(
                {
                    "ok": False,
                    "error": (
                        "Provide at least one of: text, status, scheduled_at, "
                        "account, tags, pillar, sort_order"
                    ),
                }
            ),
            400,
        )
    if "status" in fields:
        bad_status = _reject_status(str(fields.get("status") or ""), required=True)
        if bad_status is not None:
            return bad_status
        fields["status"] = str(fields["status"]).strip().lower()
    try:
        row = _service().update_post(post_id, fields)
    except SocialPostsError as exc:
        status = 404 if "not found" in str(exc).lower() else 400
        return jsonify({"ok": False, "error": str(exc)}), status
    return jsonify({"ok": True, "post": row})
