"""Cockpit Cards shipped dashboard: throughput rollups for the last N calendar days.

``GET /api/cockpit/shipped`` loads this. Cards in Done or Final approval whose
``updated_at`` falls in the window count as shipped (same status rule as the
This week tile). The window is the calendar days in ``series.days``, from UTC
midnight through the end of today, and daily buckets use that same stamp.
Prior-window totals power the WoW change. Cycle medians use stamps on those
shipped cards when present.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_DAYS = 7
MAX_DAYS = 30
TOP_N = 12
_WEEK_SKIP_TYPES = ("Epic", "Objective")


def _parse_time(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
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


def _as_utc(now: datetime) -> datetime:
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _window_start(now: datetime, days: int) -> datetime:
    """UTC midnight of the first calendar day in the N-day series."""
    now = _as_utc(now)
    return (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)


def _window_end(now: datetime) -> datetime:
    """Exclusive end: UTC midnight after the series' last calendar day."""
    now = _as_utc(now)
    return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def assignee_kind(assignee: Any) -> str:
    if not isinstance(assignee, dict):
        return "Unassigned"
    kind = str(assignee.get("type") or "").strip().lower()
    if kind == "agent":
        return "AI"
    if kind == "human":
        return "Human"
    return "Unassigned"


def _count_rows(counter: Dict[str, int], *, limit: int = TOP_N) -> List[Dict[str, Any]]:
    rows = [
        {"name": name, "label": name, "amount": count, "calls": count}
        for name, count in counter.items()
        if count
    ]
    rows.sort(key=lambda row: (-int(row["amount"]), str(row["name"])))
    return rows[:limit]


def _status_label(status: str) -> str:
    if status == "Final approval (manual)":
        return "Final approval"
    return status or "Unknown"


def _median(values: List[float]) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return round(ordered[mid], 2)
    return round((ordered[mid - 1] + ordered[mid]) / 2, 2)


def _mean(values: List[float]) -> Optional[float]:
    if not values:
        return None
    return round(sum(values) / len(values), 2)


def _change_pct(current: int, prior: int) -> Optional[float]:
    if prior <= 0:
        return None if current <= 0 else 100.0
    return round(((current - prior) / prior) * 100, 1)


def _collect_shipped_cards(
    boards: Iterable[Dict[str, Any]],
    tickets_by_board: Dict[str, List[Dict[str, Any]]],
    *,
    since: datetime,
    until: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Cards in a release-cut column whose update stamp falls in [since, until)."""
    from bigas.cockpit import _week_card
    from bigas.tickets.constants import is_in_release_cut

    cards: List[Dict[str, Any]] = []
    seen = set()
    for board in boards:
        project = (board.get("project_key") or "").strip().upper()
        if not project:
            continue
        for ticket in tickets_by_board.get(board.get("board_id") or "", []) or []:
            if (ticket.get("issue_type") or "") in _WEEK_SKIP_TYPES:
                continue
            if not is_in_release_cut(ticket.get("status") or "", project_key=project):
                continue
            updated = _parse_time(ticket.get("updated_at"))
            if updated is None or updated < since:
                continue
            if until is not None and updated >= until:
                continue
            card = _week_card(ticket, project)
            identity = str(card.get("key") or ticket.get("ticket_id") or "").strip()
            if identity:
                if identity in seen:
                    continue
                seen.add(identity)
            cards.append(card)
    cards.sort(
        key=lambda card: str(card.get("shipped_at") or card.get("updated_at") or ""),
        reverse=True,
    )
    return cards


def _releases_in_window(
    releases_by_project: Dict[str, Optional[List[Dict[str, Any]]]],
    tickets_by_project: Dict[str, List[Dict[str, Any]]],
    *,
    since: datetime,
) -> List[Dict[str, Any]]:
    from bigas.cockpit import _issues_on_version

    releases: List[Dict[str, Any]] = []
    for key, items in (releases_by_project or {}).items():
        project = str(key or "").strip().upper()
        for release in items or []:
            at = _parse_time(release.get("released_at"))
            if not release.get("released") or at is None or at < since:
                continue
            name = str(release.get("name") or "").strip()
            releases.append(
                {
                    "project_key": project,
                    "name": name,
                    "released_at": release.get("released_at") or "",
                    "issues": _issues_on_version(
                        tickets_by_project.get(project, []), project, name
                    ),
                }
            )
    releases.sort(key=lambda item: str(item.get("released_at") or ""), reverse=True)
    return releases


def summarize_shipped_cards(
    cards: List[Dict[str, Any]],
    *,
    days: int,
    now: datetime,
    prior_count: int = 0,
    releases: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Roll up shipped cards into chart-ready rows and a daily series."""
    days = max(1, min(int(days or DEFAULT_DAYS), MAX_DAYS))
    now = _as_utc(now)
    start = _window_start(now, days)

    by_project: Dict[str, int] = defaultdict(int)
    by_kind: Dict[str, int] = defaultdict(int)
    by_status: Dict[str, int] = defaultdict(int)
    by_assignee: Dict[str, int] = defaultdict(int)
    by_reporter: Dict[str, int] = defaultdict(int)
    to_pr: List[float] = []
    to_merge: List[float] = []

    from bigas.tickets.actors import actor_display

    for card in cards:
        project = str(card.get("project_key") or "").strip().upper() or "—"
        by_project[project] += 1
        kind = assignee_kind(card.get("assignee"))
        by_kind[kind] += 1
        by_status[_status_label(str(card.get("status") or ""))] += 1
        by_assignee[actor_display(card.get("assignee"))] += 1
        by_reporter[actor_display(card.get("reporter"))] += 1
        if card.get("hours_to_pr") is not None:
            try:
                to_pr.append(float(card["hours_to_pr"]))
            except (TypeError, ValueError):
                pass
        if card.get("hours_to_merge") is not None:
            try:
                to_merge.append(float(card["hours_to_merge"]))
            except (TypeError, ValueError):
                pass

    shipped = len(cards)
    series_days: List[Dict[str, Any]] = []
    for offset in range(days):
        day = (start + timedelta(days=offset)).date()
        day_iso = day.isoformat()
        project_counts: Dict[str, int] = defaultdict(int)
        kind_counts: Dict[str, int] = defaultdict(int)
        for card in cards:
            # Same stamp as collection, so a counted card always lands on a series day.
            stamp = _parse_time(card.get("updated_at"))
            if stamp is None or stamp.date() != day:
                continue
            project = str(card.get("project_key") or "").strip().upper() or "—"
            project_counts[project] += 1
            kind_counts[assignee_kind(card.get("assignee"))] += 1
        series_days.append(
            {
                "date": day_iso,
                "by_project": dict(project_counts),
                "by_kind": dict(kind_counts),
            }
        )

    # Stable donut order: Human, AI, Unassigned when present.
    kind_order = ["Human", "AI", "Unassigned"]
    kind_rows = [
        {"name": name, "label": name, "amount": by_kind[name], "calls": by_kind[name]}
        for name in kind_order
        if by_kind.get(name)
    ]
    for name, count in by_kind.items():
        if name not in kind_order and count:
            kind_rows.append({"name": name, "label": name, "amount": count, "calls": count})

    return {
        "days": days,
        "start": start.isoformat().replace("+00:00", "Z"),
        "end": now.isoformat().replace("+00:00", "Z"),
        "shipped": shipped,
        "shipped_prior": prior_count,
        "change_pct": _change_pct(shipped, prior_count),
        "shipped_human": int(by_kind.get("Human") or 0),
        "shipped_agent": int(by_kind.get("AI") or 0),
        "shipped_unassigned": int(by_kind.get("Unassigned") or 0),
        "ai_share_pct": round((by_kind.get("AI") or 0) / shipped * 100, 1) if shipped else None,
        "by_project": _count_rows(by_project),
        "by_kind": kind_rows,
        "by_status": _count_rows(by_status),
        "by_assignee": _count_rows(by_assignee),
        "by_reporter": _count_rows(by_reporter),
        "avg_hours_to_pr": _mean(to_pr),
        "median_hours_to_pr": _median(to_pr),
        "avg_hours_to_merge": _mean(to_merge),
        "median_hours_to_merge": _median(to_merge),
        "cycle_sample_count": len(to_merge),
        "cycle_pr_sample_count": len(to_pr),
        "series": {"days": series_days},
        "cards": cards,
        "releases": releases or [],
    }


def shipped_dashboard(
    *,
    user_id: str,
    days: int = DEFAULT_DAYS,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Load boards/tickets and build the Cards shipped dashboard payload."""
    from bigas.cockpit import _load_board_tickets
    from bigas.tickets.releases import list_releases
    from bigas.tickets.service import TicketService

    days = max(1, min(int(days or DEFAULT_DAYS), MAX_DAYS))
    now = _as_utc(now or datetime.now(timezone.utc))

    service = TicketService()
    boards = service.list_boards(user_id)
    tickets_by_board = _load_board_tickets(service, boards, user_id)

    board_keys = {
        (board.get("project_key") or "").strip().upper()
        for board in boards
        if (board.get("project_key") or "").strip()
    }
    releases_by_project: Dict[str, Optional[List[Dict[str, Any]]]] = {}
    tickets_by_project: Dict[str, List[Dict[str, Any]]] = {}
    for board in boards:
        project = (board.get("project_key") or "").strip().upper()
        if not project:
            continue
        tickets_by_project.setdefault(project, []).extend(
            tickets_by_board.get(board.get("board_id") or "", []) or []
        )

    for key in board_keys:
        try:
            releases_by_project[key] = list_releases(key)
        except Exception:
            logger.warning("Shipped dashboard could not list releases for %s", key, exc_info=True)
            releases_by_project[key] = None

    start = _window_start(now, days)
    until = _window_end(now)
    prior_since = start - timedelta(days=days)
    cards = _collect_shipped_cards(boards, tickets_by_board, since=start, until=until)
    prior_cards = _collect_shipped_cards(
        boards, tickets_by_board, since=prior_since, until=start
    )
    releases = _releases_in_window(
        releases_by_project, tickets_by_project, since=start
    )
    return summarize_shipped_cards(
        cards,
        days=days,
        now=now,
        prior_count=len(prior_cards),
        releases=releases,
    )
