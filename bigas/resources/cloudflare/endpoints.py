"""MCP tools for Cloudflare-managed robots.txt / AI crawler policies."""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

from bigas.resources.cloudflare.service import (
    CloudflareError,
    check_crawler_access,
    get_cloudflare_crawler_policy,
    update_cloudflare_crawler_policy,
)
from bigas.resources.marketing.utils import sanitize_error_message, validate_request_data

_ALLOW_TRUE = {"1", "true", "yes", "on"}
_ALLOW_FALSE = {"0", "false", "no", "off"}


def _parse_allow_ai_crawlers(data: dict) -> bool:
    """Return the allow flag. Missing means True. Null and unknown values are rejected."""
    if "allow_ai_crawlers" not in data:
        return True
    allow = data.get("allow_ai_crawlers")
    if isinstance(allow, bool):
        return allow
    if isinstance(allow, str):
        token = allow.strip().lower()
        if token in _ALLOW_TRUE:
            return True
        if token in _ALLOW_FALSE:
            return False
    raise ValueError("allow_ai_crawlers must be a boolean.")


logger = logging.getLogger(__name__)

cloudflare_bp = Blueprint("cloudflare", __name__, url_prefix="/mcp/tools")


@cloudflare_bp.route("/get_cloudflare_crawler_policy", methods=["POST"])
def get_cloudflare_crawler_policy_endpoint():
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data, required_fields=["project_key"])
    if not is_valid:
        return jsonify({"error": error_msg}), 400
    try:
        result = get_cloudflare_crawler_policy(data["project_key"])
        return jsonify(result)
    except CloudflareError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception("get_cloudflare_crawler_policy failed")
        return jsonify({"error": sanitize_error_message(str(exc))}), 500


@cloudflare_bp.route("/update_cloudflare_crawler_policy", methods=["POST"])
def update_cloudflare_crawler_policy_endpoint():
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data, required_fields=["project_key"])
    if not is_valid:
        return jsonify({"error": error_msg}), 400
    try:
        allow = _parse_allow_ai_crawlers(data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        result = update_cloudflare_crawler_policy(
            data["project_key"],
            allow_ai_crawlers=allow,
            reason=str(data.get("reason") or ""),
        )
        status_code = 200
        if result.get("status") == "not_configured":
            status_code = 503
        return jsonify(result), status_code
    except CloudflareError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception("update_cloudflare_crawler_policy failed")
        return jsonify({"error": sanitize_error_message(str(exc))}), 500


@cloudflare_bp.route("/check_crawler_access", methods=["POST"])
def check_crawler_access_endpoint():
    data = request.json or {}
    if not (data.get("url") or data.get("project_key")):
        return jsonify({"error": "url or project_key is required"}), 400
    try:
        user_agents = data.get("user_agents")
        if user_agents is not None and not isinstance(user_agents, list):
            user_agents = None
        result = check_crawler_access(
            url=str(data.get("url") or ""),
            project_key=str(data.get("project_key") or ""),
            user_agents=user_agents,
        )
        return jsonify(result)
    except CloudflareError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception("check_crawler_access failed")
        return jsonify({"error": sanitize_error_message(str(exc))}), 500


def get_manifest():
    from bigas.portfolio import portfolio_key_phrase

    keys = portfolio_key_phrase()
    return {
        "name": "Cloudflare edge",
        "description": (
            "Read and update Cloudflare Bot Management / managed robots.txt AI crawler policies "
            "for portfolio sites. Credentials stay on the Bigas server; outside agents never see tokens."
        ),
        "tools": [
            {
                "name": "get_cloudflare_crawler_policy",
                "description": (
                    "Read Cloudflare AI crawler / managed robots.txt policy for a portfolio project "
                    f"({keys}). Requires cloudflare.zone_id in the portfolio for that project."
                ),
                "path": "/mcp/tools/get_cloudflare_crawler_policy",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": f"Portfolio project key ({keys}). Required.",
                        },
                    },
                    "required": ["project_key"],
                },
            },
            {
                "name": "check_crawler_access",
                "description": (
                    "Probe /robots.txt and a homepage GET for common AI crawler user agents "
                    "(ClaudeBot, Google-Extended, GPTBot by default)."
                ),
                "path": "/mcp/tools/check_crawler_access",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": f"Portfolio key ({keys}); resolves the primary site URL.",
                        },
                        "url": {
                            "type": "string",
                            "description": (
                                "Portfolio site URL. When project_key is also set, the host must "
                                "be one of that project's sites. Optional if project_key maps to a site."
                            ),
                        },
                        "user_agents": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "User-Agent strings to test.",
                        },
                    },
                },
            },
            {
                "name": "update_cloudflare_crawler_policy",
                "description": (
                    "Request a change to Cloudflare AI crawler blocking for a portfolio site. "
                    f"Pass project_key ({keys}) and allow_ai_crawlers (default true). "
                    "Outside agents at Operate level wait for cockpit approval before the API runs."
                ),
                "path": "/mcp/tools/update_cloudflare_crawler_policy",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": f"Portfolio project key ({keys}). Required.",
                        },
                        "allow_ai_crawlers": {
                            "type": "boolean",
                            "description": "True to allow AI crawlers (disable Cloudflare blocks). Default true.",
                        },
                        "reason": {
                            "type": "string",
                            "description": "Why the change is needed (shown on the approval card).",
                        },
                        "_intent": {
                            "type": "string",
                            "description": "Owner-facing reason for the approval card.",
                        },
                    },
                    "required": ["project_key"],
                },
            },
        ],
    }
