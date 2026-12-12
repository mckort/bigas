"""GPW-specific HTTP routes (staging status webhook)."""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

from bigas.resources.devops.self_healing import webhook_secret
from bigas.resources.product.jira_automation.service import (
    extract_webhook_secret_from_headers,
    verify_webhook_secret,
)

logger = logging.getLogger(__name__)

gpw_staging_bp = Blueprint("gpw_staging_bp", __name__)


@gpw_staging_bp.route("/gpw_staging_status", methods=["POST"])
def gpw_staging_status_endpoint():
    """
    Progress line from the GPW update-staging workflow.

    Auth: X-Bigas-Webhook-Secret (same value as GITHUB_WEBHOOK_SECRET).
    Body: {"message": "Update staging: building develop image abc1234."}
    """
    secret = webhook_secret()
    header_secret = extract_webhook_secret_from_headers(request.headers)
    if not secret or not verify_webhook_secret(header_secret, secret):
        return jsonify({"error": "unauthorized"}), 401

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "invalid payload"}), 400
    message = str(data.get("message") or "").strip()
    if not message:
        return jsonify({"error": "message is required"}), 400
    if len(message) > 500:
        message = message[:497] + "..."

    from gpw_staging.pipeline import post_staging_status

    post_staging_status(message)
    return jsonify({"ok": True})