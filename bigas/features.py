"""Optional product areas and module-aware UI/tool filtering."""
from __future__ import annotations

from typing import Dict, FrozenSet, Iterable, List

OPTIONAL_FEATURES: FrozenSet[str] = frozenset({"marketing", "objectives", "outreach"})

# Chat tools that belong to an optional area. Hidden from chat agents when the
# area is off. Names match the MCP manifest.
FEATURE_TOOLS: Dict[str, FrozenSet[str]] = {
    "marketing": frozenset(
        {
            "analyze_trends",
            "analyze_underperforming_pages",
            "ask_analytics_question",
            "cleanup_old_reports",
            "fetch_analytics_report",
            "fetch_custom_report",
            "fetch_linkedin_ad_analytics_report",
            "fetch_reddit_ad_analytics_report",
            "fetch_reddit_audience_report",
            "get_latest_report",
            "get_stored_reports",
            "google_ads_health_check",
            "fetch_google_ads_recommendations",
            "linkedin_ads_health_check",
            "linkedin_exchange_code",
            "reddit_ads_health_check",
            "reddit_exchange_code",
            "run_cross_platform_marketing_analysis",
            "run_cross_platform_marketing_analysis_async",
            "run_google_ads_portfolio_report",
            "run_google_ads_portfolio_report_async",
            "run_linkedin_portfolio_report",
            "run_linkedin_portfolio_report_async",
            "run_meta_portfolio_report",
            "run_meta_portfolio_report_async",
            "run_reddit_portfolio_report",
            "run_reddit_portfolio_report_async",
            "summarize_reddit_ad_analytics",
            "weekly_analytics_report",
            "weekly_analytics_report_async",
        }
    ),
    "objectives": frozenset(
        {
            "weekly_okr_pulse",
            "weekly_okr_plan",
            "monthly_okr_impact_review",
            "monthly_okr_research",
        }
    ),
    "outreach": frozenset(
        {"draft_marketing_email", "preview_marketing_email", "list_board_recipients"}
    ),
}

FEATURE_AGENTS: Dict[str, str] = {"marketing": "marketing"}

_OPTIONAL_FEATURE_MODULES = {
    "marketing": "marketing",
    "objectives": "product",
    "outreach": "outreach",
}


def _legacy_enabled_features() -> FrozenSet[str]:
    from bigas.core.settings import get_core_config

    raw = (get_core_config().bigas_features or "").strip().lower()
    if not raw or raw == "all":
        return OPTIONAL_FEATURES
    if raw == "none":
        return frozenset()
    picked = {part.strip() for part in raw.split(",") if part.strip()}
    return frozenset(OPTIONAL_FEATURES & picked)


def enabled_features() -> FrozenSet[str]:
    """Optional UI areas on for the frontend (marketing, objectives, outreach)."""
    from bigas.modules.resolver import bigas_modules_explicit

    if bigas_modules_explicit():
        from bigas.modules.active import get_active_modules

        active = get_active_modules()
        on: set[str] = set()
        for feature, module_name in _OPTIONAL_FEATURE_MODULES.items():
            if module_name in active:
                on.add(feature)
        return frozenset(on)
    return _legacy_enabled_features()


def modules_payload() -> List[str]:
    from bigas.modules.active import get_active_modules

    return sorted(get_active_modules())


def feature_enabled(name: str) -> bool:
    key = (name or "").strip().lower()
    if key not in OPTIONAL_FEATURES:
        return True
    return key in enabled_features()


def features_payload() -> Dict[str, bool]:
    """``{feature: enabled}`` for the frontend."""
    on = enabled_features()
    return {name: name in on for name in sorted(OPTIONAL_FEATURES)}


def hidden_tool_names() -> FrozenSet[str]:
    hidden: set[str] = set()
    from bigas.modules.registry import get_tool_module_map
    from bigas.modules.resolver import bigas_modules_explicit

    if bigas_modules_explicit():
        from bigas.modules.active import get_active_modules

        active = get_active_modules()
        for tool, mod in get_tool_module_map().items():
            if mod not in active:
                hidden.add(tool.strip().lower())
    for feature, names in FEATURE_TOOLS.items():
        if not feature_enabled(feature):
            hidden.update(names)
    return frozenset(hidden)


def hidden_agent_ids() -> FrozenSet[str]:
    hidden: set[str] = set()
    from bigas.modules.resolver import bigas_modules_explicit

    if bigas_modules_explicit():
        from bigas.modules.active import get_active_modules
        from bigas.modules.bootstrap import agents_for_modules
        from bigas.modules.registry import load_all_manifests

        active = get_active_modules()
        all_agents = {
            agent
            for manifest in load_all_manifests().values()
            for agent in manifest.agents
        }
        # An agent listed on both an active and an inactive module stays visible.
        hidden.update(all_agents - set(agents_for_modules(active)))
    for feature, agent in FEATURE_AGENTS.items():
        if not feature_enabled(feature):
            hidden.add(agent)
    return frozenset(hidden)


def filter_tools(tools: Iterable[Dict]) -> List[Dict]:
    """Drop tools that belong to a switched-off area or disabled module."""
    hidden = hidden_tool_names()
    if not hidden:
        return list(tools)
    return [t for t in tools if (t.get("name") or "").strip().lower() not in hidden]


def filter_agents(agents: Iterable[Dict]) -> List[Dict]:
    hidden = hidden_agent_ids()
    if not hidden:
        return list(agents)
    return [a for a in agents if (a.get("agent_id") or "") not in hidden]