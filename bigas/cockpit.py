"""Cockpit: one read model for "what needs me" across boards and deploys.

The cockpit is the start page for the daily loop: approve board cards,
watch AI work, ship releases, and run the weekly update. It reads what
already exists — board tickets and devops chat-thread state — and reads gateway activity plus optional heartbeat run
state for scheduled jobs (``heartbeats`` collection).

Needs you
    Tickets waiting for a description or plan approval (they block the AI)
    and devops threads waiting for a yes/no deploy confirm.
Sign-off
    Tickets in Final approval: shipped, waiting to be marked done. Kept out
    of "Needs you" because nothing is blocked on them; closed in bulk with
    ``close_signoff``.
AI working
    Tickets in an AI column and devops threads with a running pipeline poll.
Ship
    One row per deploy target with its default unreleased version, how
    many tickets are in that cut, the GitHub repo link, and — when a
    prepare/deploy is running — the live stage plus PR / fix-agent /
    Actions links. Next deploy lists tickets whose keys appear in
    commits that are merged but not yet in production (git freshness).
    Final approval cards that are already deployed stay under Sign-off
    only.
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout, as_completed
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from bigas.portfolio import ISSUE_KEY_SEARCH_RE, normalize_project_key
from bigas.tickets.constants import (
    AI_TRIGGER_STATUSES,
    is_in_release_cut,
    resolve_column_status,
)
from bigas.tickets.cycle_time import aggregate_cycle_stats, ticket_cycle_metrics
from bigas.tickets.semver import versions_match

logger = logging.getLogger(__name__)

# Manual column → (kind, column after approve, column after send back).
# Send back re-runs the AI step that produced the work, so it reads the
# human comment posted with it.
MANUAL_STEPS: Dict[str, Dict[str, str]] = {
    "Description approval (manual)": {
        "kind": "description",
        "label": "Description ready",
        "approve_status": "Design and plan (AI)",
        "send_back_status": "Research and describe (AI)",
    },
    "Design approval (manual)": {
        "kind": "design",
        "label": "Plan ready",
        "approve_status": "In Progress (AI)",
        "send_back_status": "Design and plan (AI)",
    },
    "Final approval (manual)": {
        "kind": "final",
        "label": "Test in production, then mark done",
        "approve_status": "Done",
        "send_back_status": "In Progress (AI)",
    },
}

AI_STAGE_LABELS = {
    "Research and describe (AI)": "Researching",
    "Design and plan (AI)": "Planning",
    "In Progress (AI)": "Implementing",
}

_PREPARE_PHASE_LABELS = {
    "preparing": "Preparing the release",
    "wait_review_workflow": "Waiting for the PR review workflow",
    "wait_actions_review": "Waiting for the PR review",
    "autofix": "Autofix running",
    "wait_merge": "Waiting for the merge",
    "pre_check": "Running the production pre-check",
}

_GPW_PHASE_LABELS = {
    "prepare_staging": "Building staging",
    "update_staging": "Updating staging",
    "teardown": "Tearing down staging",
    "backup": "Backing up production",
    "deploy_production": "Deploying to production",
    "deploying": "Deploying — waiting for GitHub Actions",
    "review_autofix": "Review and autofix",
}


def _slim_ticket(ticket: Dict[str, Any], board: Dict[str, Any]) -> Dict[str, Any]:
    from bigas.tickets.cycle_time import cycle_stamps_look_collapsed
    from bigas.tickets.review import repair_collapsed_cycle_stamps_if_needed

    if cycle_stamps_look_collapsed(ticket):
        repaired = repair_collapsed_cycle_stamps_if_needed(ticket)
        if repaired:
            ticket = repaired
    review = ticket.get("review") if isinstance(ticket.get("review"), dict) else {}
    cycle = ticket_cycle_metrics(ticket)
    return {
        "ticket_id": ticket.get("ticket_id"),
        "board_id": ticket.get("board_id") or board.get("board_id"),
        "key": ticket.get("key") or "",
        "title": ticket.get("title") or ticket.get("summary") or "",
        "status": ticket.get("status") or "",
        "issue_type": ticket.get("issue_type") or "",
        "fix_version": ticket.get("fix_version") or "",
        "labels": list(ticket.get("labels") or []),
        "project_key": (board.get("project_key") or "").upper(),
        "board_name": board.get("name") or "",
        "updated_at": ticket.get("updated_at") or "",
        "url": ticket.get("url") or "",
        "agent_url": ticket.get("agent_url") or "",
        "pr_url": str(review.get("pr_url") or ""),
        "comment_count": ticket.get("comment_count") or 0,
        "in_progress_at": cycle["in_progress_at"],
        "pr_created_at": cycle["pr_created_at"],
        "pr_merged_at": cycle["pr_merged_at"],
        "hours_to_pr": cycle["hours_to_pr"],
        "hours_to_merge": cycle["hours_to_merge"],
    }


def _ticket_items(
    boards: Iterable[Dict[str, Any]],
    tickets_by_board: Dict[str, List[Dict[str, Any]]],
) -> Dict[str, List[Dict[str, Any]]]:
    needs: List[Dict[str, Any]] = []
    working: List[Dict[str, Any]] = []
    signoff: List[Dict[str, Any]] = []
    for board in boards:
        project_key = (board.get("project_key") or "").strip().upper()
        if not project_key:
            continue  # personal boards have no AI workflow
        for ticket in tickets_by_board.get(board.get("board_id") or "", []):
            if (ticket.get("issue_type") or "") in ("Epic", "Objective"):
                continue
            status = resolve_column_status(ticket.get("status") or "", project_key=project_key)
            if not status:
                continue
            slim = _slim_ticket(ticket, board)
            if status in MANUAL_STEPS:
                step = MANUAL_STEPS[status]
                (signoff if step["kind"] == "final" else needs).append(
                    {
                        "id": f"ticket:{slim['ticket_id']}",
                        "type": "ticket",
                        "kind": step["kind"],
                        "label": step["label"],
                        "approve_status": step["approve_status"],
                        "send_back_status": step["send_back_status"],
                        "since": slim["updated_at"],
                        "ticket": slim,
                    }
                )
            elif status in AI_TRIGGER_STATUSES:
                working.append(
                    {
                        "id": f"ticket:{slim['ticket_id']}",
                        "type": "ticket",
                        "stage": AI_STAGE_LABELS.get(status, status),
                        "since": slim["updated_at"],
                        "ticket": slim,
                    }
                )
    return {"needs": needs, "working": working, "signoff": signoff}


def _deploy_items(threads: Iterable[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    from bigas.resources.devops.pipeline import (
        _deploy_poll_map_from_thread,
        _pending_map_from_thread,
    )
    from bigas.resources.devops.prepare import prepare_poll_map_from_thread

    needs: List[Dict[str, Any]] = []
    working: List[Dict[str, Any]] = []
    for thread in threads:
        if (thread.get("agent_id") or "") != "devops":
            continue
        thread_id = thread.get("thread_id") or ""
        updated = thread.get("updated_at") or ""

        for pending in _pending_map_from_thread(thread).values():
            if not pending.get("project_key"):
                continue
            kind = pending.get("kind") or "deploy"
            action = pending.get("action") or "deploy"
            version = pending.get("version") or ""
            target = (pending.get("project_key") or "").upper()
            title = f"Version {version}" if version else "Production deploy"
            if kind == "gpw" and action != "deploy":
                label = f"Confirm {action.replace('_', ' ')}"
            else:
                label = "Ready to deploy to production"
            needs.append(
                {
                    "id": f"deploy:{thread_id}:{target}",
                    "type": "deploy_confirm",
                    "kind": "ship",
                    "label": label,
                    "title": title,
                    "project_key": target,
                    "version": version,
                    "action": action,
                    "risk_level": pending.get("risk_level") or "",
                    "open_ticket_keys": list(pending.get("open_ticket_keys") or []),
                    "extra_commit_count": pending.get("extra_commit_count") or 0,
                    "thread_id": thread_id,
                    "since": updated,
                }
            )

        for poll in _deploy_poll_map_from_thread(thread).values():
            if not poll.get("project_key"):
                continue
            runs = [r for r in (poll.get("triggered") or []) if isinstance(r, dict)]
            # Older post-confirm polls omitted phase; treat a live Actions run as deploying.
            phase = str(poll.get("phase") or "").strip() or ("deploying" if runs else "")
            target = (poll.get("project_key") or "").upper()
            run_url = (runs[0].get("html_url") if runs else "") or ""
            working.append(
                {
                    "id": f"pipeline:{thread_id}:deploy:{target}",
                    "type": "pipeline",
                    "project_key": target,
                    "stage": _GPW_PHASE_LABELS.get(phase, phase.replace("_", " ") or "Running"),
                    "phase": phase,
                    "thread_id": thread_id,
                    "run_url": run_url,
                    "pr_url": "",
                    "agent_url": "",
                    "since": poll.get("started_at") or updated,
                }
            )

        for prep in prepare_poll_map_from_thread(thread).values():
            if not prep.get("project_key"):
                continue
            phase = prep.get("phase") or ""
            target = (prep.get("project_key") or "").upper()
            pr_url = str(prep.get("pr_url") or "").strip()
            agent_url = _prepare_agent_url(prep)
            working.append(
                {
                    "id": f"pipeline:{thread_id}:prepare:{target}",
                    "type": "pipeline",
                    "project_key": target,
                    "version": prep.get("version") or "",
                    "stage": _PREPARE_PHASE_LABELS.get(phase, phase.replace("_", " ") or "Preparing"),
                    "phase": phase,
                    "thread_id": thread_id,
                    # WorkingRow still uses run_url; prefer PR, fall back to agent.
                    "run_url": pr_url or agent_url,
                    "pr_url": pr_url,
                    "agent_url": agent_url,
                    "since": prep.get("started_at") or updated,
                }
            )
    return {"needs": needs, "working": working}


def _prepare_agent_url(prep: Dict[str, Any]) -> str:
    """Cursor autofix link from the prepare poll, including older polls that only stored agent_id."""
    url = str(prep.get("agent_url") or "").strip()
    if url:
        return url
    agent_id = str(prep.get("agent_id") or "").strip()
    if agent_id:
        return f"https://cursor.com/agents/{agent_id}"
    return ""


def latest_released_deploy(releases: Optional[Iterable[Dict[str, Any]]]) -> Optional[Dict[str, str]]:
    """Newest shipped board version, as ``vX.Y.Z`` plus ``released_at`` when known."""
    from bigas.tickets.semver import SemverError, parse_semver

    released = [
        item
        for item in (releases or [])
        if item and item.get("released") and str(item.get("name") or "").strip()
    ]
    if not released:
        return None

    def _sort_key(item: Dict[str, Any]) -> tuple:
        at = _parse_time(item.get("released_at")) or datetime.min.replace(tzinfo=timezone.utc)
        name = str(item.get("name") or "")
        try:
            parsed = parse_semver(name)
        except SemverError:
            parsed = (0, 0, 0)
        return (at, parsed)

    latest = max(released, key=_sort_key)
    name = str(latest.get("name") or "").strip()
    label = name if name.lower().startswith("v") else f"v{name}"
    return {
        "version": label,
        "released_at": str(latest.get("released_at") or "").strip(),
    }


def ship_deploy_ready(
    *,
    state: str,
    mode: str,
    release_mode: str,
    cut_count: Optional[int],
    ahead: Optional[bool],
    version: str = "",
) -> bool:
    """True when the ship card's deploy action should be the blue button.

    A confirm that is already waiting is ready. A versioned production cut
    with an open version and cards in it is ready. Otherwise only a positive
    git check counts: the production branch, the open version branch, or the
    staging candidate is ahead of what is already deployed. Unknown
    (``ahead is None``) stays quiet, and a versioned card with no open
    version stays quiet, so an idle card is not blue with nothing to ship.
    """
    if state == "waiting":
        return True
    if state == "running":
        return False
    if mode == "versioned" and release_mode != "development":
        if not version:
            return False
        if cut_count:
            return True
    return ahead is True


def staging_primary_prompt(
    commands: Iterable[Dict[str, Any]],
    *,
    stack_live: bool,
) -> str:
    """Prompt for the blue Ship action on a staging-rehearsal card.

    Prepare staging builds the stack. Once that URL answers (including a
    maintenance page), Update staging is the next step — same rule the
    chat uses when it adopts a live stack without copying the database.
    """
    prompts = [str(cmd.get("prompt") or "") for cmd in commands if isinstance(cmd, dict)]
    prepare = next((p for p in prompts if "prepare staging" in p.lower()), "")
    update = next((p for p in prompts if "update staging" in p.lower()), "")
    if stack_live and update:
        return update
    if prepare:
        return prepare
    return update or (prompts[0] if prompts else "")


_STAGING_LIVE_TTL_SEC = 60
# requests' timeout does not cover a hung DNS lookup. Abandon the probe so
# /api/cockpit can return; a probe that finishes later still fills the cache.
_STAGING_LIVE_WAIT_SEC = 4
_staging_live_cache: Dict[str, Tuple[float, bool]] = {}
_staging_live_lock = threading.Lock()


def reset_staging_live_cache_for_tests() -> None:
    with _staging_live_lock:
        _staging_live_cache.clear()


def _staging_live_cached(key: str, now: float) -> Optional[bool]:
    with _staging_live_lock:
        cached = _staging_live_cache.get(key)
    if not cached or now - cached[0] >= _STAGING_LIVE_TTL_SEC:
        return None
    return bool(cached[1])


def _remember_staging_live(key: str, checked_at: float, live: bool) -> None:
    """Record a check unless a newer one is already stored."""
    with _staging_live_lock:
        current = _staging_live_cache.get(key)
        if current is not None and current[0] > checked_at:
            return
        _staging_live_cache[key] = (checked_at, live)


def staging_stack_is_live(project_key: str) -> bool:
    """Cached reachability of one project's staging URL.

    This performs the HTTP check on a cache miss. ``/api/cockpit`` uses
    ``lookup_staging_live``, which gives up if the check is still running.
    """
    key = (project_key or "").strip().upper()
    if not key:
        return False
    now = datetime.now(timezone.utc).timestamp()
    cached = _staging_live_cached(key, now)
    if cached is not None:
        return cached
    live = False
    try:
        from bigas.resources.devops.gpw_pipeline import staging_envs, staging_stack_answers

        env = staging_envs().get(key)
        if env is not None:
            live = bool(staging_stack_answers(env))
    except Exception:
        logger.warning("Staging live check failed for %s", key, exc_info=True)
        live = False
    _remember_staging_live(key, now, live)
    return live


def lookup_staging_live(project_keys: Iterable[str]) -> Dict[str, bool]:
    """``{PROJECT: live}`` for the staging ship cards.

    Fresh cache hits return immediately. Misses are probed together, and a
    check that is still running after ``_STAGING_LIVE_WAIT_SEC`` is left in
    the background and reported false for this request. A probe that finishes
    later updates the cache, so the next cockpit poll can highlight Update
    staging without blocking this one.
    """
    now = datetime.now(timezone.utc).timestamp()
    keys: List[str] = []
    seen = set()
    for raw in project_keys:
        key = (raw or "").strip().upper()
        if not key or key in seen:
            continue
        seen.add(key)
        keys.append(key)
    if not keys:
        return {}

    out: Dict[str, bool] = {}
    missing: List[str] = []
    for key in keys:
        cached = _staging_live_cached(key, now)
        if cached is None:
            missing.append(key)
        else:
            out[key] = cached
    if not missing:
        return out

    def _one(key: str) -> bool:
        try:
            return bool(staging_stack_is_live(key))
        except Exception:
            logger.warning("Staging live check failed for %s", key, exc_info=True)
            return False

    pool = ThreadPoolExecutor(max_workers=min(4, len(missing)))
    try:
        futures = {pool.submit(_one, key): key for key in missing}
        try:
            for future in as_completed(futures, timeout=_STAGING_LIVE_WAIT_SEC):
                key = futures[future]
                try:
                    live = bool(future.result())
                except Exception:
                    logger.warning("Staging live check failed for %s", key, exc_info=True)
                    live = False
                out[key] = live
                _remember_staging_live(key, now, live)
        except FuturesTimeout:
            logger.warning("Staging live check timed out; ship cards keep Prepare staging")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    fetched_at = datetime.now(timezone.utc).timestamp()
    for key in missing:
        if key in out:
            continue
        cached = _staging_live_cached(key, fetched_at)
        if cached is None:
            out[key] = False
            _remember_staging_live(key, now, False)
        else:
            out[key] = cached
    return out


def _default_release(releases: Iterable[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    open_releases = [r for r in releases if not r.get("released")]
    for release in open_releases:
        if release.get("is_default"):
            return release
    return open_releases[0] if open_releases else None


# Ship card progress: Review → Build (merge or staging) → Confirm → Deploy → Done.
SHIP_STEPS = ("Review", "Build", "Confirm", "Deploy", "Done")
# Enough to name what is waiting. The card shows the first few and a count.
_PENDING_CAP = 20
STEP_REVIEW, STEP_BUILD, STEP_CONFIRM, STEP_DEPLOY = 0, 1, 2, 3
PHASE_STEPS = {
    # versioned prepare deploy (pending_prepare_poll)
    "preparing": STEP_REVIEW,
    "wait_review_workflow": STEP_REVIEW,
    "wait_actions_review": STEP_REVIEW,
    "autofix": STEP_REVIEW,
    "wait_merge": STEP_BUILD,
    "pre_check": STEP_CONFIRM,
    # staging rehearsal / production deploy (pending_deploy_poll)
    "review_autofix": STEP_REVIEW,
    "prepare_staging": STEP_BUILD,
    "update_staging": STEP_BUILD,
    "teardown": STEP_BUILD,
    "backup": STEP_DEPLOY,
    "deploy_production": STEP_DEPLOY,
    # Post-confirm Actions poll (versioned prepare → yes → trigger)
    "deploying": STEP_DEPLOY,
}


def _pending_from_freshness(fresh: Dict[str, Any]) -> tuple:
    """Commits the git check already found, in the same shape as cut cards."""
    raw = fresh.get("pending") if isinstance(fresh.get("pending"), list) else []
    items: List[Dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        title = str(item.get("title") or "").strip()
        if not key and not title:
            continue
        items.append({"key": key, "title": title, "url": str(item.get("url") or "").strip()})
        if len(items) >= _PENDING_CAP:
            break
    try:
        count = int(fresh.get("pending_count") or 0)
    except (TypeError, ValueError):
        count = 0
    if count < len(items):
        count = len(items)
    return items, count


def _ticket_keys_for_project(project_key: str, text: str) -> List[str]:
    """Issue keys for this project mentioned in commit/PR text, first seen order."""
    prefix = f"{normalize_project_key(project_key)}-"
    found: List[str] = []
    seen = set()
    for match in ISSUE_KEY_SEARCH_RE.finditer(text or ""):
        key = match.group(1).upper()
        if not key.startswith(prefix) or key in seen:
            continue
        seen.add(key)
        found.append(key)
    return found


def _pending_merged_not_deployed(
    *,
    project_key: str,
    fresh: Dict[str, Any],
    tickets: Iterable[Dict[str, Any]],
) -> tuple:
    """Tickets (or commits) waiting on the next deploy.

    Undeployed commits from git freshness are the source of truth. Ticket keys
    found in those subjects are resolved to board cards so Next deploy lists
    merged work, not every Final approval card on the open version (those may
    already be in production under Sign-off). Commits with no ticket key still
    appear as commit rows. A key with no board card (mistype, deleted) keeps
    the commit subject and GitHub URL so the row stays clickable. ``pending_count``
    stays the git freshness total (commits ahead) when that is larger than the
    rows returned — the ship card expands from ``pending`` itself and only
    mentions extra commits, never more tickets than rows.
    """
    commit_items, commit_count = _pending_from_freshness(fresh)
    if not commit_items and commit_count <= 0:
        return [], 0

    by_key: Dict[str, Dict[str, Any]] = {}
    for ticket in tickets:
        if not isinstance(ticket, dict):
            continue
        key = str(ticket.get("key") or "").strip().upper()
        if key and key not in by_key:
            by_key[key] = ticket

    items: List[Dict[str, str]] = []
    seen_keys = set()
    for item in commit_items:
        if len(items) >= _PENDING_CAP:
            break
        commit_url = str(item.get("url") or "").strip()
        commit_title = str(item.get("title") or "").strip()
        blob = f"{item.get('key') or ''} {commit_title}"
        keys = _ticket_keys_for_project(project_key, blob)
        if not keys:
            items.append(
                {
                    "key": item.get("key") or "",
                    "title": commit_title,
                    "url": commit_url,
                }
            )
            continue
        for key in keys:
            if len(items) >= _PENDING_CAP:
                break
            if key in seen_keys:
                continue
            seen_keys.add(key)
            card = by_key.get(key)
            if card:
                title = str(card.get("title") or card.get("summary") or "").strip()
                if title.lower().startswith(key.lower()):
                    title = title[len(key) :].lstrip(" :—-").strip()
                # Prefer the board link; fall back to the commit when the card
                # has no URL (or the key was never a board card).
                url = str(card.get("url") or "").strip() or commit_url
                items.append({"key": key, "title": title, "url": url})
            else:
                title = commit_title
                if title.lower().startswith(key.lower()):
                    title = title[len(key) :].lstrip(" :—-").strip()
                items.append({"key": key, "title": title, "url": commit_url})
    count = commit_count if commit_count > len(items) else len(items)
    return items, count


def _ship_rows(
    *,
    boards: Iterable[Dict[str, Any]],
    tickets_by_board: Dict[str, List[Dict[str, Any]]],
    projects: Iterable[Dict[str, Any]],
    command_groups: Iterable[Dict[str, Any]],
    releases_by_project: Dict[str, List[Dict[str, Any]]],
    deploy_items: Dict[str, List[Dict[str, Any]]],
    release_modes: Optional[Dict[str, str]] = None,
    deploy_freshness: Optional[Dict[str, Dict[str, Any]]] = None,
    tickets_loaded: bool = True,
    staging_live_by_key: Optional[Dict[str, bool]] = None,
) -> List[Dict[str, Any]]:
    """One row per deploy target.

    ``release_modes`` maps project key → ``production`` (versioned releases) or
    ``development`` (deploys from the production branch). Unknown keys count
    as production, which is how every versioned row behaved before.

    ``staging_live_by_key`` is the precomputed staging URL check. A missing
    key stays false (Prepare staging). This function does no network I/O.
    """
    modes = release_modes or {}
    freshness = deploy_freshness or {}
    staging_live = staging_live_by_key or {}

    tickets_by_project: Dict[str, List[Dict[str, Any]]] = {}
    for board in boards:
        key = (board.get("project_key") or "").strip().upper()
        if key:
            tickets_by_project.setdefault(key, []).extend(
                tickets_by_board.get(board.get("board_id") or "", [])
            )

    def _with_deploy_cue(
        row: Dict[str, Any],
        *,
        cut_count: Optional[int],
    ) -> Dict[str, Any]:
        key = row["key"]
        releases = releases_by_project[key] if key in releases_by_project else []
        release_error = releases is None
        fresh = freshness.get(key) or {}
        board_latest = None if release_error else latest_released_deploy(releases or [])
        github_latest = fresh.get("latest") if isinstance(fresh.get("latest"), dict) else None
        ahead = fresh.get("ahead") if key in freshness else None
        ahead_flag = ahead if isinstance(ahead, bool) else None
        row["latest_deploy"] = board_latest or github_latest or None
        # null = git compare not in this payload (shell, or freshness timed out).
        # The client keeps the last Next deploy list until ahead is known.
        row["ahead"] = ahead_flag
        row["deploy_ready"] = ship_deploy_ready(
            state=row["state"],
            mode=row["mode"],
            release_mode=row["release_mode"],
            cut_count=cut_count,
            ahead=ahead_flag,
            version=str(row.get("version") or ""),
        )
        items, count = _pending_merged_not_deployed(
            project_key=key,
            fresh=fresh if isinstance(fresh, dict) else {},
            tickets=tickets_by_project.get(key, []),
        )
        row["pending"] = items
        row["pending_count"] = count
        return row

    def _norm_key(value: Any) -> str:
        return (value or "").upper()

    def _index_by_key(items: Iterable[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        indexed: Dict[str, Dict[str, Any]] = {}
        for item in items:
            item_key = _norm_key(item.get("project_key"))
            if item_key and item_key not in indexed:
                indexed[item_key] = item
        return indexed

    waiting_by_key = _index_by_key(deploy_items["needs"])
    running_by_key = _index_by_key(deploy_items["working"])
    from bigas.portfolio import repo_map as _repo_map

    repos = _repo_map()

    def _repo_fields(key: str) -> Dict[str, str]:
        repo = str(repos.get(key) or "").strip()
        return {
            "repo": repo,
            "repo_url": f"https://github.com/{repo}" if repo else "",
        }

    def _state(key: str) -> Dict[str, Any]:
        item = waiting_by_key.get(key)
        if item:
            return {
                "state": "waiting",
                "detail": item["label"],
                "thread_id": item["thread_id"],
                "step": STEP_CONFIRM,
                "pr_url": "",
                "agent_url": "",
                "run_url": "",
            }
        item = running_by_key.get(key)
        if item:
            return {
                "state": "running",
                "detail": item["stage"],
                "thread_id": item["thread_id"],
                "step": PHASE_STEPS.get(item.get("phase") or "", STEP_REVIEW),
                "pr_url": str(item.get("pr_url") or "").strip(),
                "agent_url": str(item.get("agent_url") or "").strip(),
                "run_url": str(item.get("run_url") or "").strip(),
            }
        return {
            "state": "idle",
            "detail": "",
            "thread_id": "",
            "step": None,
            "pr_url": "",
            "agent_url": "",
            "run_url": "",
        }

    rows: List[Dict[str, Any]] = []
    for group in command_groups:
        key = _norm_key(group.get("key"))
        if not key:
            continue
        commands = list(group.get("commands") or [])
        stack_live = bool(staging_live.get(key, False))
        rows.append(
            _with_deploy_cue(
                {
                    "key": key,
                    "name": group.get("name") or key,
                    "mode": "staging",
                    "release_mode": "production",
                    "version": "",
                    "cut_count": None,
                    "commands": commands,
                    "primary_prompt": staging_primary_prompt(commands, stack_live=stack_live),
                    "staging_live": stack_live,
                    **_repo_fields(key),
                    **_state(key),
                },
                cut_count=None,
            )
        )
    seen = {row["key"] for row in rows}
    for project in projects:
        key = _norm_key(project.get("key"))
        if not key or key in seen:
            continue
        # load_cockpit stores None for a project whose releases failed to load;
        # a missing key means the project has no releases yet.
        releases = releases_by_project[key] if key in releases_by_project else []
        release_error = releases is None
        release = None if release_error else _default_release(releases)
        version = (release or {}).get("name") or ""
        release_mode = modes.get(key, "production")
        if release_mode == "development":
            commands = [{"label": "Deploy", "prompt": f"deploy {key} to production"}]
        else:
            commands = [{"label": "Prepare deploy", "prompt": f"prepare deploy {key} {version}".strip()}]
        # A shell response has not read the board yet, so a cut of 0 would be a lie.
        cut_count: Optional[int] = None
        if tickets_loaded:
            cut = [
                t
                for t in tickets_by_project.get(key, [])
                if version
                and str(t.get("fix_version") or "").lstrip("vV") == version.lstrip("vV")
                and is_in_release_cut(t.get("status") or "", project_key=key)
            ]
            cut_count = len(cut)
        rows.append(
            _with_deploy_cue(
                {
                    "key": key,
                    "name": project.get("name") or key,
                    "mode": "versioned",
                    "release_mode": release_mode,
                    "version": version,
                    "cut_count": cut_count,
                    "release_error": release_error,
                    "commands": commands,
                    **_repo_fields(key),
                    **_state(key),
                },
                cut_count=cut_count,
            )
        )
    return rows


# A card that has sat in an AI column this long has almost certainly stopped:
# research and planning take minutes, implement at most a couple of hours.
STUCK_AFTER = timedelta(hours=24)
PIPELINE_STUCK_AFTER = timedelta(hours=6)
WEEK = timedelta(days=7)


def _parse_time(value: Any) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _split_stuck(items: List[Dict[str, Any]], now: datetime) -> tuple:
    running, stuck = [], []
    for item in items:
        since = _parse_time(item.get("since"))
        limit = PIPELINE_STUCK_AFTER if item.get("type") == "pipeline" else STUCK_AFTER
        if since and now - since > limit:
            stuck.append({**item, "stuck": True})
        else:
            running.append(item)
    return running, stuck


_WEEK_SKIP_TYPES = ("Epic", "Objective")


def _week_card(ticket: Dict[str, Any], project: str) -> Dict[str, Any]:
    from bigas.tickets.actors import normalize_ticket_actors

    status = ticket.get("status") or ""
    cycle = ticket_cycle_metrics(ticket)
    normalized = normalize_ticket_actors(ticket)
    shipped_at = (normalized.get("done_at") or normalized.get("updated_at") or "").strip()
    return {
        "key": normalized.get("key") or "",
        "title": normalized.get("title") or normalized.get("summary") or "",
        "project_key": project,
        "status": resolve_column_status(status, project_key=project) or status,
        "updated_at": normalized.get("updated_at") or "",
        "shipped_at": shipped_at,
        "reporter": normalized.get("reporter"),
        "assignee": normalized.get("assignee"),
        "in_progress_at": cycle["in_progress_at"],
        "pr_created_at": cycle["pr_created_at"],
        "pr_merged_at": cycle["pr_merged_at"],
        "hours_to_pr": cycle["hours_to_pr"],
        "hours_to_merge": cycle["hours_to_merge"],
    }


def _issue_sort_key(key: str) -> tuple:
    text = str(key or "")
    head, sep, tail = text.rpartition("-")
    if sep and tail.isdigit():
        return (head, int(tail))
    return (text, 0)


def _issues_on_version(
    tickets: Iterable[Dict[str, Any]],
    project: str,
    version: str,
) -> List[Dict[str, Any]]:
    """Board cards tagged with this fix version. Epics are not release contents.

    A project can list the same card on more than one board. Count each key once.
    """
    name = (version or "").strip()
    if not name:
        return []
    seen = set()
    issues: List[Dict[str, Any]] = []
    for ticket in tickets:
        if (ticket.get("issue_type") or "") in _WEEK_SKIP_TYPES:
            continue
        if not versions_match(str(ticket.get("fix_version") or ""), name):
            continue
        card = _week_card(ticket, project)
        card_key = card.get("key")
        if card_key:
            if card_key in seen:
                continue
            seen.add(card_key)
        issues.append(card)
    issues.sort(key=lambda card: _issue_sort_key(str(card.get("key") or "")), reverse=True)
    return issues


def _unique_tickets(tickets: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One row per card when the same issue is listed on more than one board."""
    seen = set()
    unique: List[Dict[str, Any]] = []
    for ticket in tickets:
        identity = str(ticket.get("ticket_id") or ticket.get("key") or "").strip()
        if identity:
            if identity in seen:
                continue
            seen.add(identity)
        unique.append(ticket)
    return unique


def _week_stats(
    boards: Iterable[Dict[str, Any]],
    tickets_by_board: Dict[str, List[Dict[str, Any]]],
    releases_by_project: Dict[str, Optional[List[Dict[str, Any]]]],
    now: datetime,
) -> Dict[str, Any]:
    """Cards that reached Final approval or Done, and releases shipped, in the last 7 days.

    Shipped count still uses last update while in a shipped column (no full
    status history). Cycle-time averages use ``pr_merged_at`` + ``in_progress_at``
    when those stamps exist. Each release also lists the cards tagged with that
    version, including ones last touched earlier.
    """
    since = now - WEEK
    shipped: Dict[str, int] = {}
    cards: List[Dict[str, Any]] = []
    tickets_by_project: Dict[str, List[Dict[str, Any]]] = {}
    all_project_tickets: List[Dict[str, Any]] = []
    for board in boards:
        key = (board.get("project_key") or "").strip().upper()
        if not key:
            continue
        tickets = list(tickets_by_board.get(board.get("board_id") or "", []) or [])
        tickets_by_project.setdefault(key, []).extend(tickets)
        all_project_tickets.extend(tickets)
        for t in tickets:
            if (t.get("issue_type") or "") in _WEEK_SKIP_TYPES:
                continue
            updated = _parse_time(t.get("updated_at"))
            if updated and updated >= since and is_in_release_cut(t.get("status") or "", project_key=key):
                shipped[key] = shipped.get(key, 0) + 1
                cards.append(_week_card(t, key))
    releases = []
    for key, items in (releases_by_project or {}).items():
        project = str(key or "").strip().upper()
        for r in items or []:
            at = _parse_time(r.get("released_at"))
            if r.get("released") and at and at >= since:
                name = str(r.get("name") or "").strip()
                releases.append(
                    {
                        "project_key": project,
                        "name": name,
                        "released_at": r.get("released_at") or "",
                        "issues": _issues_on_version(tickets_by_project.get(project, []), project, name),
                    }
                )
    cards.sort(key=lambda card: str(card.get("shipped_at") or card.get("updated_at") or ""), reverse=True)
    releases.sort(key=lambda item: str(item.get("released_at") or ""), reverse=True)
    cycle = aggregate_cycle_stats(_unique_tickets(all_project_tickets), since=since)
    from bigas.tickets.actors import (
        shipped_counts_by_actor,
        split_human_agent_cards,
    )

    shipped_split = split_human_agent_cards(cards)
    return {
        "shipped": sum(shipped.values()),
        "shipped_by_project": shipped,
        "cards": cards,
        "releases": releases,
        **cycle,
        "by_assignee": shipped_counts_by_actor(cards, "assignee"),
        "by_reporter": shipped_counts_by_actor(cards, "reporter"),
        "shipped_human": shipped_split["human"],
        "shipped_agent": shipped_split["agent"],
    }


def _sort_by_since(items: List[Dict[str, Any]], *, newest_first: bool) -> List[Dict[str, Any]]:
    return sorted(items, key=lambda i: str(i.get("since") or ""), reverse=newest_first)


def build_cockpit(
    *,
    boards: List[Dict[str, Any]],
    tickets_by_board: Dict[str, List[Dict[str, Any]]],
    threads: List[Dict[str, Any]],
    projects: Optional[List[Dict[str, Any]]] = None,
    command_groups: Optional[List[Dict[str, Any]]] = None,
    releases_by_project: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    now: Optional[datetime] = None,
    release_modes: Optional[Dict[str, str]] = None,
    deploy_freshness: Optional[Dict[str, Dict[str, Any]]] = None,
    tickets_loaded: bool = True,
    staging_live_by_key: Optional[Dict[str, bool]] = None,
    goals: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Assemble the cockpit payload from already-loaded data (pure function).

    ``tickets_loaded`` false is the fast shell: ship, week releases, and running
    pipelines, with Needs you left unset so the page can paint before the board
    scan. Counts for that section stay null rather than zero.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    ticket_items = _ticket_items(boards, tickets_by_board) if tickets_loaded else {
        "needs": [],
        "working": [],
        "signoff": [],
    }
    deploy_items = _deploy_items(threads)
    heartbeat_needs: List[Dict[str, Any]] = []
    if tickets_loaded:
        try:
            from bigas.heartbeats import missed_heartbeat_needs

            heartbeat_needs = missed_heartbeat_needs(now)
        except Exception:
            logger.warning("Cockpit could not evaluate heartbeat warnings", exc_info=True)
    # Deploy confirms first, then stale heartbeats, then oldest cards.
    needs = (
        deploy_items["needs"]
        + _sort_by_since(heartbeat_needs, newest_first=False)
        + _sort_by_since(ticket_items["needs"], newest_first=False)
    )
    working, stuck = _split_stuck(
        deploy_items["working"] + _sort_by_since(ticket_items["working"], newest_first=True), now
    )
    ship = _ship_rows(
        boards=boards,
        tickets_by_board=tickets_by_board,
        projects=projects or [],
        command_groups=command_groups or [],
        releases_by_project=releases_by_project or {},
        deploy_items=deploy_items,
        release_modes=release_modes,
        deploy_freshness=deploy_freshness,
        tickets_loaded=tickets_loaded,
        staging_live_by_key=staging_live_by_key,
    )
    signoff = _sort_by_since(ticket_items["signoff"], newest_first=True)
    week = _week_stats(boards, tickets_by_board, releases_by_project or {}, now)
    if not tickets_loaded:
        # Issues stay unset until the board scan finishes, so the drawer does
        # not show an empty release while the cards are still loading.
        week = {
            **week,
            "shipped": None,
            "shipped_by_project": None,
            "cards": None,
            "avg_hours_to_pr": None,
            "median_hours_to_pr": None,
            "avg_hours_to_merge": None,
            "median_hours_to_merge": None,
            "cycle_sample_count": None,
            "cycle_pr_sample_count": None,
            "avg_research_hours": None,
            "research_sample_count": None,
            "avg_design_hours": None,
            "design_sample_count": None,
            "by_assignee": None,
            "by_reporter": None,
            "shipped_human": None,
            "shipped_agent": None,
            "releases": [{**item, "issues": None} for item in (week.get("releases") or [])],
        }
        needs_out = None
        signoff_out = None
        needs_count = None
        signoff_count = None
    else:
        needs_out = needs
        signoff_out = signoff
        needs_count = len(needs)
        signoff_count = len(signoff)
    return {
        "partial": not tickets_loaded,
        "needs": needs_out,
        "working": working,
        "stuck": stuck,
        "signoff": signoff_out,
        "ship": ship,
        "ship_steps": list(SHIP_STEPS),
        "week": week,
        "goals": goals,
        "counts": {
            "needs": needs_count,
            "working": len(working),
            "stuck": len(stuck),
            "signoff": signoff_count,
        },
    }


MAX_SIGNOFF_BATCH = 500


def close_signoff(user_id: str, ticket_ids: List[str]) -> Dict[str, Any]:
    """Move Final approval tickets to Done in one go.

    Each ticket is marked ``done_processed`` first, so the per-ticket Done note
    to the Product thread is skipped; one summary is posted instead.
    """
    from bigas.chat.activity import mirror_to_activity_feed, post_to_agent_thread
    from bigas.tickets.service import TicketService
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    service = TicketService()
    closed: List[str] = []
    skipped: List[Dict[str, str]] = []
    for ticket_id in list(dict.fromkeys(ticket_ids))[:MAX_SIGNOFF_BATCH]:
        ticket = store.get_ticket(ticket_id)
        if not ticket:
            skipped.append({"ticket_id": ticket_id, "reason": "not found"})
            continue
        board = store.get_board(ticket.get("board_id") or "") or {}
        key = ticket.get("key") or ticket_id
        if board.get("user_id") != user_id:
            skipped.append({"ticket_id": ticket_id, "reason": "not yours"})
            continue
        project_key = (board.get("project_key") or "").upper()
        status = resolve_column_status(ticket.get("status") or "", project_key=project_key or None)
        if status != "Final approval (manual)":
            skipped.append({"ticket_id": ticket_id, "key": key, "reason": f"in {ticket.get('status')}"})
            continue
        try:
            store.update_ticket(ticket_id, done_processed=True)
            service.update_ticket(
                ticket_id, user_id=user_id, previous_status=ticket.get("status"), status="Done"
            )
            closed.append(key)
        except Exception as exc:  # keep going; report per ticket
            logger.warning("Cockpit sign-off failed for %s", key, exc_info=True)
            skipped.append({"ticket_id": ticket_id, "key": key, "reason": str(exc)[:120]})

    if closed:
        shown = ", ".join(closed[:20]) + (f" and {len(closed) - 20} more" if len(closed) > 20 else "")
        msg = f"Marked {len(closed)} shipped card{'s' if len(closed) != 1 else ''} done from the cockpit: {shown}."
        try:
            mirror_to_activity_feed(msg, type_="ticket", source="product")
            post_to_agent_thread("product", f"Progress note: {msg}")
        except Exception:
            logger.warning("Cockpit sign-off summary was not posted", exc_info=True)
    return {"closed": closed, "skipped": skipped}


def _load_board_tickets(service, boards: List[Dict[str, Any]], user_id: str) -> Dict[str, List[Dict[str, Any]]]:
    """Tickets for every project board. Several boards are read at once."""
    tickets_by_board: Dict[str, List[Dict[str, Any]]] = {}
    board_ids = [
        board.get("board_id") or ""
        for board in boards
        if (board.get("project_key") or "").strip()
    ]

    def _one(board_id: str):
        try:
            return board_id, service.list_tickets(board_id, user_id=user_id)
        except Exception:
            logger.warning("Cockpit could not list tickets for board %s", board_id, exc_info=True)
            return board_id, []

    if len(board_ids) <= 1:
        for board_id in board_ids:
            loaded_id, tickets = _one(board_id)
            tickets_by_board[loaded_id] = tickets
        return tickets_by_board

    with ThreadPoolExecutor(max_workers=min(8, len(board_ids))) as pool:
        for loaded_id, tickets in pool.map(_one, board_ids):
            tickets_by_board[loaded_id] = tickets
    return tickets_by_board


def load_cockpit(
    user_id: str,
    *,
    include_tickets: bool = True,
    include_freshness: bool = True,
    refresh_goals: bool = False,
) -> Dict[str, Any]:
    """Load boards, tickets, devops threads and releases for one user.

    The shell (``include_tickets`` and ``include_freshness`` false) skips the
    board scan, the git compare, and the staging reachability check so This
    week, Ship, and AI working can render before Needs you.

    Goals strip status is cached for a day; ``refresh_goals`` forces a rebuild.
    """
    from bigas.chat.db import get_chat_store
    from bigas.tickets.releases import list_releases
    from bigas.tickets.service import TicketService

    service = TicketService()
    try:
        boards = service.list_boards(user_id)
    except Exception:
        logger.warning("Cockpit could not list boards", exc_info=True)
        boards = []
    tickets_by_board: Dict[str, List[Dict[str, Any]]] = {}
    ticket_pool = None
    ticket_future = None
    if include_tickets:
        # Overlap the board scan with releases and the git compare below.
        ticket_pool = ThreadPoolExecutor(max_workers=1)
        ticket_future = ticket_pool.submit(_load_board_tickets, service, boards, user_id)

    try:
        threads = get_chat_store().list_threads(user_id)
    except Exception:
        logger.warning("Cockpit could not list chat threads", exc_info=True)
        threads = []

    projects: List[Dict[str, Any]] = []
    command_groups: List[Dict[str, Any]] = []
    try:
        from bigas.resources.devops.prepare import list_shortcut_projects

        projects = list_shortcut_projects()
    except Exception:
        logger.warning("Cockpit could not list deploy projects", exc_info=True)
    try:
        from bigas.resources.devops.gpw_pipeline import list_gpw_command_shortcuts

        command_groups = list_gpw_command_shortcuts()
    except Exception:
        logger.warning("Cockpit could not list staging environments", exc_info=True)

    board_keys = {
        (b.get("project_key") or "").strip().upper() for b in boards if b.get("project_key")
    }
    releases_by_project: Dict[str, List[Dict[str, Any]]] = {}
    release_keys = {
        (item.get("key") or "").upper()
        for item in list(projects) + list(command_groups)
        if (item.get("key") or "").strip()
    }
    for key in release_keys:
        if key not in board_keys:
            continue
        try:
            releases_by_project[key] = list_releases(key)
        except Exception:
            logger.warning("Cockpit could not list releases for %s", key, exc_info=True)
            releases_by_project[key] = None  # shown as an error, not as "no version"
    # Only show deploy targets the user has a board for. Built-in staging
    # environments exist for every install, so they need the same filter.
    projects = [p for p in projects if (p.get("key") or "").upper() in board_keys]
    command_groups = [g for g in command_groups if (g.get("key") or "").upper() in board_keys]

    release_modes: Dict[str, str] = {}
    release_prefixes: Dict[str, str] = {}
    try:
        from bigas.go_live import release_state
    except Exception:
        logger.warning("Cockpit could not read release modes", exc_info=True)
    else:
        for project in projects:
            key = (project.get("key") or "").upper()
            try:
                state = release_state(key)
            except Exception:
                logger.warning("Cockpit could not read release mode for %s", key, exc_info=True)
                continue
            release_modes[key] = state["mode"]
            release_prefixes[key] = (state.get("release_prefix") or "").strip()

    freshness: Dict[str, Dict[str, Any]] = {}
    staging_live: Dict[str, bool] = {}
    # Probe alongside the git compare, not inside build_cockpit. A slow staging
    # URL then cannot hold the pure assembly, or the fast shell, on the request
    # thread. The join is instant when the cache is warm or the compare is slower.
    staging_pool: Optional[ThreadPoolExecutor] = None
    staging_future = None
    if include_freshness and command_groups:
        staging_pool = ThreadPoolExecutor(max_workers=1)
        staging_future = staging_pool.submit(
            lookup_staging_live,
            [(group.get("key") or "") for group in command_groups],
        )
    if include_freshness:
        try:
            from bigas.cockpit_freshness import lookup_deploy_freshness

            freshness = lookup_deploy_freshness(
                _freshness_specs(
                    projects,
                    command_groups,
                    release_modes,
                    release_prefixes,
                    releases_by_project,
                )
            )
        except Exception:
            logger.warning("Cockpit could not check for undeployed changes", exc_info=True)
    if staging_future is not None and staging_pool is not None:
        pool = staging_pool
        try:
            loaded = staging_future.result(timeout=_STAGING_LIVE_WAIT_SEC + 1)
            if isinstance(loaded, dict):
                staging_live = {str(key): bool(value) for key, value in loaded.items()}
        except FuturesTimeout:
            logger.warning("Staging live check timed out; ship cards keep Prepare staging")
        except Exception:
            logger.warning("Cockpit could not check staging reachability", exc_info=True)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    if ticket_future is not None:
        try:
            tickets_by_board = ticket_future.result()
        except Exception:
            logger.warning("Cockpit could not list tickets", exc_info=True)
            tickets_by_board = {}
        finally:
            ticket_pool.shutdown(wait=False)

    goals: Optional[List[Dict[str, Any]]] = None
    try:
        from bigas.features import feature_enabled
        from bigas.okr.strip import build_goals_strip
        from bigas.tickets.store import get_ticket_store

        if feature_enabled("objectives"):
            goals = build_goals_strip(
                get_ticket_store(), user_id=user_id, refresh=refresh_goals
            )
    except Exception:
        logger.warning("Cockpit could not load goals strip", exc_info=True)

    return build_cockpit(
        boards=boards,
        tickets_by_board=tickets_by_board,
        threads=threads,
        projects=projects,
        command_groups=command_groups,
        releases_by_project=releases_by_project,
        release_modes=release_modes,
        deploy_freshness=freshness,
        tickets_loaded=include_tickets,
        staging_live_by_key=staging_live,
        goals=goals,
    )


def _freshness_specs(
    projects: Iterable[Dict[str, Any]],
    command_groups: Iterable[Dict[str, Any]],
    release_modes: Dict[str, str],
    release_prefixes: Dict[str, str],
    releases_by_project: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """What each ship card needs from git: ahead-of-deploy, and a version if the board has none."""
    specs: List[Dict[str, Any]] = []
    for group in command_groups:
        key = (group.get("key") or "").upper()
        if not key:
            continue
        releases = releases_by_project.get(key)
        specs.append(
            {
                "key": key,
                "mode": "staging",
                "release_mode": "production",
                "version": "",
                "release_prefix": "",
                "need_latest": not latest_released_deploy(releases or []),
            }
        )
    seen = {spec["key"] for spec in specs}
    for project in projects:
        key = (project.get("key") or "").upper()
        if not key or key in seen:
            continue
        releases = releases_by_project.get(key)
        release = None if releases is None else _default_release(releases or [])
        specs.append(
            {
                "key": key,
                "mode": "versioned",
                "release_mode": release_modes.get(key, "production"),
                "version": (release or {}).get("name") or "",
                "release_prefix": release_prefixes.get(key) or "staging",
                "need_latest": releases is not None and not latest_released_deploy(releases or []),
            }
        )
    return specs
