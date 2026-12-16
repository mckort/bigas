"""Access levels and the policy decision for one tool call.

``decide`` is a pure function: it gets the agent, the tool, the gateway state
and today's counters, and returns allow, deny or hold with a plain-language
reason the agent can act on.
"""
from __future__ import annotations

import math
import time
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
_OPERATE_DIRECT_TOOLS = frozenset(
    {
        "trigger_deployment",
        "fix_failed_deployment",
        "create_release_notes",
        "ship_project_release",
        "mark_project_release_released",
        "cherry_pick_hotfix",
    }
)
_DEPLOY_SITES_DIRECT = frozenset({"trigger_deployment", "fix_failed_deployment"})
_RELEASES_DIRECT = frozenset(
    {
        "create_release_notes",
        "ship_project_release",
        "mark_project_release_released",
        "cherry_pick_hotfix",
    }
)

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
        "summary": (
            "Look, plus create and move cards, open PRs, and launch Cursor implement through merge. "
            "Drafts X/email/Dev.to. Never deploys or live-publishes."
        ),
        "run": {LOOK, PROPOSE},
        "hold": set(),
        "limits": {"calls_per_hour": 300, "proposals_per_day": 20, "approval_requests_per_day": 10},
    },
    "operate": {
        "label": "Operate",
        "summary": (
            "Propose, plus deploy, release, and hotfix directly on Operate projects. "
            "Live publish follows the External communication matrix (email never Auto)."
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

# Temporary Outside-agent raises last this many hours, then fall back to permanent overrides.
LIMIT_BOOST_HOURS = 24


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


def permanent_level_limits(agent: Dict[str, Any]) -> Dict[str, int]:
    """Level defaults plus permanent overrides — ignores temporary boosts."""
    level = LEVELS.get(agent.get("level") or "", {})
    limits = dict(level.get("limits") or {})
    for key, value in (agent.get("limits") or {}).items():
        if key in LIMIT_WINDOWS and isinstance(value, int) and value >= 0:
            limits[key] = value
    return limits


def active_limit_boost(boost: Any, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Return ``{max, until}`` when the boost is still in force, else None."""
    if not isinstance(boost, dict):
        return None
    until = boost.get("until")
    max_v = boost.get("max")
    # bool subclasses int, so isinstance(True, int) is true. Reject it before
    # treating True as a timestamp or a max of 1.
    if isinstance(until, bool) or isinstance(max_v, bool):
        return None
    if not isinstance(until, (int, float)) or not isinstance(max_v, int) or max_v < 0:
        return None
    try:
        until_f = float(until)
    except (TypeError, ValueError, OverflowError):
        return None
    # NaN and inf compare false against `until <= now`, which would never expire.
    if not math.isfinite(until_f):
        return None
    ts = time.time() if now is None else now
    if until_f <= ts:
        return None
    return {"max": max_v, "until": until_f}


def level_limits(agent: Dict[str, Any], now: Optional[float] = None) -> Dict[str, int]:
    limits = permanent_level_limits(agent)
    ts = time.time() if now is None else now
    for key, boost in (agent.get("limit_boosts") or {}).items():
        if key not in LIMIT_WINDOWS:
            continue
        active = active_limit_boost(boost, ts)
        if active is not None:
            limits[key] = active["max"]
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


def _projects_all_operate(agent: Dict[str, Any], tool: str, arguments: Optional[Dict[str, Any]]) -> bool:
    projects = agent.get("projects")
    if not isinstance(projects, dict) or not projects:
        return False
    if arguments is not None:
        keys, _ = gw_services.extract_project_keys(tool, arguments)
        if not keys:
            return False
        return all(gw_services.project_mode(agent, pk) == "operate" for pk in keys)
    return any((m or "").lower() == "operate" for m in projects.values())


def _deploy_sites_operate_direct_eligible(
    agent: Dict[str, Any], tool: str, arguments: Optional[Dict[str, Any]]
) -> bool:
    if gw_services.service_mode(agent, "deploy_sites") != gw_services.SERVICE_WRITE:
        return False
    return _projects_all_operate(agent, tool, arguments)


def operate_act_runs_direct(
    agent: Dict[str, Any], tool: str, arguments: Optional[Dict[str, Any]] = None
) -> bool:
    """True when Operate + matching service Write may run a deploy-family tool without approval."""
    tool = (tool or "").strip()
    if tool not in _OPERATE_DIRECT_TOOLS:
        return False
    if is_financial(tool):
        return False
    if tool in _DEPLOY_SITES_DIRECT:
        if gw_services.service_mode(agent, "deploy_sites") != gw_services.SERVICE_WRITE:
            return False
    if tool in _RELEASES_DIRECT:
        if gw_services.service_mode(agent, "releases_hotfixes") != gw_services.SERVICE_WRITE:
            return False
    return _projects_all_operate(agent, tool, arguments)


def trigger_deployment_runs_direct(
    agent: Dict[str, Any], tool: str, arguments: Optional[Dict[str, Any]] = None
) -> bool:
    """Backward-compatible alias: Operate + deploy_sites Write for trigger_deployment."""
    if (tool or "").strip() != _TRIGGER_DEPLOYMENT:
        return False
    return operate_act_runs_direct(agent, tool, arguments)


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
    operate_direct = operate_act_runs_direct(agent, tool, None)
    if not _service_allows_tool(agent, tool) and not safety_named and not operate_direct:
        return False
    if operate_direct:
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


def _over_limit(
    agent: Dict[str, Any],
    tier: str,
    name: str,
    used: Optional[Dict[str, int]],
    counters: List[str],
) -> Optional[Decision]:
    limits = level_limits(agent)
    used = used or {}
    for key in counters:
        cap = limits.get(key)
        if cap is not None and used.get(key, 0) >= cap:
            return Decision(
                DENY,
                tier,
                f"{name} has used all {cap} {LIMIT_LABELS[key]}. The limit resets automatically.",
                "limit_reached",
            )
    return None


def _live_outbound_channel(channel: Optional[str]) -> bool:
    if not channel or channel not in gw_services.OUTBOUND_CHANNELS:
        return False
    meta = gw_services.OUTBOUND_CHANNEL_META.get(channel) or {}
    return bool(meta.get("connected", True))


def _decide_outbound(
    agent: Dict[str, Any],
    tool: str,
    arguments: Optional[Dict[str, Any]],
    *,
    tier: str,
    name: str,
    used: Optional[Dict[str, int]],
) -> Optional[Decision]:
    """Gate live publish / Discord post / email recipient tools via the outbound matrix.

    Returns None when the call is not outbound-gated, and when a Discord
    side-effect is Auto on every named project so ``decide`` still applies that
    tool's tier, safety tags, and limits.

    Every named project is checked. Any non-Operate project or Off channel
    denies. Any Needs you (or a channel that is never Auto) holds. Auto is
    returned only after every project passes.
    """
    channel = gw_services.resolve_outbound_channel(tool, arguments)
    discord_side_effect = channel == "discord" and tool != "publish_external_channel"
    if discord_side_effect and not gw_services.discord_post_requested(arguments):
        return None
    if tool == "publish_external_channel" and not _live_outbound_channel(channel):
        raw = str((arguments or {}).get("channel") or "").strip()
        shown = raw or (channel or "")
        return Decision(
            DENY,
            tier,
            f"Channel '{shown}' is not a connected external communication channel. "
            "Use x, Discord, Dev.to, or email.",
            "outbound_channel_unsupported",
        )
    if not channel:
        return None

    keys, _ = gw_services.extract_project_keys(tool, arguments or {})
    if not keys:
        return Decision(
            DENY,
            tier,
            f"{tool} needs a project_key, issue key, or repo for external communication.",
            "project_unknown",
        )

    label = (gw_services.OUTBOUND_CHANNEL_META.get(channel) or {}).get("label") or channel
    hold_project: Optional[str] = None
    for pk in keys:
        if gw_services.project_mode(agent, pk) != "operate":
            return Decision(
                DENY,
                tier,
                f"Live {label} on project '{pk}' needs Operate. "
                f"Draft without publishing, or ask the owner to raise the project.",
                "outbound_level_too_low",
            )
        mode = gw_services.outbound_mode(agent, pk, channel)
        if mode == gw_services.OUTBOUND_OFF:
            return Decision(
                DENY,
                tier,
                f"{label} is Off for {name} on project '{pk}'. "
                "The owner can set Needs you or Auto under External communication.",
                "outbound_off",
            )
        if mode == gw_services.OUTBOUND_APPROVE or channel in gw_services.OUTBOUND_NEVER_AUTO:
            if hold_project is None:
                hold_project = pk

    if hold_project is not None:
        limits = level_limits(agent)
        counters = _configured_counters(limits, ("calls_per_hour", "approval_requests_per_day"))
        blocked = _over_limit(agent, tier, name, used, counters)
        if blocked is not None:
            return blocked
        email_note = (
            " Email is never Auto."
            if channel in gw_services.OUTBOUND_NEVER_AUTO
            else ""
        )
        return Decision(
            HOLD,
            tier,
            f"{label} for project '{hold_project}' needs the owner's approval "
            f"(External communication is Needs you).{email_note} "
            "It runs once they approve; check with get_approval_status.",
            "outbound_approve",
            counters,
        )

    # Every project is Auto. Discord side-effects still follow the tool's own policy.
    if discord_side_effect:
        return None

    limits = level_limits(agent)
    counters = _configured_counters(limits, ("calls_per_hour",))
    blocked = _over_limit(agent, tier, name, used, counters)
    if blocked is not None:
        return blocked
    return Decision(ALLOW, tier, counters=counters)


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

    if tool == "update_ticket" and gw_services.update_ticket_targets_implement(arguments):
        keys, _ = gw_services.extract_project_keys(tool, arguments)
        pk = keys[0] if keys else None
        if not gw_services.agent_may_cursor_implement(agent, project_key=pk):
            return Decision(
                DENY,
                tier,
                f"Moving cards into {gw_services.IMPLEMENT_COLUMN} needs Propose or Operate "
                f"on the project for {name} (development module, CURSOR_API_KEY, and monthly cap).",
                "cursor_implement_off",
            )
        from bigas.portfolio import repo_map

        for project in keys:
            if project and not repo_map().get(project):
                return Decision(
                    DENY,
                    tier,
                    f"Portfolio project '{project}' repository not configured in bigas.portfolio.yaml.",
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

    outbound = _decide_outbound(agent, tool, arguments, tier=tier, name=name, used=used)
    if outbound is not None:
        return outbound

    if operate_act_runs_direct(agent, tool, arguments) or operate_release_deploy_runs_direct(
        agent, tool, arguments
    ):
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
