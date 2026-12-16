"""Project autonomy scorecard for the cockpit Agents page.

Readiness = share of post-OKR pipeline steps the project *can* run without a
human. Realized = share of observed work in the window that agents drove.
OKR approval stays a manual gate and is excluded from the 100% target.
"""
from __future__ import annotations

import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_DAYS = 7
MAX_DAYS = 30
# ``list_receipts`` refuses a page larger than 100. Keep reading newer-first
# pages until a receipt falls outside the window, or this many pages, whichever
# comes first. Hitting the page cap sets ``truncated`` so the UI can say the
# scorecard is short.
RECEIPT_PAGE_SIZE = 100
RECEIPT_MAX_PAGES = 20
_WEEK_SKIP_TYPES = ("Epic",)

# Post-OKR steps that must be agent-capable for 100% readiness.
AUTONOMY_STEPS: Tuple[Dict[str, str], ...] = (
    {
        "id": "daily_plan",
        "label": "Daily plan & execute",
        "description": "7am plan / 10am execute loop after OKRs are approved",
    },
    {
        "id": "create_tickets",
        "label": "Create tickets",
        "description": "Agents open board cards for the work they plan",
    },
    {
        "id": "move_tickets",
        "label": "Move tickets",
        "description": "Progress Research → Design → Implement without a human drag",
    },
    {
        "id": "claim_implement",
        "label": "Claim & implement",
        "description": "Claim cards and open Cursor implement PRs",
    },
    {
        "id": "review_autofix",
        "label": "Review & autofix",
        "description": "PR review and autofix until ready to merge",
    },
    {
        "id": "heal_conflicts",
        "label": "Heal merge conflicts",
        "description": "Base conflicts resolve without a human rebase",
    },
    {
        "id": "ci_heal",
        "label": "Heal failed CI / deploy",
        "description": "Failed workflows get analyzed and hotfix PRs opened",
    },
    {
        "id": "production_deploy",
        "label": "Production deploy",
        "description": "Trigger deploy and run post-check health",
    },
    {
        "id": "marketing_x",
        "label": "Marketing / X",
        "description": "Draft and publish social posts for the brand",
    },
    {
        "id": "progress_reports",
        "label": "Progress reports",
        "description": "Weekly progress and OKR pulse without a human write-up",
    },
)

MANUAL_GATE = {
    "id": "okr_approval",
    "label": "OKR approval",
    "description": "Always manual. Autonomy % is measured after Objectives and Key Results are approved.",
}

_TOOL_STEP: Dict[str, str] = {
    "create_ticket": "create_tickets",
    "create_jira_issue": "create_tickets",
    "claim_ticket": "claim_implement",
    "heartbeat_ticket": "claim_implement",
    "release_ticket": "claim_implement",
    "run_up_next": "move_tickets",
    "update_ticket": "move_tickets",
    "review_and_comment_pr": "review_autofix",
    "autofix_pr": "review_autofix",
    "autofix_followup": "review_autofix",
    "heal_base_conflicts": "heal_conflicts",
    "fix_failed_deployment": "ci_heal",
    "trigger_deployment": "production_deploy",
    "prepare_deploy": "production_deploy",
    "get_deploy_risk_report": "production_deploy",
    "confirm_deploy": "production_deploy",
    "cancel_deploy": "production_deploy",
    "ship_project_release": "production_deploy",
    "mark_project_release_released": "production_deploy",
    "get_deployment_status": "production_deploy",
    "check_website_health": "production_deploy",
    "check_deployment_risk": "production_deploy",
    "get_cloudflare_crawler_policy": "production_deploy",
    "update_cloudflare_crawler_policy": "production_deploy",
    "check_crawler_access": "production_deploy",
    "seed_social_posts": "marketing_x",
    "list_social_posts": "marketing_x",
    "create_social_post": "marketing_x",
    "schedule_social_post": "marketing_x",
    "update_social_post": "marketing_x",
    "draft_external_publish": "marketing_x",
    "publish_external_channel": "marketing_x",
    "generate_weekly_x_post": "marketing_x",
    "progress_updates": "progress_reports",
    "weekly_okr_pulse": "progress_reports",
    "weekly_okr_plan": "progress_reports",
    "weekly_okr_impact_review": "progress_reports",
    "create_release_notes": "progress_reports",
}


def _as_utc(now: datetime) -> datetime:
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _parse_time(value: Any) -> Optional[datetime]:
    if value is None or isinstance(value, bool):
        # bool is a subclass of int; reject it before the numeric branch.
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    if isinstance(value, (int, float)):
        # Gateway receipts often store epoch seconds.
        try:
            n = float(value)
        except (TypeError, ValueError):
            return None
        if n > 1e12:
            n = n / 1000.0
        try:
            return datetime.fromtimestamp(n, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _window_start(now: datetime, days: int) -> datetime:
    now = _as_utc(now)
    return (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)


def _in_window(ts: Optional[datetime], *, start: datetime, end: datetime) -> bool:
    return ts is not None and start <= ts <= end


def _actor_is_agent(actor: Any) -> bool:
    if not isinstance(actor, dict):
        return False
    return str(actor.get("type") or "").strip().lower() == "agent"


def _actor_label(actor: Any, fallback: str = "unknown") -> Tuple[str, str]:
    if not isinstance(actor, dict):
        return fallback, fallback
    actor_id = str(actor.get("id") or "").strip() or fallback
    label = str(actor.get("display_name") or actor.get("name") or actor_id).strip() or actor_id
    return actor_id, label


_KNOWN_HUMAN_CLAIMERS = frozenset(
    {"owner", "owner-key", "marcus", "mckort", "human", "you", "me"}
)


def _claimer_is_agent(claimer_id: str) -> bool:
    """Claim audit ``by`` is an agent unless it matches a known human actor id."""
    raw = (claimer_id or "").strip().lower()
    if not raw or raw in _KNOWN_HUMAN_CLAIMERS:
        return False
    return True


def daily_plan_enabled() -> bool:
    raw = (os.environ.get("BIGAS_DAILY_AUTONOMY_PLAN") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def pilot_project_key() -> str:
    """Project highlighted on the scorecard. Empty until ``BIGAS_AUTONOMY_PILOT`` is set."""
    return (os.environ.get("BIGAS_AUTONOMY_PILOT") or "").strip().upper()


def _empty_step_stats() -> Dict[str, Any]:
    return {
        "events": 0,
        "agent_events": 0,
        "human_events": 0,
        "by_agent": defaultdict(lambda: {"id": "", "label": "", "events": 0}),
    }


def _bump(
    stats: Dict[str, Dict[str, Any]],
    step_id: str,
    *,
    agent: bool,
    agent_id: str = "",
    agent_label: str = "",
    count: int = 1,
) -> None:
    if step_id not in stats:
        return
    row = stats[step_id]
    row["events"] += count
    if agent:
        row["agent_events"] += count
        aid = (agent_id or "agent").strip() or "agent"
        label = (agent_label or aid).strip() or aid
        bucket = row["by_agent"][aid]
        bucket["id"] = aid
        bucket["label"] = label
        bucket["events"] += count
    else:
        row["human_events"] += count


def _pct(numer: int, denom: int) -> Optional[float]:
    if denom <= 0:
        return None
    return round((numer / denom) * 100, 1)


def _step_readiness(project_key: str) -> Dict[str, Dict[str, Any]]:
    """Capability flags and blockers per post-OKR step for one project."""
    from bigas.portfolio import repo_map
    from bigas.resources.devops.config import resolve_deploy_target
    from bigas.resources.product.jira_automation.config import JiraAutomationConfig
    from bigas.resources.product.x_posts.accounts import (
        parse_account_project_map,
        project_keys_for_x_account,
    )

    key = (project_key or "").strip().upper()
    cfg = JiraAutomationConfig.from_env()
    repos = repo_map()
    repo = (repos.get(key) or cfg.repo_for_project(key) or "").strip()
    cursor_ok = bool((os.environ.get("CURSOR_API_KEY") or "").strip())
    try:
        deploy_ok = resolve_deploy_target(project_key=key) is not None
    except Exception:
        deploy_ok = False
    automation_ok = cfg.is_project_allowed(key)

    x_ok = False
    mapped = parse_account_project_map()
    for _account, keys in mapped.items():
        if key in keys:
            x_ok = True
            break
    if not x_ok:
        try:
            from bigas.resources.product.x_posts.service import configured_x_accounts

            accounts = configured_x_accounts()
        except Exception:
            accounts = []
        for account in accounts:
            try:
                if key in project_keys_for_x_account(account):
                    x_ok = True
                    break
            except Exception:
                continue

    out: Dict[str, Dict[str, Any]] = {}
    for step in AUTONOMY_STEPS:
        sid = step["id"]
        ready = False
        blocker = ""
        if sid == "daily_plan":
            ready = daily_plan_enabled()
            if not ready:
                blocker = "Daily 7am plan / 10am execute loop is not enabled yet"
        elif sid == "create_tickets":
            ready = True
        elif sid == "move_tickets":
            ready = automation_ok
            if not ready:
                blocker = f"{key} is not in the AI automation allow-list"
        elif sid in {"claim_implement", "review_autofix", "heal_conflicts", "ci_heal"}:
            # Conflict heals and deploy hotfixes open Cursor agents on the
            # mapped repo, same prerequisites as claim and review.
            ready = cursor_ok and bool(repo)
            if not cursor_ok:
                blocker = "CURSOR_API_KEY is not set"
            elif not repo:
                blocker = f"No GitHub repo mapped for {key}"
        elif sid == "production_deploy":
            ready = deploy_ok
            if not ready:
                blocker = f"No deploy workflow mapped for {key}"
        elif sid == "marketing_x":
            ready = x_ok
            if not ready:
                blocker = f"No X account mapped to {key}"
        elif sid == "progress_reports":
            ready = True
        out[sid] = {"ready": ready, "blocker": blocker}
    return out


def _okr_status(tickets: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Whether the project has approved OKRs ready for autonomous execution."""
    in_progress_statuses = {
        "in progress",
        "in progress (ai)",
        "to do",
    }
    approved = False
    proposed = False
    active_title = ""
    for ticket in tickets:
        if (ticket.get("issue_type") or "") != "Objective":
            continue
        status = str(ticket.get("status") or "").strip().lower()
        krs = ticket.get("key_results") or []
        has_krs = isinstance(krs, list) and len(krs) > 0
        if status == "done":
            # Past Objectives do not count as the active approved set.
            continue
        if "description approval" in status or "design approval" in status:
            if has_krs:
                proposed = True
            continue
        if status in in_progress_statuses:
            if has_krs:
                approved = True
                active_title = str(ticket.get("title") or ticket.get("summary") or "").strip()
                break
        if has_krs and "approval" not in status:
            # Research / plan columns still need a human gate before autonomy.
            proposed = True
    return {
        "approved": approved,
        "proposed": proposed and not approved,
        "active_title": active_title,
    }


def _collect_ticket_events(
    tickets: List[Dict[str, Any]],
    *,
    start: datetime,
    end: datetime,
    stats: Dict[str, Dict[str, Any]],
) -> None:
    for ticket in tickets:
        if (ticket.get("issue_type") or "") in _WEEK_SKIP_TYPES:
            continue
        if (ticket.get("issue_type") or "") == "Objective":
            continue

        created = _parse_time(ticket.get("created_at"))
        if _in_window(created, start=start, end=end):
            reporter = ticket.get("reporter")
            agent = _actor_is_agent(reporter)
            aid, label = _actor_label(reporter) if agent else ("", "")
            _bump(stats, "create_tickets", agent=agent, agent_id=aid, agent_label=label)

        for stamp_key, step_id in (
            ("research_started_at", "move_tickets"),
            ("design_started_at", "move_tickets"),
            ("in_progress_at", "claim_implement"),
            ("pr_created_at", "review_autofix"),
            ("pr_merged_at", "review_autofix"),
        ):
            ts = _parse_time(ticket.get(stamp_key))
            if not _in_window(ts, start=start, end=end):
                continue
            assignee = ticket.get("assignee")
            if _actor_is_agent(assignee):
                agent = True
                aid, label = _actor_label(assignee)
            elif isinstance(assignee, dict) and str(assignee.get("type") or "").strip().lower() == "human":
                # Explicit human owner — do not reclassify as internal automation.
                agent = False
                aid, label = "", ""
            else:
                # Unassigned / missing assignee with a pipeline stamp is board automation
                # (research/design/implement columns or Cursor cloud).
                agent = True
                aid, label = "bigas-internal-worker", "Bigas"
            _bump(stats, step_id, agent=agent, agent_id=aid, agent_label=label)

        for entry in ticket.get("claim_audit") or []:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("event") or "") != "claim":
                continue
            ts = _parse_time(entry.get("at"))
            if not _in_window(ts, start=start, end=end):
                continue
            by = str(entry.get("by") or "").strip()
            agent = _claimer_is_agent(by)
            _bump(
                stats,
                "claim_implement",
                agent=agent,
                agent_id=by if agent else "",
                agent_label=by if agent else "",
            )


def _tools_from_receipt(receipt: Dict[str, Any]) -> List[str]:
    tools = receipt.get("tools_used")
    names: List[str] = []
    if isinstance(tools, dict):
        for key, value in tools.items():
            name = str(key or "").strip()
            if not name:
                continue
            try:
                count = int(value)
            except (TypeError, ValueError):
                count = 1 if value else 0
            if count <= 0:
                continue
            names.extend([name] * count)
    elif isinstance(tools, list):
        for item in tools:
            if isinstance(item, str) and item.strip():
                names.append(item.strip())
            elif isinstance(item, dict):
                name = str(item.get("name") or item.get("tool") or "").strip()
                if name:
                    names.append(name)
    return names


def _collect_receipt_events(
    receipts: Iterable[Dict[str, Any]],
    *,
    project_key: str,
    start: datetime,
    end: datetime,
    stats: Dict[str, Dict[str, Any]],
) -> None:
    from bigas.portfolio import project_key_from_issue_key

    key = project_key.upper()
    for receipt in receipts:
        if not isinstance(receipt, dict):
            continue
        card_id = str(receipt.get("card_id") or "").strip()
        card_project = project_key_from_issue_key(card_id) if card_id else ""
        if card_project and card_project != key:
            continue
        # Ad-hoc runs without a card are not attributed to a project.
        if not card_project:
            continue
        ts = _parse_time(receipt.get("started_at") or receipt.get("created_at"))
        if not _in_window(ts, start=start, end=end):
            continue
        agent_id = str(receipt.get("agent_id") or receipt.get("agent_name") or "agent").strip()
        agent_label = str(receipt.get("agent_name") or agent_id).strip() or agent_id
        for tool in _tools_from_receipt(receipt):
            step_id = _TOOL_STEP.get(tool)
            if not step_id:
                continue
            _bump(
                stats,
                step_id,
                agent=True,
                agent_id=agent_id,
                agent_label=agent_label,
            )


def _collect_social_events(
    posts: Iterable[Dict[str, Any]],
    *,
    start: datetime,
    end: datetime,
    stats: Dict[str, Dict[str, Any]],
) -> None:
    for post in posts:
        if not isinstance(post, dict):
            continue
        ts = _parse_time(post.get("posted_at") or post.get("updated_at") or post.get("created_at"))
        if not _in_window(ts, start=start, end=end):
            continue
        status = str(post.get("status") or "").strip().lower()
        if status not in {"posted", "published", "scheduled", "draft", "approved"}:
            continue
        # Social queue is agent-authored unless a human author is stamped.
        author = post.get("author") or post.get("created_by")
        agent = True
        aid, label = "marketing", "Marketing"
        if isinstance(author, dict) and str(author.get("type") or "").lower() == "human":
            agent = False
            aid, label = "", ""
        _bump(stats, "marketing_x", agent=agent, agent_id=aid, agent_label=label)


def summarize_project_autonomy(
    *,
    project_key: str,
    tickets: List[Dict[str, Any]],
    receipts: Optional[List[Dict[str, Any]]] = None,
    social_posts: Optional[List[Dict[str, Any]]] = None,
    days: int = DEFAULT_DAYS,
    now: Optional[datetime] = None,
    pilot: Optional[str] = None,
    name: str = "",
) -> Dict[str, Any]:
    """Pure scorecard for one project (tests inject tickets/receipts)."""
    key = (project_key or "").strip().upper()
    days = max(1, min(int(days or DEFAULT_DAYS), MAX_DAYS))
    now = _as_utc(now or datetime.now(timezone.utc))
    start = _window_start(now, days)
    pilot_key = (pilot or pilot_project_key()).upper()

    stats = {step["id"]: _empty_step_stats() for step in AUTONOMY_STEPS}
    readiness = _step_readiness(key)
    _collect_ticket_events(tickets, start=start, end=now, stats=stats)
    if receipts:
        _collect_receipt_events(receipts, project_key=key, start=start, end=now, stats=stats)
    if social_posts:
        _collect_social_events(social_posts, start=start, end=now, stats=stats)

    step_rows: List[Dict[str, Any]] = []
    ready_n = 0
    agent_total = 0
    human_total = 0
    autonomy_sum = 0.0
    agent_shares: Dict[str, Dict[str, Any]] = {}

    for step in AUTONOMY_STEPS:
        sid = step["id"]
        st = stats[sid]
        ready_info = readiness.get(sid) or {"ready": False, "blocker": ""}
        ready = bool(ready_info.get("ready"))
        if ready:
            ready_n += 1
        agent_events = int(st["agent_events"])
        human_events = int(st["human_events"])
        events = int(st["events"])
        agent_total += agent_events
        human_total += human_events
        realized = _pct(agent_events, events)
        # Headline autonomy: gaps score 0. Ready steps with traffic use agent
        # share. Ready steps with no traffic credit full capability (no
        # counter-evidence) so deploy/marketing gaps still pull the total down.
        if not ready:
            step_autonomy = 0.0
        elif events > 0:
            step_autonomy = float(realized or 0.0)
        else:
            step_autonomy = 100.0
        autonomy_sum += step_autonomy
        for aid, bucket in st["by_agent"].items():
            share = agent_shares.setdefault(
                aid, {"id": aid, "label": bucket["label"] or aid, "events": 0}
            )
            share["label"] = bucket["label"] or share["label"]
            share["events"] += int(bucket["events"] or 0)
        step_rows.append(
            {
                "id": sid,
                "label": step["label"],
                "description": step["description"],
                "ready": ready,
                "blocker": ready_info.get("blocker") or "",
                "events": events,
                "agent_events": agent_events,
                "human_events": human_events,
                "realized_pct": realized,
                "autonomy_pct": round(step_autonomy, 1),
            }
        )

    by_agent = sorted(
        (
            {
                **row,
                "share_pct": _pct(int(row["events"]), agent_total) if agent_total else None,
            }
            for row in agent_shares.values()
            if int(row.get("events") or 0) > 0
        ),
        key=lambda r: (-int(r["events"]), str(r["id"])),
    )

    okr = _okr_status(tickets)
    total_steps = len(AUTONOMY_STEPS)
    readiness_pct = _pct(ready_n, total_steps) or 0.0
    observed_pct = _pct(agent_total, agent_total + human_total)
    autonomy_pct = round(autonomy_sum / total_steps, 1) if total_steps else 0.0
    return {
        "project_key": key,
        "name": name or key,
        "pilot": key == pilot_key,
        "okr": okr,
        "autonomy_pct": autonomy_pct,
        "readiness_pct": readiness_pct,
        "realized_pct": observed_pct,
        "observed_pct": observed_pct,
        "ready_steps": ready_n,
        "total_steps": total_steps,
        "gap_steps": total_steps - ready_n,
        "agent_events": agent_total,
        "human_events": human_total,
        "steps": step_rows,
        "by_agent": by_agent,
    }


def _receipt_started_before(receipt: Dict[str, Any], start: datetime) -> bool:
    ts = _parse_time(receipt.get("started_at") or receipt.get("created_at"))
    return ts is not None and ts < start


def _load_gateway_receipts(start: datetime) -> Tuple[List[Dict[str, Any]], bool]:
    """Page gateway receipts newest-first until the window starts.

    Returns ``(rows, truncated)``. ``truncated`` is true only when the page
    cap is hit while a further page still exists inside the window.
    """
    from bigas.gateway.receipts import list_receipts

    collected: List[Dict[str, Any]] = []
    cursor: Optional[str] = None
    for _page in range(RECEIPT_MAX_PAGES):
        rows, cursor = list_receipts(limit=RECEIPT_PAGE_SIZE, cursor=cursor)
        if not rows:
            cursor = None
            break
        reached_window_start = False
        for row in rows:
            if not isinstance(row, dict):
                continue
            if _receipt_started_before(row, start):
                reached_window_start = True
                break
            collected.append(row)
        if reached_window_start or not cursor:
            cursor = None
            break
    return collected, bool(cursor)


def autonomy_dashboard(
    *,
    user_id: str,
    days: int = DEFAULT_DAYS,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Load boards/tickets (+ optional gateway/social) and score autonomy per project."""
    from bigas.cockpit import _load_board_tickets
    from bigas.portfolio import project_name_map
    from bigas.tickets.service import TicketService

    days = max(1, min(int(days or DEFAULT_DAYS), MAX_DAYS))
    now = _as_utc(now or datetime.now(timezone.utc))
    start = _window_start(now, days)
    pilot = pilot_project_key()
    names = project_name_map()

    service = TicketService()
    boards = service.list_boards(user_id)
    tickets_by_board = _load_board_tickets(service, boards, user_id)

    tickets_by_project: Dict[str, List[Dict[str, Any]]] = {}
    for board in boards:
        project = (board.get("project_key") or "").strip().upper()
        if not project:
            continue
        tickets_by_project.setdefault(project, []).extend(
            tickets_by_board.get(board.get("board_id") or "", []) or []
        )

    receipts: List[Dict[str, Any]] = []
    receipts_truncated = False
    try:
        from bigas.gateway import service as gw

        if gw.gateway_enabled():
            receipts, receipts_truncated = _load_gateway_receipts(start)
    except Exception:
        logger.warning("Autonomy dashboard could not load gateway receipts", exc_info=True)

    social_by_project: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    try:
        from bigas.social_posts.service import SocialPostService

        for post in SocialPostService().list_posts() or []:
            pk = str(post.get("project_key") or "").strip().upper()
            if pk:
                social_by_project[pk].append(post)
    except Exception:
        logger.warning("Autonomy dashboard could not load social posts", exc_info=True)

    projects: List[Dict[str, Any]] = []
    for key in sorted(tickets_by_project.keys()):
        projects.append(
            summarize_project_autonomy(
                project_key=key,
                tickets=tickets_by_project[key],
                receipts=receipts,
                social_posts=social_by_project.get(key) or [],
                days=days,
                now=now,
                pilot=pilot,
                name=names.get(key) or key,
            )
        )

    # Pilot first, then lowest autonomy (gaps surface), then key.
    projects.sort(
        key=lambda row: (
            0 if row.get("pilot") else 1,
            float(row.get("autonomy_pct") if row.get("autonomy_pct") is not None else row.get("readiness_pct") or 0),
            str(row.get("project_key") or ""),
        )
    )

    ready_sum = sum(int(p.get("ready_steps") or 0) for p in projects)
    step_capacity = sum(int(p.get("total_steps") or 0) for p in projects)
    agent_sum = sum(int(p.get("agent_events") or 0) for p in projects)
    human_sum = sum(int(p.get("human_events") or 0) for p in projects)
    autonomy_vals = [float(p.get("autonomy_pct") or 0) for p in projects]
    autonomy_avg = round(sum(autonomy_vals) / len(autonomy_vals), 1) if autonomy_vals else None
    observed = _pct(agent_sum, agent_sum + human_sum)

    return {
        "days": days,
        "start": start.isoformat().replace("+00:00", "Z"),
        "end": now.isoformat().replace("+00:00", "Z"),
        "pilot_project": pilot,
        "manual_gate": dict(MANUAL_GATE),
        "truncated": receipts_truncated,
        "receipt_scan_cap": RECEIPT_PAGE_SIZE * RECEIPT_MAX_PAGES,
        "catalog": [dict(step) for step in AUTONOMY_STEPS],
        "projects": projects,
        "totals": {
            "projects": len(projects),
            "autonomy_pct": autonomy_avg,
            "readiness_pct": _pct(ready_sum, step_capacity),
            "realized_pct": observed,
            "observed_pct": observed,
            "agent_events": agent_sum,
            "human_events": human_sum,
        },
    }
