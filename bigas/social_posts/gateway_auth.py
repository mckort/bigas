"""Auth and scope helpers for social-post MCP tools called via the agent gateway."""
from __future__ import annotations

from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple

from flask import jsonify

from bigas.access import is_valid_mcp_credential, provided_mcp_credential, unauthorized_response
from bigas.gateway import services as gw_services
from bigas.providers.notifications.x import TWEET_MAX_CHARS
from bigas.social_posts.models import SOCIAL_POST_STATUSES
from bigas.tickets.claims import current_gateway_agent, is_outside_gateway_agent

OUTSIDE_AGENT_SETTABLE_STATUSES: FrozenSet[str] = frozenset({"scheduled", "paused", "cancelled"})
OUTSIDE_AGENT_EDITABLE_STATUSES: FrozenSet[str] = frozenset({"scheduled", "paused"})


def _owner_agent() -> bool:
    agent = current_gateway_agent()
    return isinstance(agent, dict) and str(agent.get("kind") or "").strip().lower() == "owner"


def require_owner_mcp_or_outside_agent():
    """Owner access key, owner MCP session, or an outside agent (gateway dispatch)."""
    agent = current_gateway_agent()
    if is_outside_gateway_agent(agent):
        return None
    if _owner_agent():
        return None
    if not is_valid_mcp_credential(provided_mcp_credential()):
        return unauthorized_response({"detail": "Invalid or missing access key"})
    return None


def require_owner_mcp_only():
    """Owner access key only — rejects outside agents even when the gateway forwarded a key."""
    if is_outside_gateway_agent(current_gateway_agent()):
        return jsonify({"ok": False, "error": "seed_social_posts is owner-only"}), 403
    if _owner_agent():
        return None
    if not is_valid_mcp_credential(provided_mcp_credential()):
        return unauthorized_response({"detail": "Invalid or missing access key"})
    return None


def allowed_project_keys(agent: Dict[str, Any]) -> Set[str]:
    projects = agent.get("projects")
    if not isinstance(projects, dict):
        return set()
    out: Set[str] = set()
    for key, mode in projects.items():
        pk = str(key or "").strip().upper()
        mode_s = str(mode or "").strip().lower()
        if pk and mode_s and mode_s != gw_services.PROJECT_OFF:
            out.add(pk)
    return out


def project_readable(agent: Dict[str, Any], project_key: str) -> bool:
    pk = str(project_key or "").strip().upper()
    if not pk:
        return False
    mode = gw_services.project_mode(agent, pk)
    return bool(mode) and mode != gw_services.PROJECT_OFF


def project_writable(agent: Dict[str, Any], project_key: str) -> bool:
    pk = str(project_key or "").strip().upper()
    if not pk:
        return False
    mode = gw_services.project_mode(agent, pk)
    return mode in ("propose", "operate")


def filter_posts_for_agent(
    posts: List[Dict[str, Any]], agent: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """Keep rows the agent may read: allowed projects, and channel ``x`` only.

    ``x_twitter`` Write does not grant other queued channels.
    """
    allowed = allowed_project_keys(agent)
    if not allowed:
        return []
    return [
        p
        for p in posts
        if str(p.get("project_key") or "").strip().upper() in allowed
        and str(p.get("channel") or "").strip().lower() == "x"
    ]


def validate_outside_status(status: Optional[str], *, required: bool = False) -> Optional[str]:
    raw = str(status or "").strip().lower()
    if not raw:
        if required:
            return "status is required"
        return None
    if raw not in SOCIAL_POST_STATUSES:
        return "status must be one of: " + ", ".join(sorted(SOCIAL_POST_STATUSES))
    if raw not in OUTSIDE_AGENT_SETTABLE_STATUSES:
        return (
            "Outside agents may only set status to scheduled, paused, or cancelled "
            "(not publishing, posted, or failed)"
        )
    return None


def validate_text_length(text: str) -> Optional[str]:
    """Reject empty or over-long copy. Length is measured after strip, matching create."""
    body = str(text or "").strip()
    if not body:
        return "text is required"
    if len(body) > TWEET_MAX_CHARS:
        return f"text must be at most {TWEET_MAX_CHARS} characters for X"
    return None


def deny_if_project_forbidden(
    agent: Dict[str, Any], project_key: str, *, write: bool
) -> Optional[Tuple[Any, int]]:
    pk = str(project_key or "").strip().upper()
    if not pk:
        return jsonify({"ok": False, "error": "project_key is required"}), 400
    check = project_writable if write else project_readable
    if not check(agent, pk):
        return (
            jsonify(
                {
                    "ok": False,
                    "error": f"Access denied: agent is not authorized for project '{pk}'.",
                }
            ),
            403,
        )
    return None


def agent_created_by(agent: Dict[str, Any]) -> str:
    aid = str(agent.get("id") or "").strip()
    return f"agent:{aid}" if aid else "agent:unknown"