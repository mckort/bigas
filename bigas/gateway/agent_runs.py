"""HTTP API for agent run receipts."""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

from bigas.chat.auth import require_chat_auth
from bigas.gateway import receipts
from bigas.gateway import service as gw
from bigas.gateway.endpoints import _owner_error

logger = logging.getLogger(__name__)

agent_runs_bp = Blueprint("agent_runs_bp", __name__, url_prefix="/api/agent-runs")


@agent_runs_bp.route("", methods=["GET"])
@require_chat_auth
def list_agent_runs():
    err = _owner_error()
    if err:
        return err
    if not gw.gateway_enabled():
        return jsonify({"error": "The agent gateway is off."}), 409
    agent = (request.args.get("agent") or request.args.get("agent_id") or "").strip() or None
    card_id = (request.args.get("card_id") or request.args.get("card") or "").strip() or None
    outcome = (request.args.get("outcome") or "").strip() or None
    try:
        limit = int(request.args.get("limit") or 50)
    except (TypeError, ValueError):
        limit = 50
    cursor = (request.args.get("cursor") or "").strip() or None
    try:
        items, next_cursor = receipts.list_receipts(
            agent_id=agent,
            card_id=card_id,
            outcome=outcome,
            limit=limit,
            cursor=cursor,
        )
    except Exception:
        logger.exception("list_agent_runs failed agent=%s card=%s outcome=%s", agent, card_id, outcome)
        return jsonify({"error": "Could not load agent runs. Try again or clear filters."}), 500
    return jsonify({"runs": items, "next_cursor": next_cursor})


@agent_runs_bp.route("/<run_id>", methods=["GET"])
@require_chat_auth
def get_agent_run(run_id: str):
    err = _owner_error()
    if err:
        return err
    if not gw.gateway_enabled():
        return jsonify({"error": "The agent gateway is off."}), 409
    row = receipts.get_receipt(run_id)
    if not row:
        return jsonify({"error": "No such run."}), 404
    view = receipts.receipt_view(row)
    view["markdown"] = receipts.receipt_markdown(row)
    return jsonify({"run": view})