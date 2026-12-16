"""Outside-agent service catalog: tool → service, project extraction, level presets.

Each MCP tool maps to one service with scope ``project``, ``global``, or ``account``.
Service modes are off | read | write. Project modes reuse look | propose | operate | off.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from bigas.gateway.tiers import LOOK, NEVER, tool_tier
from bigas.portfolio import (
    ISSUE_KEY_SEARCH_RE,
    known_project_keys,
    normalize_project_key,
    project_key_from_issue_key,
    repo_map,
    site_to_project_map,
)

SERVICE_OFF = "off"
SERVICE_READ = "read"
SERVICE_WRITE = "write"

PROJECT_OFF = "off"

SERVICE_MODES = (SERVICE_OFF, SERVICE_READ, SERVICE_WRITE)
PROJECT_MODES = (PROJECT_OFF, "look", "propose", "operate")


@dataclass(frozen=True)
class ServiceDefinition:
    id: str
    label: str
    scope: str  # project | global | account
    read_tools: FrozenSet[str]
    write_tools: FrozenSet[str]
    write_available: bool = True
    notes: str = ""


def _s(*names: str) -> FrozenSet[str]:
    return frozenset(n.strip() for n in names if n and n.strip())


CATALOG: Dict[str, ServiceDefinition] = {
    "gateway_meta": ServiceDefinition(
        "gateway_meta",
        "Gateway meta",
        "global",
        _s(
            "gateway_whoami",
            "get_approval_status",
            "list_my_approvals",
            "get_job_status",
            "get_job_result",
        ),
        _s(),
        notes="Always on for connected agents. Job status tools poll any async job, not one project.",
    ),
    "board_tickets": ServiceDefinition(
        "board_tickets",
        "Board / tickets",
        "project",
        _s("search_tickets", "lookup_ticket", "lookup_board_releases"),
        _s(
            "create_ticket",
            "update_ticket",
            "comment_ticket",
            "run_up_next",
            "claim_ticket",
            "heartbeat_ticket",
            "release_ticket",
        ),
    ),
    "github_prs": ServiceDefinition(
        "github_prs",
        "GitHub / PRs",
        "project",
        _s("fetch_github_activity", "fetch_github_action_logs", "heal_base_conflicts"),
        _s(
            "create_github_pr",
            "review_and_comment_pr",
            "notify_pr_merged",
            "autofix_pr",
            "autofix_followup",
        ),
    ),
    "deploy_sites": ServiceDefinition(
        "deploy_sites",
        "Deploy / sites",
        "project",
        _s(
            "get_deployment_status",
            "check_deployment_risk",
            "check_website_health",
            "get_deploy_risk_report",
        ),
        _s(
            "trigger_deployment",
            "fix_failed_deployment",
            "prepare_deploy",
            "confirm_deploy",
            "cancel_deploy",
        ),
    ),
    "cloudflare": ServiceDefinition(
        "cloudflare",
        "Cloudflare edge",
        "project",
        _s("get_cloudflare_crawler_policy", "check_crawler_access"),
        _s("update_cloudflare_crawler_policy"),
        notes="Portfolio cloudflare.zone_id required per project. CLOUDFLARE_API_TOKEN on the server only.",
    ),
    "releases_hotfixes": ServiceDefinition(
        "releases_hotfixes",
        "Releases / hotfixes",
        "project",
        _s(),
        _s("create_release_notes", "cherry_pick_hotfix"),
    ),
    "okrs": ServiceDefinition(
        "okrs",
        "OKRs",
        "project",
        _s(),
        _s(
            "weekly_okr_pulse",
            "weekly_okr_plan",
            "monthly_okr_impact_review",
            "monthly_okr_research",
        ),
    ),
    "google_analytics": ServiceDefinition(
        "google_analytics",
        "Google Analytics (GA4)",
        "project",
        _s(
            "fetch_analytics_report",
            "fetch_custom_report",
            "ask_analytics_question",
            "analyze_trends",
            "weekly_analytics_report",
            "weekly_analytics_report_async",
            "get_stored_reports",
            "get_latest_report",
            "analyze_underperforming_pages",
        ),
        _s(),
    ),
    "google_ads": ServiceDefinition(
        "google_ads",
        "Google Ads",
        "account",
        _s(
            "fetch_google_ads_recommendations",
            "google_ads_health_check",
            "run_google_ads_portfolio_report",
            "run_google_ads_portfolio_report_async",
        ),
        _s(),
        write_available=False,
        notes="Write path reserved for future ad mutations.",
    ),
    "linkedin_ads": ServiceDefinition(
        "linkedin_ads",
        "LinkedIn Ads",
        "account",
        _s(
            "linkedin_ads_health_check",
            "fetch_linkedin_ad_analytics_report",
            "run_linkedin_portfolio_report",
            "run_linkedin_portfolio_report_async",
        ),
        _s(),
        write_available=False,
    ),
    "reddit_ads": ServiceDefinition(
        "reddit_ads",
        "Reddit Ads",
        "account",
        _s(
            "reddit_ads_health_check",
            "fetch_reddit_ad_analytics_report",
            "fetch_reddit_audience_report",
            "summarize_reddit_ad_analytics",
            "run_reddit_portfolio_report",
            "run_reddit_portfolio_report_async",
        ),
        _s(),
        write_available=False,
    ),
    "meta_ads": ServiceDefinition(
        "meta_ads",
        "Meta Ads",
        "account",
        _s("run_meta_portfolio_report", "run_meta_portfolio_report_async"),
        _s(),
        write_available=False,
    ),
    "cross_platform_marketing": ServiceDefinition(
        "cross_platform_marketing",
        "Cross-platform marketing",
        "global",
        _s("run_cross_platform_marketing_analysis", "run_cross_platform_marketing_analysis_async"),
        _s(),
    ),
    "x_twitter": ServiceDefinition(
        "x_twitter",
        "X (Twitter)",
        "global",
        _s("list_social_posts"),
        _s(
            "generate_weekly_x_post",
            "draft_external_publish",
            "publish_external_channel",
            "create_social_post",
            "schedule_social_post",
            "update_social_post",
        ),
    ),
    "devto": ServiceDefinition(
        "devto",
        "Dev.to",
        "global",
        _s(),
        _s("draft_external_publish", "publish_external_channel"),
        notes="Write requires DEVTO_API_KEY. HN stays copy/paste.",
    ),
    "discord": ServiceDefinition(
        "discord",
        "Discord",
        "global",
        _s(),
        _s("progress_updates"),
        notes="Controls post_to_discord side effects on other tools.",
    ),
    "marketing_email": ServiceDefinition(
        "marketing_email",
        "Marketing email",
        "project",
        _s("preview_marketing_email"),
        _s("draft_marketing_email", "list_board_recipients"),
    ),
    "passorfund": ServiceDefinition(
        "passorfund",
        "Pass or Fund / ACME content",
        "project",
        _s(),
        _s("publish_passorfund_case_blog"),
    ),
    "website_monitor": ServiceDefinition(
        "website_monitor",
        "Website monitor / QA",
        "project",
        _s("website_monitor"),
        _s("run_qa"),
    ),
    "ai_usage": ServiceDefinition(
        "ai_usage",
        "AI usage / costs",
        "global",
        _s("fetch_ai_usage", "weekly_cto_ai_report"),
        _s(),
    ),
    "accounted": ServiceDefinition(
        "accounted",
        "Accounted (books)",
        "global",
        _s(),
        _s(),
        write_available=False,
        notes="Not connected to the gateway yet.",
    ),
    "cursor_implement": ServiceDefinition(
        "cursor_implement",
        "Cursor implement",
        "project",
        _s(),
        _s("run_up_next", "update_ticket"),
        write_available=True,
        notes="Moves cards into In Progress (AI) / Cursor cloud. Uses monthly Cursor cap.",
    ),
}

_TOOL_TO_SERVICE: Dict[str, str] = {}
for _sid, _defn in CATALOG.items():
    if _sid == "cursor_implement":
        # run_up_next / update_ticket stay on board_tickets for policy routing
        continue
    for _t in _defn.read_tools | _defn.write_tools:
        _TOOL_TO_SERVICE[_t] = _sid

_DISCORD_ARG_KEYS = frozenset({"post_to_discord", "post_to_chat"})

_ISSUE_ARG_KEYS = (
    "issue_key",
    "issue_keys",
    "card_id",
    "ticket_key",
    "key",
    "parent_epic_key",
)
_REPO_ARG_KEYS = ("repository", "repo", "github_repo", "owner_repo")
_SITE_ARG_KEYS = ("site_url", "url", "domain", "website", "site")
_PROJECT_ARG_KEYS = ("project_key", "project_keys", "project", "project_id", "jira_project_key")


def catalog_tool_names() -> FrozenSet[str]:
    """Every MCP tool listed in the outside-agent service catalog."""
    names: Set[str] = set()
    for defn in CATALOG.values():
        names |= defn.read_tools | defn.write_tools
    return frozenset(names)


def catalog_for_api() -> List[Dict[str, Any]]:
    out = []
    for sid in sorted(CATALOG):
        d = CATALOG[sid]
        tools = sorted(d.read_tools | d.write_tools)
        out.append(
            {
                "id": d.id,
                "label": d.label,
                "scope": d.scope,
                "modes": list(SERVICE_MODES),
                "write_available": d.write_available,
                "notes": d.notes,
                "project_scoped": d.scope == "project",
                "tools": tools,
                "read_tools": sorted(d.read_tools),
                "write_tools": sorted(d.write_tools),
            }
        )
    return out


def portfolio_keys_for_ui() -> List[str]:
    keys = set(known_project_keys())
    for key in repo_map():
        keys.add(key)
    return sorted(keys)


def service_for_tool(tool: str) -> Optional[ServiceDefinition]:
    tool = (tool or "").strip()
    sid = _TOOL_TO_SERVICE.get(tool)
    return CATALOG.get(sid) if sid else None


def service_id_for_tool(tool: str) -> str:
    return _TOOL_TO_SERVICE.get((tool or "").strip(), "")


def tool_requires_write_capability(tool: str) -> bool:
    """Whether the service must be on Write, not just Read."""
    if tool_tier(tool) == NEVER:
        return False
    defn = service_for_tool(tool)
    if defn and tool in defn.write_tools:
        return True
    if defn and tool in defn.read_tools:
        return False
    return tool_tier(tool) != LOOK


def preset_services_for_level(level: str) -> Dict[str, str]:
    """Fill service modes from a Look / Propose / Operate preset."""
    level = (level or "look").strip().lower()
    out: Dict[str, str] = {sid: SERVICE_OFF for sid in CATALOG if sid != "gateway_meta"}
    out["gateway_meta"] = SERVICE_READ

    def set_read(*sids: str) -> None:
        for sid in sids:
            if sid in out:
                out[sid] = SERVICE_READ

    def set_write(*sids: str) -> None:
        for sid in sids:
            if sid in out and CATALOG[sid].write_available:
                out[sid] = SERVICE_WRITE
            elif sid in out and (CATALOG[sid].read_tools or not CATALOG[sid].write_tools):
                out[sid] = SERVICE_READ

    set_read(
        "board_tickets",
        "google_analytics",
        "google_ads",
        "linkedin_ads",
        "reddit_ads",
        "meta_ads",
        "cross_platform_marketing",
        "website_monitor",
        "github_prs",
        "deploy_sites",
        "cloudflare",
        "releases_hotfixes",
        "ai_usage",
    )

    if level in ("propose", "operate"):
        set_write(
            "board_tickets",
            "github_prs",
            "okrs",
            "x_twitter",
            "devto",
            "marketing_email",
            "passorfund",
            "website_monitor",
            "deploy_sites",
            "cloudflare",
        )
        set_read("discord")  # side-effect flag still needs Write for posting
        if level == "operate":
            out["discord"] = SERVICE_WRITE
            set_write("releases_hotfixes", "cursor_implement")

    if level == "look":
        out["discord"] = SERVICE_OFF

    out["accounted"] = SERVICE_OFF
    return out


def preset_projects_for_level(level: str, keys: Optional[Iterable[str]] = None) -> Dict[str, str]:
    level = (level or "look").strip().lower()
    if level not in PROJECT_MODES or level == PROJECT_OFF:
        level = "look"
    return {k: level for k in (keys or [])}


def normalize_service_map(raw: Any, *, level: str = "look") -> Dict[str, str]:
    base = preset_services_for_level(level)
    if not raw:
        return base
    if not isinstance(raw, dict):
        return base
    out = dict(base)
    for sid, mode in raw.items():
        sid = str(sid or "").strip()
        mode = str(mode or "").strip().lower()
        if sid not in CATALOG or mode not in SERVICE_MODES:
            continue
        if mode == SERVICE_WRITE and not CATALOG[sid].write_available:
            out[sid] = SERVICE_READ if CATALOG[sid].read_tools else SERVICE_OFF
        else:
            out[sid] = mode
    out["gateway_meta"] = SERVICE_READ
    return out


def normalize_project_map(raw: Any) -> Dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, str] = {}
    for key, mode in raw.items():
        pk = normalize_project_key(key)
        mode_s = str(mode or "").strip().lower()
        if not pk or mode_s not in PROJECT_MODES:
            continue
        out[pk] = mode_s
    return out


def service_mode(agent: Dict[str, Any], service_id: str) -> str:
    level = agent.get("level") or "look"
    services = agent.get("services")
    if not isinstance(services, dict):
        services = preset_services_for_level(level)
    mode = services.get(service_id) or SERVICE_OFF
    if service_id == "gateway_meta":
        return SERVICE_READ
    return mode if mode in SERVICE_MODES else SERVICE_OFF


def _repo_to_project(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    for pk, repo in repo_map().items():
        if low == repo.lower() or low.endswith("/" + repo.split("/")[-1].lower()):
            return pk
    if "/" in raw:
        return _repo_to_project(raw.split("/", 1)[-1])
    return ""


def _site_to_project(value: str) -> str:
    text = (value or "").strip().lower()
    if not text:
        return ""
    text = text.replace("https://", "").replace("http://", "").split("/")[0]
    sites = site_to_project_map()
    if text in sites:
        return sites[text]
    for domain, pk in sites.items():
        if text == domain or text.endswith("." + domain):
            return pk
    return ""


def _coerce_string_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        return [p.strip() for p in value.replace(";", ",").split(",") if p.strip()]
    return [str(value).strip()] if str(value).strip() else []


def extract_project_keys(tool: str, arguments: Optional[Dict[str, Any]]) -> Tuple[List[str], str]:
    """Return resolved project keys and a hint when resolution failed."""
    args = arguments or {}
    found: Set[str] = set()

    for key in _PROJECT_ARG_KEYS:
        if key not in args:
            continue
        val = args.get(key)
        if key.endswith("_keys") or key == "project_keys":
            for item in _coerce_string_list(val):
                found.add(normalize_project_key(item))
        else:
            found.add(normalize_project_key(val))

    for key in _ISSUE_ARG_KEYS:
        if key not in args:
            continue
        # Scan for full issue keys inside the arg. Calling
        # project_key_from_issue_key on the raw range string
        # "STORE-134 to STORE-136" would split on the first hyphen
        # and invent project "GPW".
        texts: List[str] = []
        val = args.get(key)
        if isinstance(val, (list, tuple)):
            texts.extend(str(item) for item in val if item is not None and str(item).strip())
        elif val is not None and str(val).strip():
            texts.append(str(val))
        for text in texts:
            for match in ISSUE_KEY_SEARCH_RE.finditer(text):
                pk = project_key_from_issue_key(match.group(1))
                if pk:
                    found.add(pk)

    for key in _REPO_ARG_KEYS:
        if key in args:
            pk = _repo_to_project(str(args.get(key) or ""))
            if pk:
                found.add(pk)

    for key in _SITE_ARG_KEYS:
        if key in args:
            pk = _site_to_project(str(args.get(key) or ""))
            if pk:
                found.add(pk)

    if "property_id" in args or "ga_property" in args:
        pk = normalize_project_key(args.get("project_key"))
        if pk:
            found.add(pk)

    keys = sorted(k for k in found if k)
    return keys, ""


def discord_post_requested(arguments: Optional[Dict[str, Any]]) -> bool:
    args = arguments or {}
    for key in _DISCORD_ARG_KEYS:
        val = args.get(key)
        if val is True or (isinstance(val, str) and val.strip().lower() in {"1", "true", "yes", "on"}):
            return True
    return False


def project_mode(agent: Dict[str, Any], project_key: str) -> str:
    projects = agent.get("projects")
    if not isinstance(projects, dict):
        return ""
    mode = (projects.get(project_key) or "").strip().lower()
    return mode if mode in PROJECT_MODES else PROJECT_OFF


def strictest_project_level(modes: Iterable[str]) -> str:
    """Least permissive project mode. Off and unknown values are ignored."""
    order = {"look": 1, "propose": 2, "operate": 3}
    best = ""
    best_rank = 99
    for m in modes:
        m = (m or "").strip().lower()
        rank = order.get(m)
        if rank is None or rank >= best_rank:
            continue
        best_rank = rank
        best = m
    return best


IMPLEMENT_COLUMN = "In Progress (AI)"


def update_ticket_targets_implement(arguments: Optional[Dict[str, Any]]) -> bool:
    """True when update_ticket would move a card into the Cursor implement column."""
    args = arguments or {}
    if "status" not in args:
        return False
    keys, _ = extract_project_keys("update_ticket", args)
    project_key = keys[0] if keys else None
    from bigas.tickets.constants import resolve_column_status

    resolved = resolve_column_status(str(args.get("status") or ""), project_key=project_key)
    return resolved == IMPLEMENT_COLUMN


def _cursor_implement_environment_ok() -> bool:
    from bigas.modules.active import get_active_modules

    if "development" not in get_active_modules():
        return False
    if not (os.environ.get("CURSOR_API_KEY") or "").strip():
        return False
    from bigas.gateway import budget as gateway_budget

    return gateway_budget.check_cursor_implement_launch() is None


def effective_cursor_implement_mode(agent: Dict[str, Any]) -> str:
    """Resolved Cursor implement mode for gateway_whoami and policy (cap / module aware)."""
    configured = service_mode(agent, "cursor_implement")
    if configured != SERVICE_WRITE:
        return configured
    if not _cursor_implement_environment_ok():
        return SERVICE_OFF
    return SERVICE_WRITE


def ensure_outside_agent_may_enter_implement(*, issue_key: str) -> None:
    """Raise ValueError when an outside agent may not move a card into In Progress (AI)."""
    from bigas.tickets.claims import current_gateway_agent, is_outside_gateway_agent

    agent = current_gateway_agent()
    if not is_outside_gateway_agent(agent):
        return
    if effective_cursor_implement_mode(agent) != SERVICE_WRITE:
        raise ValueError(
            "Cursor implement is off for this outside agent. The owner must grant "
            "Cursor implement on Write at Operate, enable the development module, "
            "set CURSOR_API_KEY, and stay within the monthly Cursor run cap."
        )
    from bigas.portfolio import project_key_from_issue_key

    pk = project_key_from_issue_key(issue_key)
    if pk and not repo_map().get(pk):
        raise ValueError(
            f"Portfolio project '{pk}' repository not configured in bigas.portfolio.yaml"
        )