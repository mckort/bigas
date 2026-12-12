"""Pass or Fund → VFA case blog MCP tool."""
from __future__ import annotations

import traceback

from flask import Blueprint, jsonify, request

from bigas.resources.marketing.endpoints._common import (
    logger,
    request_flag,
    sanitize_error_message,
    validate_request_data,
)

passorfund_blog_bp = Blueprint("passorfund_blog_bp", __name__)


def passorfund_mcp_configured() -> bool:
    from passorfund_blog.passorfund_case_blog import passorfund_mcp_configured as _configured

    return _configured()


def get_manifest():
    from bigas.chat.jira_formatting import lookup_board_releases_tool_description
    from bigas.portfolio import portfolio_key_phrase

    if not passorfund_mcp_configured():
        return {"tools": []}
    keys = portfolio_key_phrase()
    return {
        "name": "Pass or Fund blog",
        "description": "Instance plugin for Pass or Fund case blog publishing.",
        "tools": [
            {
                "name": "publish_passorfund_case_blog",
                "description": (
                    "Biweekly Cloud Scheduler job: take the latest published Pass or Fund "
                    "case, load the full deal memo via the configured MCP workspace, "
                    "open a content PR updating /passorfund + /blog, open a "
                    "companion PoF allowlist PR, and Discord-notify for deploy."
                ),
                "path": "/mcp/tools/publish_passorfund_case_blog",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "every_n_weeks": {
                            "type": "integer",
                            "default": 2,
                        },
                        "force": {"type": "boolean", "default": False},
                        "dry_run": {"type": "boolean", "default": False},
                        "slug": {"type": "string"},
                        "post_to_discord": {"type": "boolean", "default": True},
                        "update_pof_allowlist": {"type": "boolean", "default": True},
                    },
                },
            },
        ],
    }


@passorfund_blog_bp.route("/mcp/tools/publish_passorfund_case_blog", methods=["POST"])
def publish_passorfund_case_blog_endpoint():
    data = request.get_json(silent=True) or {}
    is_valid, error_msg = validate_request_data(data if isinstance(data, dict) else {})
    if not is_valid:
        return jsonify({"ok": False, "error": error_msg}), 400
    try:
        every_n_weeks = int(data.get("every_n_weeks") or 2)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "every_n_weeks must be an integer"}), 400
    try:
        from passorfund_blog.passorfund_case_blog import (
            PassOrFundBlogError,
            publish_passorfund_case_blog,
        )

        result = publish_passorfund_case_blog(
            dry_run=request_flag(data, "dry_run", False),
            force=request_flag(data, "force", False),
            every_n_weeks=every_n_weeks,
            slug=(str(data.get("slug") or "").strip() or None),
            post_to_discord_flag=request_flag(data, "post_to_discord", True),
            update_pof_allowlist=request_flag(data, "update_pof_allowlist", True),
        )
        return jsonify(result), 200
    except PassOrFundBlogError as exc:
        logger.warning("publish_passorfund_case_blog: %s", exc)
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        logger.error("publish_passorfund_case_blog failed: %s", traceback.format_exc())
        return jsonify({"ok": False, "error": sanitize_error_message(str(exc))}), 500