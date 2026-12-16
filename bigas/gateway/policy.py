"""Access levels and the policy decision for one tool call.

``decide`` is a pure function: it gets the agent, the tool, the gateway state
and today's counters, and returns allow, deny or hold with a plain-language
reason the agent can act on.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatch
from typing import Any, Dict, Iterable, List, Optional

from bigas.gateway import services as gw_services
from bigas.gateway.tiers import (
    ACT,
    LOOK,
    NEVER,
    OPERATE_RELEASE_DEPLOY_TOOLS,
    PROPOSE,
    TIER_LABELS,
    is_financial,
    requires_safety_approval,
    tool_tier,
)

_TRIGGER_DEPLOYMENT = "trigger_deployment"

ALLOW = "allow"
DENY = "deny"
HOLD = "hold"

OWNER = "owner"

# Level → which tiers run, which are held, and the default limits.
LEVELS: Dict[str, Dict[str, Any]] = {
    "look": {
        "label": "Look",
        "summary": "Reads reports, analytics, tickets and deploy status. Changes nothing.",
        "run": {LOOK},
        "hold": set(),
        "limits": {"calls_per_hour": 300, "approval_requests_per_day": 10},
    },
    "propose": {
        "label": "Propose",
        "summary": "Look, plus creates tickets, PRs and drafts you can review. Never deploys, sends or publishes.",
        "run": {LOOK, PROPOSE},
        "hold": set(),
        "limits": {"calls_per_hour": 300, "proposals_per_day": 20, "approval_requests_per_day": 10},
    },
    "operate": {
        "label": "Operate",
        "summary": (
            "Propose, plus deploy, release, or send on Operate projects with matching services on Write. "
            "trigger_deployment runs directly when Deploy / sites is on Write; other Act tools wait for approval."
        ),
        "run": {LOOK, PROPOSE},
        "hold": {ACT},
        "limits": {"calls_per_hour": 300, "proposals_per_day": 20, "approval_requests_per_day": 10},
    },
}

LEVEL_ORDER = ["look", "propose", "operate"]

LIMIT_LABELS = {
    "calls_per_hour": "calls per hour",
    "proposals_per_day": "proposals per day",
    "approval_requests_per_day": "approval requests per day",
}

LIMIT_WINDOWS = {
    "calls_per_hour": 3600,
    "proposals_per_day": 86400,
    "approval_requests_per_day": 86400,
}


@dataclass
class Decision:
    outcome: str
    tier: str
    reason: str = ""
    code: str = ""
    counters: List[str] = field(default_factory=list)  # limits this call counts against when it runs

    @property
    def allowed(self) -> bool:
        return self.outcome == ALLOW


def level_limits(agent: Dict[str, Any]) -> Dict[str, int]:
    level = LEVELS.get(agent.get("level") or "", {})
    limits = dict(level.get("limits") or {})
    for key, value in (agent.get("limits") or {}).items():
        if key in LIMIT_WINDOWS and isinstance(value, int) and value >= 0:
            limits[key] = value
    return limits


def _matches(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch(name, p) for p in patterns or [])


def _configured_counters(limits: Dict[str, int], names: Iterable[str]) -> List[str]:
    """Limit names this call counts against. Skip limits the level does not set."""
    return [name for name in names if name in limits]


def _service_allows_tool(agent: Dict[str, Any], tool: str) -> bool:
    defn = gw_services.service_for_tool(tool)
    if defn is None:
        return False
    mode = gw_services.service_mode(agent, defn.id)
    if mode == gw_services.SERVICE_OFF:
        return False
    if gw_services.tool_requires_write_capability(tool):
        if mode != gw_services.SERVICE_WRITE:
            return False
    elif mode == gw_services.SERVICE_OFF:
        return False
    return True


def _tier_visible_for_level(level_key: str, tier: str, *, allow: List[str], tool: str) -> bool:
    level = LEVELS.get(level_key or "")
    if not level:
        return False
    in_level = tier in level["run"] or tier in level["hold"]
    if in_level:
        return True
    return bool(requires_safety_approval(tool) and allow and _matches(tool, allow))


def _any_project_allows_visible(agent: Dict[str, Any], tool: str, tier: str, allow: List[str]) -> bool:
    projects = agent.get("projects")
    if not isinstance(projects, dict) or not projects:
        return False
    for pk, mode in projects.items():
        if (mode or gw_services.PROJECT_OFF).lower() == gw_services.PROJECT_OFF:
            continue
        if _tier_visible_for_level(mode, tier, allow=allow, tool=tool):
            return True
    return False


def _deploy_sites_operate_direct_eligible(
    agent: Dict[str, Any], tool: str, arguments: Optional[Dict[str, Any]]
) -> bool:
    if gw_services.service_mode(agent, "deploy_sites") != gw_services.SERVICE_WRITE:
        return False
    projects = agent.get("projects")
    if not isinstance(projects, dict) or not projects:
        return False
    if arguments is not None:
        keys, _ = gw_services.extract_project_keys(tool, arguments)
        if not keys:
            return False
        return all(gw_services.project_mode(agent, pk) == "operate" for pk in keys)
    return any((m or "").lower() == "operate" for m in projects.values())


def trigger_deployment_runs_direct(
    agent: Dict[str, Any], tool: str, arguments: Optional[Dict[str, Any]] = None
) -> bool:
    """True when Operate + deploy_sites Write may run trigger_deployment without approval."""
    name = (tool or "").strip()
    if name != _TRIGGER_DEPLOYMENT:
        return False
    if is_financial(name):
        return False
    return _deploy_sites_operate_direct_eligible(agent, name, arguments)


def operate_release_deploy_runs_direct(
    agent: Dict[str, Any], tool: str, arguments: Optional[Dict[str, Any]] = None
) -> bool:
    """True when Operate + deploy_sites Write may run versioned prepare/deploy MCP tools."""
    name = (tool or "").strip()
    if name not in OPERATE_RELEASE_DEPLOY_TOOLS:
        return False
    if is_financial(name):
        return False
    return _deploy_sites_operate_direct_eligible(agent, name, arguments)


def _operate_deploy_direct(agent: Dict[str, Any], tool: str, arguments: Optional[Dict[str, Any]]) -> bool:
    return trigger_deployment_runs_direct(agent, tool, arguments) or operate_release_deploy_runs_direct(
        agent, tool, arguments
    )


def effective_level_key(agent: Dict[str, Any], tool: str, arguments: Optional[Dict[str, Any]]) -> str:
    """Level used for tier gating: per-project when scoped, else agent preset level."""
    defn = gw_services.service_for_tool(tool)
    if defn and defn.scope == "project":
        keys, _ = gw_services.extract_project_keys(tool, arguments)
        if keys:
            modes = [
                gw_services.project_mode(agent, k)
                for k in keys
                if gw_services.project_mode(agent, k) != gw_services.PROJECT_OFF
            ]
            if modes:
                return gw_services.strictest_project_level(modes) or (agent.get("level") or "")
        projects = agent.get("projects")
        if isinstance(projects, dict) and projects:
            return gw_services.strictest_project_level(
                m for m in projects.values() if (m or "").lower() != gw_services.PROJECT_OFF
            ) or (agent.get("level") or "")
    return agent.get("level") or ""


def tool_visible(agent: Dict[str, Any], tool: str) -> bool:
    """Whether the tool shows in this agent's tools/list (it may still be held)."""
    if agent.get("kind") == OWNER:
        return True
    name = (tool or "").strip()
    if name in OPERATE_RELEASE_DEPLOY_TOOLS:
        if _matches(name, agent.get("deny_tools") or []):
            return False
        allow = agent.get("allow_tools") or []
        if allow and not _matches(name, allow):
            return False
        return operate_release_deploy_runs_direct(agent, name, None)
    tier = tool_tier(tool)
    if tier == NEVER:
        return False
    allow = list(agent.get("allow_tools") or [])
    safety_named = requires_safety_approval(tool) and allow and _matches(tool, allow)
    deploy_direct = _operate_deploy_direct(agent, tool, None)
    if not _service_allows_tool(agent, tool) and not safety_named and not deploy_direct:
        return False
    if deploy_direct:
        if _matches(tool, agent.get("deny_tools") or []):
            return False
        if allow and not _matches(tool, allow):
            return False
        return True
    level_key = agent.get("level") or ""
    defn = gw_services.service_for_tool(tool)
    if defn and defn.scope == "project":
        if not _any_project_allows_visible(agent, tool, tier, allow):
            return False
    else:
        if not _tier_visible_for_level(level_key, tier, allow=allow, tool=tool):
            return False
    if _matches(tool, agent.get("deny_tools") or []):
        return False
    if allow and not _matches(tool, allow):
        return False
    return True


def decide(
    agent: Dict[str, Any],
    tool: str,
    *,
    paused: bool = False,
    used: Optional[Dict[str, int]] = None,
    arguments: Optional[Dict[str, Any]] = None,
) -> Decision:
    """Allow, deny or hold one call. ``used`` maps limit name → count in its current window."""
    tier = tool_tier(tool)
    name = agent.get("name") or agent.get("id") or "this agent"

    if agent.get("kind") == OWNER:
        return Decision(ALLOW, tier)

    if paused:
        return Decision(
            DENY, tier, f"Outside agents are paused by the owner. Try again later.", "paused"
        )
    if agent.get("suspended"):
        return Decision(DENY, tier, f"{name} is paused by the owner.", "agent_paused")

    level_key = agent.get("level") or ""
    level = LEVELS.get(level_key)
    if not level:
        return Decision(DENY, tier, f"{name} has no access level set.", "no_level")

    if tier == NEVER:
        return Decision(DENY, tier, f"{tool} is not available to outside agents.", "never")

    if (tool or "").strip() in OPERATE_RELEASE_DEPLOY_TOOLS:
        # None and {} are both a call with no project. tools/list visibility
        # still uses operate_release_deploy_runs_direct(..., None) so an Operate
        # project can see the tool before a project_key is chosen.
        release_args = arguments if arguments is not None else {}
        if not operate_release_deploy_runs_direct(agent, tool, release_args):
            return Decision(
                DENY,
                tier,
                f"{tool} requires Operate access on the project and Deploy / sites on Write.",
                "level_too_low",
            )

    defn = gw_services.service_for_tool(tool)
    if defn is None:
        return Decision(
            DENY,
            tier,
            f"{tool} is not available to outside agents until it is classified.",
            "unmapped_tool",
        )

    mode = gw_services.service_mode(agent, defn.id)
    if mode == gw_services.SERVICE_OFF:
        return Decision(
            DENY,
            tier,
            f"The owner has turned off {defn.label} for {name}.",
            "service_off",
        )

    if gw_services.discord_post_requested(arguments):
        discord_mode = gw_services.service_mode(agent, "discord")
        if discord_mode != gw_services.SERVICE_WRITE:
            return Decision(
                DENY,
                tier,
                f"Discord posting is off for {name}; run the report without post_to_discord.",
                "discord_off",
            )

    if tool == "update_ticket" and gw_services.update_ticket_targets_implement(arguments):
        if gw_services.effective_cursor_implement_mode(agent) != gw_services.SERVICE_WRITE:
            return Decision(
                DENY,
                tier,
                f"Moving cards into {gw_services.IMPLEMENT_COLUMN} needs Cursor implement on Write "
                f"for {name} (Operate level, development module, CURSOR_API_KEY, and monthly cap).",
                "cursor_implement_off",
            )
        keys, _ = gw_services.extract_project_keys(tool, arguments)
        from bigas.portfolio import repo_map

        for pk in keys:
            if pk and not repo_map().get(pk):
                return Decision(
                    DENY,
                    tier,
                    f"Portfolio project '{pk}' repository not configured in bigas.portfolio.yaml.",
                    "portfolio_repo_missing",
                )

    # Empty {} is a real call (MCP sends it). None means "no call arguments"
    # (explain / visibility) and does not invent a project.
    if defn.scope == "project" and arguments is not None:
        keys, _ = gw_services.extract_project_keys(tool, arguments)
        if not keys:
            return Decision(
                DENY,
                tier,
                f"{tool} needs a project_key, issue key, or repo in the call arguments.",
                "project_unknown",
            )
        for pk in keys:
            pmode = gw_services.project_mode(agent, pk)
            effective = LEVELS.get(pmode or "")
            if pmode == gw_services.PROJECT_OFF or not pmode or not effective:
                return Decision(
                    DENY,
                    tier,
                    f"Access denied: agent is not authorized for project '{pk}'.",
                    "project_denied",
                )
            if tier not in effective["run"] and tier not in effective["hold"]:
                needed = "operate" if tier == ACT else "propose"
                return Decision(
                    DENY,
                    tier,
                    f"{tool} is a {TIER_LABELS[tier]} tool and {name} has {effective['label']} access "
                    f"on project '{pk}'. "
                    f"The owner can raise it to {LEVELS[needed]['label']} in the cockpit.",
                    "level_too_low",
                )

    if _matches(tool, agent.get("deny_tools") or []):
        return Decision(DENY, tier, f"The owner has turned off {tool} for {name}.", "denied_tool")
    allow = agent.get("allow_tools") or []
    if allow and not _matches(tool, allow):
        return Decision(DENY, tier, f"{tool} is not on {name}'s tool list.", "not_allowed")

    level_key = effective_level_key(agent, tool, arguments)
    level = LEVELS.get(level_key)
    if not level:
        return Decision(DENY, tier, f"{name} has no access level set.", "no_level")

    # Write capability before a safety hold. Approving a hold runs the tool, so a
    # Read service must not be able to reach that queue.
    mode = gw_services.service_mode(agent, defn.id)
    if gw_services.tool_requires_write_capability(tool) and mode != gw_services.SERVICE_WRITE:
        return Decision(
            DENY,
            tier,
            f"{tool} needs {defn.label} on Write for {name}.",
            "service_read_only",
        )

    if _operate_deploy_direct(agent, tool, arguments):
        limits = level_limits(agent)
        used = used or {}
        counters = _configured_counters(limits, ("calls_per_hour",))
        for key in counters:
            cap = limits.get(key)
            if cap is not None and used.get(key, 0) >= cap:
                return Decision(
                    DENY,
                    tier,
                    f"{name} has used all {cap} {LIMIT_LABELS[key]}. The limit resets automatically.",
                    "limit_reached",
                )
        return Decision(ALLOW, tier, counters=counters)

    if requires_safety_approval(tool):
        limits = level_limits(agent)
        used = used or {}
        counters = _configured_counters(limits, ("calls_per_hour", "approval_requests_per_day"))
        for key in counters:
            cap = limits.get(key)
            if cap is not None and used.get(key, 0) >= cap:
                return Decision(
                    DENY,
                    tier,
                    f"{name} has used all {cap} {LIMIT_LABELS[key]}. The limit resets automatically.",
                    "limit_reached",
                )
        kind = "financial" if is_financial(tool) else "irreversible"
        return Decision(
            HOLD,
            tier,
            f"{tool} is a {kind} action and needs the owner's approval at every access level. "
            "It runs once they approve it; check with get_approval_status.",
            "approval_required_safety_tier",
            counters,
        )

    if tier not in level["run"] and tier not in level["hold"]:
        needed = "operate" if tier == ACT else "propose"
        return Decision(
            DENY,
            tier,
            f"{tool} is a {TIER_LABELS[tier]} tool and {name} has {level['label']} access. "
            f"The owner can raise it to {LEVELS[needed]['label']} in the cockpit.",
            "level_too_low",
        )

    limits = level_limits(agent)
    used = used or {}
    counters = ["calls_per_hour"]
    if tier == PROPOSE:
        counters.append("proposals_per_day")
    if tier in level["hold"]:
        counters = ["calls_per_hour", "approval_requests_per_day"]
    counters = _configured_counters(limits, counters)
    for key in counters:
        cap = limits.get(key)
        if cap is not None and used.get(key, 0) >= cap:
            return Decision(
                DENY,
                tier,
                f"{name} has used all {cap} {LIMIT_LABELS[key]}. The limit resets automatically.",
                "limit_reached",
            )

    if tier in level["hold"]:
        return Decision(
            HOLD,
            tier,
            f"{tool} needs the owner's approval. It runs once they approve it; "
            "check with get_approval_status.",
            "needs_approval",
            counters,
        )
    return Decision(ALLOW, tier, counters=counters)


def explain(agent: Dict[str, Any], tool_names: Iterable[str]) -> Dict[str, List[str]]:
    """Group the tools an agent can see by what happens when it calls them."""
    out: Dict[str, List[str]] = {"runs": [], "needs_approval": [], "not_available": []}
    for tool in sorted(set(tool_names)):
        if not tool_visible(agent, tool):
            out["not_available"].append(tool)
            continue
        d = decide(agent, tool)
        # decide() with no arguments now requires a project_key, so whoami would
        # otherwise hide a tool the agent can run on an Operate project. Paused
        # and suspended agents still land in not_available (different deny code).
        if (
            (tool or "").strip() in OPERATE_RELEASE_DEPLOY_TOOLS
            and d.outcome == DENY
            and d.code == "level_too_low"
            and operate_release_deploy_runs_direct(agent, tool, None)
        ):
            out["runs"].append(tool)
            continue
        if d.outcome == HOLD:
            out["needs_approval"].append(tool)
        elif d.outcome == ALLOW:
            out["runs"].append(tool)
        else:
            out["not_available"].append(tool)
    return out
