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
from bigas.social_posts.service import SocialPostsError, SocialPostsService

social_posts_bp = Blueprint("social_posts_bp", __name__)


def _service() -> SocialPostsService:
    return SocialPostsService()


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
    # Required even when BIGAS_ACCESS_MODE is open. verify_bigas_access_key
    # skips the check in that mode, and this route is not a public path only
    # while the mode is restricted.
    if not is_valid_mcp_credential(provided_mcp_credential()):
        return unauthorized_response({"detail": "Invalid or missing access key"})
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