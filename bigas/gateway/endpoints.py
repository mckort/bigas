"""Cockpit API for the agent gateway: connect agents, change levels, approve requests.

Signed-in owner only (same login as the cockpit). When ``CHAT_ADMIN_EMAILS`` is
set, only those accounts may manage agents and approve.
"""
from __future__ import annotations

import logging
import math

from flask import Blueprint, current_app, g, jsonify, request

from bigas.chat.auth import chat_admin_emails, is_chat_admin, require_chat_auth
from bigas.gateway import audit_api, budget, policy, services as gw_services
from bigas.gateway import service as gw
from bigas.gateway.store import valid_audit_cursor
from bigas.mcp_urls import mcp_public_base_url

logger = logging.getLogger(__name__)

gateway_bp = Blueprint("gateway_bp", __name__, url_prefix="/api/gateway")


def _owner_error():
    user = getattr(g, "chat_user", None) or {}
    if chat_admin_emails() and not is_chat_admin(user):
        return jsonify({"error": "Only an admin can manage outside agents."}), 403
    if not gw.gateway_enabled():
        return jsonify({"error": "The agent gateway is off. Set BIGAS_AGENT_GATEWAY=on to use it."}), 409
    return None


def _who() -> str:
    user = getattr(g, "chat_user", None) or {}
    return str(user.get("email") or user.get("uid") or "")


def _tool_names() -> list:
    """Tool names from the live manifest (empty if it cannot be built)."""
    try:
        with current_app.test_client() as client:
            header = current_app.config.get("BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key")
            keys = sorted(current_app.config.get("BIGAS_ACCESS_KEYS") or [])
            resp = client.get("/mcp/manifest", headers={header: keys[0]} if keys else {})
            data = resp.get_json(silent=True) or {}
        return sorted({t.get("name") for t in data.get("tools", []) if isinstance(t, dict) and t.get("name")})
    except Exception:
        return []


def _err(exc: Exception, status: int = 400):
    return jsonify({"error": str(exc)}), status


@gateway_bp.route("", methods=["GET"])
@require_chat_auth
def overview():
    """Everything the cockpit shows: on/off, pause switch, agents, pending approvals, levels."""
    if not gw.gateway_enabled():
        return jsonify({"enabled": False})
    err = _owner_error()
    if err:
        return err
    return jsonify(
        {
            "enabled": True,
            "paused": gw.is_paused(),
            "agents": [gw.agent_view(a) for a in gw.list_agents()],
            "usage": budget.gateway_usage_summary(),
            "cursor_cap": {
                "monthly_runs_limit": budget.get_cursor_runs_limit(),
                "used": budget.cursor_runs_used(),
            },
            "approvals": [gw.approval_view(a) for a in gw.pending_approvals()],
            "levels": [
                {"id": key, "label": policy.LEVELS[key]["label"], "summary": policy.LEVELS[key]["summary"]}
                for key in policy.LEVEL_ORDER
            ],
            "catalog": {
                "projects": gw_services.portfolio_keys_for_ui(),
                "services": gw_services.catalog_for_api(),
                "outbound_channels": gw_services.outbound_catalog_for_api(),
            },
        }
    )


@gateway_bp.route("/catalog", methods=["GET"])
@require_chat_auth
def gateway_catalog():
    err = _owner_error()
    if err:
        return err
    return jsonify(
        {
            "projects": gw_services.portfolio_keys_for_ui(),
            "services": gw_services.catalog_for_api(),
            "outbound_channels": gw_services.outbound_catalog_for_api(),
            "project_modes": list(gw_services.PROJECT_MODES),
            "service_modes": list(gw_services.SERVICE_MODES),
            "outbound_modes": list(gw_services.OUTBOUND_MODES),
        }
    )


@gateway_bp.route("/agents", methods=["POST"])
@require_chat_auth
def connect():
    err = _owner_error()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    try:
        agent, token = gw.connect_agent(
            body.get("name") or "",
            body.get("level") or "",
            created_by=_who(),
            projects=body.get("projects"),
            services=body.get("services"),
            outbound=body.get("outbound"),
        )
    except gw.GatewayError as exc:
        return _err(exc)
    return jsonify(
        {
            "agent": gw.agent_view(agent),
            "token": token,
            "mcp_url": f"{mcp_public_base_url()}/mcp",
            "instructions": gw.connect_instructions(token, mcp_public_base_url()),
        }
    ), 201


@gateway_bp.route("/agents/<agent_id>", methods=["GET"])
@require_chat_auth
def agent_detail(agent_id: str):
    err = _owner_error()
    if err:
        return err
    agent = gw.get_agent(agent_id)
    if not agent:
        return jsonify({"error": "No such agent."}), 404
    return jsonify(
        {
            "agent": gw.agent_view(agent, _tool_names()),
            "activity": gw.recent_activity(agent_id),
        }
    )


@gateway_bp.route("/agents/<agent_id>", methods=["PATCH"])
@require_chat_auth
def change_agent(agent_id: str):
    err = _owner_error()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    try:
        kwargs = {
            "level": body.get("level"),
            "name": body.get("name"),
            "suspended": body.get("paused"),
            "allow_tools": body.get("allow_tools"),
            "deny_tools": body.get("deny_tools"),
        }
        if "limits" in body:
            kwargs["limits"] = body.get("limits")
        if "limit_boosts" in body:
            kwargs["limit_boosts"] = body.get("limit_boosts")
        for key in budget.BUDGET_FIELDS:
            if key in body:
                kwargs[key] = body.get(key)
        if body.get("resume_budget"):
            kwargs["resume_budget"] = True
        if "projects" in body:
            kwargs["projects"] = body.get("projects")
        if "services" in body:
            kwargs["services"] = body.get("services")
        if "outbound" in body:
            kwargs["outbound"] = body.get("outbound")
        if body.get("apply_level_preset"):
            kwargs["apply_level_preset"] = True
        if body.get("confirm_projects"):
            kwargs["clear_project_confirmation"] = True
        if "role" in body:
            kwargs["role"] = body.get("role")
        if "heartbeat_interval_sec" in body:
            kwargs["heartbeat_interval_sec"] = body.get("heartbeat_interval_sec")
        agent = gw.update_agent(agent_id, **kwargs)
    except gw.GatewayError as exc:
        return _err(exc, 404 if "No agent" in str(exc) else 400)
    return jsonify({"agent": gw.agent_view(agent)})


@gateway_bp.route("/agents/<agent_id>", methods=["DELETE"])
@require_chat_auth
def delete_agent(agent_id: str):
    err = _owner_error()
    if err:
        return err
    try:
        gw.remove_agent(agent_id)
    except gw.GatewayError as exc:
        return _err(exc, 404)
    return jsonify({"removed": agent_id})


@gateway_bp.route("/agents/<agent_id>/token", methods=["POST"])
@require_chat_auth
def rotate(agent_id: str):
    err = _owner_error()
    if err:
        return err
    try:
        token = gw.new_token(agent_id)
    except gw.GatewayError as exc:
        return _err(exc, 404)
    return jsonify(
        {
            "token": token,
            "mcp_url": f"{mcp_public_base_url()}/mcp",
            "instructions": gw.connect_instructions(token, mcp_public_base_url()),
        }
    )


@gateway_bp.route("/usage", methods=["GET"])
@require_chat_auth
def monthly_usage():
    err = _owner_error()
    if err:
        return err
    month = (request.args.get("month") or "").strip() or None
    rows = []
    for agent in gw.list_agents():
        view = budget.budget_view(agent)
        if month:
            usage = budget.get_monthly_usage(agent["id"], month)
            view["used"] = {
                "calls": usage["calls_total"],
                "operate": usage["calls_operate"],
                "spend": usage["spend_total"],
            }
            view["month"] = month
        view["id"] = agent["id"]
        view["name"] = agent.get("name") or agent["id"]
        rows.append(view)
    return jsonify({"month": month or budget.current_month(), "agents": rows})


@gateway_bp.route("/agents/<agent_id>/budget", methods=["GET", "POST"])
@require_chat_auth
def agent_budget(agent_id: str):
    err = _owner_error()
    if err:
        return err
    agent = gw.get_agent(agent_id)
    if not agent:
        return jsonify({"error": "No such agent."}), 404
    if request.method == "GET":
        return jsonify({"agent_id": agent_id, "budget": budget.budget_view(agent)})
    body = request.get_json(silent=True) or {}
    try:
        kwargs = {k: body.get(k) for k in budget.BUDGET_FIELDS if k in body}
        if body.get("resume_budget"):
            kwargs["resume_budget"] = True
        agent = gw.update_agent(agent_id, **kwargs)
    except gw.GatewayError as exc:
        return _err(exc)
    return jsonify({"agent_id": agent_id, "budget": budget.budget_view(agent)})


@gateway_bp.route("/agents/<agent_id>/resume", methods=["POST"])
@require_chat_auth
def resume_budget(agent_id: str):
    err = _owner_error()
    if err:
        return err
    try:
        agent = gw.update_agent(agent_id, resume_budget=True, suspended=False)
    except gw.GatewayError as exc:
        return _err(exc, 404)
    return jsonify({"agent": gw.agent_view(agent)})


@gateway_bp.route("/settings/cursor-cap", methods=["POST"])
@require_chat_auth
def cursor_cap():
    err = _owner_error()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    raw = body.get("monthly_cursor_runs_limit")
    if raw in (None, ""):
        limit = None
    else:
        try:
            limit = int(raw)
        except (TypeError, ValueError):
            return jsonify({"error": "monthly_cursor_runs_limit must be a whole number."}), 400
        if limit < 0:
            return jsonify({"error": "monthly_cursor_runs_limit must be 0 or more."}), 400
    settings = budget.set_cursor_runs_limit(limit)
    return jsonify(
        {
            "monthly_cursor_runs_limit": budget.get_cursor_runs_limit(),
            "used": budget.cursor_runs_used(),
            "settings": settings,
        }
    )


@gateway_bp.route("/pause", methods=["POST"])
@require_chat_auth
def pause():
    err = _owner_error()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    settings = gw.set_paused(bool(body.get("paused", True)), by=_who())
    return jsonify({"paused": bool(settings.get("paused"))})


@gateway_bp.route("/approvals/<approval_id>/approve", methods=["POST"])
@require_chat_auth
def approve(approval_id: str):
    err = _owner_error()
    if err:
        return err
    try:
        approval = gw.approve_approval(
            approval_id, by=_who(), dispatch=gw.dispatch_with_owner_key(current_app._get_current_object())
        )
    except gw.GatewayError as exc:
        return _err(exc, 409)
    return jsonify({"approval": gw.approval_view(approval)})


@gateway_bp.route("/approvals/<approval_id>/deny", methods=["POST"])
@require_chat_auth
def deny(approval_id: str):
    err = _owner_error()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    try:
        approval = gw.deny_approval(approval_id, by=_who(), note=body.get("note") or "")
    except gw.GatewayError as exc:
        return _err(exc, 409)
    return jsonify({"approval": gw.approval_view(approval)})


@gateway_bp.route("/audit", methods=["GET"])
@require_chat_auth
def list_gateway_audit():
    err = _owner_error()
    if err:
        return err
    agent_id = (request.args.get("agent_id") or request.args.get("agent") or "").strip() or None
    decision = (request.args.get("decision") or "").strip() or None
    exec_status = (request.args.get("exec_status") or "").strip() or None
    project_key = (request.args.get("project_key") or "").strip() or None
    service = (request.args.get("service") or "").strip() or None
    if decision and decision not in audit_api.VALID_DECISIONS:
        return jsonify({"error": f"Unknown decision {decision!r}."}), 400
    if exec_status and exec_status not in audit_api.VALID_EXEC_STATUSES:
        return jsonify({"error": f"Unknown exec_status {exec_status!r}."}), 400
    try:
        limit = int(request.args.get("limit") or 50)
    except (TypeError, ValueError):
        limit = 50
    cursor = (request.args.get("cursor") or "").strip() or None
    if cursor and not valid_audit_cursor(cursor):
        return jsonify({"error": "cursor must be a timestamp and id."}), 400
    since_raw = (request.args.get("since") or "").strip()
    until_raw = (request.args.get("until") or "").strip()
    since = until = None
    if since_raw:
        try:
            since = float(since_raw)
        except (TypeError, ValueError):
            return jsonify({"error": "since must be a timestamp."}), 400
        if not math.isfinite(since):
            return jsonify({"error": "since must be a timestamp."}), 400
    if until_raw:
        try:
            until = float(until_raw)
        except (TypeError, ValueError):
            return jsonify({"error": "until must be a timestamp."}), 400
        if not math.isfinite(until):
            return jsonify({"error": "until must be a timestamp."}), 400
    try:
        items, next_cursor = audit_api.list_audit_page(
            agent_id=agent_id,
            decision=decision,
            exec_status=exec_status,
            project_key=project_key,
            service=service,
            since=since,
            until=until,
            limit=limit,
            cursor=cursor,
        )
    except Exception:
        logger.exception("list_gateway_audit failed agent=%s", agent_id)
        return jsonify({"error": "Could not load audit log. Try again or clear filters."}), 500
    return jsonify({"items": items, "next_cursor": next_cursor})
