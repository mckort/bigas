"""What each MCP tool can do, in plain words: look, propose, act, or never.

- look:    reads data. Safe to run without asking.
- propose: creates something reviewable and reversible (a ticket, a PR, a draft).
- act:     changes the world (deploy, release, send, publish). Needs the owner's approval.
- never:   not for outside agents (cleanup, OAuth code exchange, webhooks).

A tool that is not listed here and matches no read-only prefix is treated as
``act``, so a new tool is held for approval until someone classifies it.

Separately, ``IRREVERSIBLE_TOOLS`` and ``FINANCIAL_TOOLS`` mark safety-tagged actions.
Most always wait for the owner's approval at every access level; ``policy.operate_act_runs_direct``
lets deploy/release/hotfix tools run directly on Operate projects with the matching service on Write.
Live publish is gated by the per-project outbound matrix (Off / Needs you / Auto).
"""
from __future__ import annotations

from typing import Dict, FrozenSet, Optional

LOOK = "look"
PROPOSE = "propose"
ACT = "act"
NEVER = "never"

# MCP tools declared only in private plugin manifests (not core module.yaml).
TOOLS_IN_PRIVATE_PLUGINS: FrozenSet[str] = frozenset(
    {
        "publish_passorfund_case_blog",
    }
)

TIER_LABELS = {
    LOOK: "Look",
    PROPOSE: "Propose",
    ACT: "Act",
    NEVER: "Never",
}

TOOL_TIERS: Dict[str, str] = {
    # Gateway meta tools (always available to connected agents).
    "gateway_whoami": LOOK,
    "get_approval_status": LOOK,
    "list_my_approvals": LOOK,
    # Look: reports, analytics, lookups.
    "analyze_trends": LOOK,
    "analyze_underperforming_pages": LOOK,
    "ask_analytics_question": LOOK,
    "check_deployment_risk": LOOK,
    "check_website_health": LOOK,
    "check_crawler_access": LOOK,
    "get_cloudflare_crawler_policy": LOOK,
    "fetch_ai_usage": LOOK,
    "fetch_analytics_report": LOOK,
    "fetch_custom_report": LOOK,
    "fetch_github_action_logs": LOOK,
    "fetch_github_activity": LOOK,
    "fetch_google_ads_recommendations": LOOK,
    "fetch_linkedin_ad_analytics_report": LOOK,
    "fetch_reddit_ad_analytics_report": LOOK,
    "fetch_reddit_audience_report": LOOK,
    "google_ads_health_check": LOOK,
    "get_deployment_status": LOOK,
    "get_deploy_risk_report": LOOK,
    "get_job_result": LOOK,
    "get_job_status": LOOK,
    "get_latest_report": LOOK,
    "get_stored_reports": LOOK,
    "heal_base_conflicts": LOOK,
    "list_social_posts": LOOK,
    "get_social_posting_brief": LOOK,
    "linkedin_ads_health_check": LOOK,
    "lookup_board_releases": LOOK,
    "lookup_ticket": LOOK,
    "reddit_ads_health_check": LOOK,
    "run_cross_platform_marketing_analysis": LOOK,
    "run_cross_platform_marketing_analysis_async": LOOK,
    "run_google_ads_portfolio_report": LOOK,
    "run_google_ads_portfolio_report_async": LOOK,
    "run_linkedin_portfolio_report": LOOK,
    "run_linkedin_portfolio_report_async": LOOK,
    "run_meta_portfolio_report": LOOK,
    "run_meta_portfolio_report_async": LOOK,
    "run_reddit_portfolio_report": LOOK,
    "run_reddit_portfolio_report_async": LOOK,
    "search_tickets": LOOK,
    "summarize_reddit_ad_analytics": LOOK,
    "website_monitor": LOOK,
    "weekly_analytics_report": LOOK,
    "weekly_analytics_report_async": LOOK,
    "weekly_cto_ai_report": LOOK,
    # Propose: reviewable, reversible work.
    "autofix_followup": PROPOSE,
    "autofix_pr": PROPOSE,
    "create_github_pr": PROPOSE,
    "claim_ticket": PROPOSE,
    "comment_ticket": PROPOSE,
    "create_ticket": PROPOSE,
    "create_social_post": PROPOSE,
    "schedule_social_post": PROPOSE,
    "draft_marketing_email": PROPOSE,
    "fix_failed_deployment": PROPOSE,
    "heartbeat_ticket": PROPOSE,
    "generate_weekly_x_post": PROPOSE,  # drafts; publishing needs the owner's signed link
    "draft_external_publish": PROPOSE,  # drafts; Discord Approve / Act tool publishes
    "notify_pr_merged": PROPOSE,
    "preview_marketing_email": PROPOSE,
    "progress_updates": PROPOSE,
    "publish_passorfund_case_blog": PROPOSE,  # opens reviewable ACME + PoF content PRs; Discord notify
    "release_ticket": PROPOSE,
    "review_and_comment_pr": PROPOSE,
    "run_qa": PROPOSE,
    "run_up_next": PROPOSE,
    "update_ticket": PROPOSE,
    "update_social_post": PROPOSE,
    "weekly_okr_pulse": PROPOSE,
    "weekly_okr_plan": PROPOSE,
    "monthly_okr_impact_review": PROPOSE,
    "monthly_okr_research": PROPOSE,
    # Act: real changes, approval first.
    "cherry_pick_hotfix": ACT,
    "create_release_notes": ACT,  # can create a GitHub release and mark a version released
    "list_board_recipients": ACT,  # personal data (email addresses)
    "mark_project_release_released": ACT,  # GitHub release + board close
    "publish_external_channel": ACT,  # posts to Dev.to / X when keys exist
    "ship_project_release": ACT,  # GitHub release + versioned deploy
    "trigger_deployment": ACT,
    "prepare_deploy": ACT,
    "confirm_deploy": ACT,
    "cancel_deploy": ACT,
    "update_cloudflare_crawler_policy": ACT,
    # Never: maintenance, OAuth plumbing, webhooks.
    "cleanup_old_activity": NEVER,
    "cleanup_old_reports": NEVER,
    "github_workflow_run": NEVER,
    "linkedin_exchange_code": NEVER,
    "product_resource_placeholder": NEVER,
    "reddit_exchange_code": NEVER,
}

_LOOK_PREFIXES = ("fetch_", "get_", "lookup_", "search_", "list_", "analyze_", "summarize_")

# Conditional auto-run (see SCOPED_AUTO_TOOLS and bigas/gateway/autofix_policy.py).
SCOPED_AUTO_TOOLS: Dict[str, str] = {
    "autofix_pr": "pipeline_prs",
}

# Outside agents never run these directly; every gateway level gets a hold + approval.
# create_github_pr stays Propose: a pull request is reviewable and counts as a proposal.
IRREVERSIBLE_TOOLS: FrozenSet[str] = frozenset(
    {
        "cherry_pick_hotfix",
        "create_release_notes",
        "fix_failed_deployment",
        "mark_project_release_released",
        "ship_project_release",
        # publish_external_channel: outbound matrix (Off / Needs you / Auto), not blanket hold
        "trigger_deployment",
        "prepare_deploy",
        "confirm_deploy",
        "update_cloudflare_crawler_policy",
    }
)

# Versioned prepare → risk → deploy; Operate + Deploy Write only (see policy).
OPERATE_RELEASE_DEPLOY_TOOLS: FrozenSet[str] = frozenset(
    {
        "prepare_deploy",
        "get_deploy_risk_report",
        "confirm_deploy",
        "cancel_deploy",
    }
)

# Paid spend, billing, or budget changes. Add each new financial MCP tool here.
FINANCIAL_TOOLS: FrozenSet[str] = frozenset()


def is_irreversible(name: str) -> bool:
    return (name or "").strip() in IRREVERSIBLE_TOOLS


def is_financial(name: str) -> bool:
    return (name or "").strip() in FINANCIAL_TOOLS


def scoped_auto_kind(name: str) -> Optional[str]:
    return SCOPED_AUTO_TOOLS.get((name or "").strip()) or None


def requires_safety_approval(name: str) -> bool:
    """True when an outside agent must hold for owner approval regardless of level."""
    return is_irreversible(name) or is_financial(name)


def safety_tag_for_tool(name: str) -> Dict[str, object]:
    """Metadata for gateway_whoami safety_tags."""
    scoped = scoped_auto_kind(name)
    return {
        "tier": tool_tier(name),
        "irreversible": is_irreversible(name),
        "financial": is_financial(name),
        "scoped_auto": scoped,
    }


def tool_tier(name: str) -> str:
    """Tier for a tool name. Unknown tools default to ``act`` (fail safe)."""
    name = (name or "").strip()
    if name in TOOL_TIERS:
        return TOOL_TIERS[name]
    if name.startswith(_LOOK_PREFIXES) and not name.endswith(("_write", "_delete")):
        return LOOK
    return ACT
