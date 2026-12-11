"""Structured review links on internal-board tickets.

A ticket that produced a PR (or other deliverable) stores clickable review
targets on the ticket itself so chat and the board do not have to reconstruct
them from comments.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence
from urllib.parse import urlparse

from bigas.github_refs import parse_github_pr
from bigas.portfolio import project_key_from_issue_key, site_urls_for_project
from bigas.resources.product.jira_automation.config import BIGAS_COMMENT_MARKER

logger = logging.getLogger(__name__)

_SKIP_DIR_PREFIXES = (
    "assets/",
    "css/",
    "js/",
    "static/",
    "src/",
    "tests/",
    "bigas/",
    "frontend/",
    "docs/",
    ".github/",
)
_SKIP_NAMES = {
    "robots.txt",
    "sitemap.xml",
    "llms.txt",
    "_redirects",
    "package.json",
    "package-lock.json",
}

_CURSOR_AGENT_RE = re.compile(
    r"https?://(?:www\.)?cursor\.com/agents/[A-Za-z0-9._-]+",
    re.I,
)


def empty_review() -> Dict[str, Any]:
    return {"pr_url": "", "pr_title": "", "items": []}


def cursor_agent_url(agent_url: str = "", agent_id: str = "") -> str:
    url = (agent_url or "").strip()
    if url:
        return url
    aid = (agent_id or "").strip()
    if aid.startswith("http"):
        return aid
    if aid:
        return f"https://cursor.com/agents/{aid}"
    return ""


def infer_agent_url(ticket: Optional[Dict[str, Any]]) -> str:
    """Prefer the stored field, then comments (stuck In Progress cards)."""
    raw = ticket or {}
    stored = cursor_agent_url(str(raw.get("agent_url") or ""), str(raw.get("agent_id") or ""))
    if stored:
        return stored
    review = raw.get("review") if isinstance(raw.get("review"), dict) else {}
    stored = cursor_agent_url(str(review.get("agent_url") or ""), str(review.get("agent_id") or ""))
    if stored:
        return stored
    for comment in reversed(list(raw.get("comments") or [])):
        if not isinstance(comment, dict):
            continue
        match = _CURSOR_AGENT_RE.search(str(comment.get("body") or ""))
        if match:
            return match.group(0)
    return ""


def attach_implement_agent(
    issue_key: str,
    *,
    agent_url: str = "",
    agent_id: str = "",
) -> Dict[str, Any]:
    """Persist the Cursor implement agent URL on the internal-board ticket."""
    from bigas.tickets.store import get_ticket_store

    key = (issue_key or "").strip().upper()
    url = cursor_agent_url(agent_url, agent_id)
    aid = (agent_id or "").strip()
    if aid.startswith("http"):
        aid = ""
    if not key or not url:
        return {}
    store = get_ticket_store()
    ticket = store.get_ticket_by_key(key)
    if not ticket:
        return {}
    from bigas.tickets.actors import parse_assignee_input

    payload: Dict[str, Any] = {"agent_url": url}
    if aid:
        payload["agent_id"] = aid
    if not ticket.get("assignee"):
        cursor = parse_assignee_input("cursor")
        if cursor:
            payload["assignee"] = cursor
    store.update_ticket(ticket["ticket_id"], **payload)
    return payload


def normalize_review(value: Any) -> Dict[str, Any]:
    raw = value if isinstance(value, dict) else {}
    items: List[Dict[str, str]] = []
    seen = set()
    for item in raw.get("items") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        kind = str(item.get("kind") or "page").strip() or "page"
        label = str(item.get("label") or url).strip() or url
        items.append({"kind": kind, "label": label, "url": url})
    return {
        "pr_url": str(raw.get("pr_url") or "").strip(),
        "pr_title": str(raw.get("pr_title") or "").strip(),
        "items": items,
    }


def merge_review(
    existing: Any,
    *,
    pr_url: str = "",
    pr_title: str = "",
    items: Optional[Sequence[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    current = normalize_review(existing)
    url = (pr_url or "").strip()
    title = (pr_title or "").strip()
    if url:
        current["pr_url"] = url
    if title:
        current["pr_title"] = title
    if items:
        current = normalize_review({**current, "items": list(current["items"]) + list(items)})
    return current


def public_page_url(path: str, *, site_base: str) -> Optional[str]:
    """Map a repo file path to a public site URL when the file is a static page."""
    rel = (path or "").replace("\\", "/").lstrip("./")
    if not rel or rel.startswith("../"):
        return None
    name = rel.rsplit("/", 1)[-1].lower()
    if name in _SKIP_NAMES:
        return None
    if any(rel.startswith(prefix) or f"/{prefix}" in f"/{rel}" for prefix in _SKIP_DIR_PREFIXES):
        if not rel.endswith(".html"):
            return None
        if rel.startswith("assets/") or "/assets/" in rel:
            return None
    if not rel.endswith(".html"):
        return None
    slug = rel[:-5]
    if slug in {"index", ""}:
        page = "/"
    elif slug.endswith("/index"):
        page = "/" + slug[: -len("index")]
    else:
        page = "/" + slug
    page = re.sub(r"/+", "/", page)
    if not page.endswith("/") and page.count("/") == 1 and page.strip("/") == "":
        page = "/"
    base = (site_base or "").rstrip("/")
    if not base:
        return None
    return f"{base}{page}" if page != "/" else f"{base}/"


def _label_from_path(path: str) -> str:
    slug = (path or "").replace("\\", "/").rsplit("/", 1)[-1]
    if slug.endswith(".html"):
        slug = slug[:-5]
    if slug in {"index", ""}:
        return "Home"
    return slug.replace("-", " ").replace("_", " ").strip() or slug


def public_page_items(
    file_paths: Iterable[str],
    *,
    project_key: Optional[str] = None,
    site_base: Optional[str] = None,
) -> List[Dict[str, str]]:
    base = (site_base or "").strip()
    if not base:
        urls = site_urls_for_project(project_key)
        base = (urls[0] if urls else "").rstrip("/")
        if base and "://" in base:
            parsed = urlparse(base)
            host = parsed.netloc
            if host and not host.startswith("www."):
                base = f"{parsed.scheme}://www.{host}"
    items: List[Dict[str, str]] = []
    seen = set()
    for path in file_paths:
        url = public_page_url(str(path), site_base=base)
        if not url or url in seen:
            continue
        seen.add(url)
        items.append({"kind": "page", "label": _label_from_path(str(path)), "url": url})
    return items


def list_pr_file_paths(pr_url: str, *, github_token: str = "") -> List[str]:
    parsed = parse_github_pr(pr_url)
    token = (github_token or os.environ.get("GITHUB_TOKEN") or "").strip()
    if not parsed or not token:
        return []
    repo, number = parsed
    owner, name = repo.split("/", 1)
    try:
        from bigas.resources.cto.pr_review.github_client import GitHubPRCommentClient

        return GitHubPRCommentClient(token=token).list_pr_files(owner, name, number)
    except Exception:
        logger.warning("Could not list files for %s", pr_url, exc_info=True)
        return []


def fetch_pr_cycle_timestamps(
    pr_url: str,
    *,
    github_token: str = "",
    pr: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Return GitHub ``created_at`` / ``merged_at`` for cycle-time stamps."""
    from bigas.tickets.cycle_time import to_iso_utc

    raw = pr if isinstance(pr, dict) else None
    if raw is None:
        parsed = parse_github_pr(pr_url)
        token = (github_token or os.environ.get("GITHUB_TOKEN") or "").strip()
        if not parsed or not token:
            return {"created_at": "", "merged_at": ""}
        repo, number = parsed
        owner, name = repo.split("/", 1)
        try:
            from bigas.resources.cto.pr_review.github_client import GitHubPRCommentClient

            raw = GitHubPRCommentClient(token=token).get_pull_request(owner, name, number)
        except Exception:
            logger.warning("Could not fetch PR timestamps for %s", pr_url, exc_info=True)
            return {"created_at": "", "merged_at": ""}
    return {
        "created_at": to_iso_utc(raw.get("created_at")),
        "merged_at": to_iso_utc(raw.get("merged_at")),
    }


def _board_owner_user_id(store: Any, ticket: Dict[str, Any]) -> Optional[str]:
    """Board owner for system ticket writes."""
    board_id = str(ticket.get("board_id") or "").strip()
    if not board_id:
        return None
    get_board = getattr(store, "get_board", None)
    if not callable(get_board):
        return None
    try:
        board = get_board(board_id) or {}
    except Exception:
        logger.debug("Could not resolve board owner for %s", board_id, exc_info=True)
        return None
    user_id = str(board.get("user_id") or "").strip()
    return user_id or None


def _save_ticket_fields(
    store: Any,
    ticket: Dict[str, Any],
    fields: Dict[str, Any],
) -> Dict[str, Any]:
    if not fields:
        return {}
    updated = store.update_ticket(
        ticket["ticket_id"],
        user_id=_board_owner_user_id(store, ticket),
        **fields,
    )
    return updated or {}


def _cycle_stamp_fields(
    ticket: Dict[str, Any],
    *,
    created: str,
    merged: str,
    force: bool = False,
) -> Dict[str, Any]:
    """Cycle-stamp writes. Unchanged timestamps are left out."""
    from datetime import datetime, timezone

    from bigas.tickets.cycle_time import cycle_stamps_look_collapsed, to_iso_utc

    existing_created = to_iso_utc(ticket.get("pr_created_at"))
    existing_merged = to_iso_utc(ticket.get("pr_merged_at"))
    # Compare the instants, not a previous verification flag.
    collapsed = bool(force) or cycle_stamps_look_collapsed(
        {"pr_created_at": existing_created, "pr_merged_at": existing_merged}
    )
    fields: Dict[str, Any] = {}
    if created and created != existing_created and (
        not existing_created or collapsed or created < existing_created
    ):
        fields["pr_created_at"] = created
    if merged and merged != existing_merged and (not existing_merged or collapsed):
        fields["pr_merged_at"] = merged

    final_created = str(fields.get("pr_created_at") or existing_created)
    final_merged = str(fields.get("pr_merged_at") or existing_merged)
    still_collapsed = cycle_stamps_look_collapsed(
        {"pr_created_at": final_created, "pr_merged_at": final_merged}
    )
    already_checked = str(ticket.get("cycle_stamps_verified_at") or "").strip()
    if force and created and merged and still_collapsed and not already_checked:
        fields["cycle_stamps_verified_at"] = datetime.now(timezone.utc).isoformat()
    return fields


def apply_pr_cycle_stamps(
    issue_key: str,
    *,
    pr_url: str = "",
    pr_created_at: str = "",
    pr_merged_at: str = "",
    github_token: str = "",
    pr: Optional[Dict[str, Any]] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """Persist In Progress→PR / In Progress→merge stamps from GitHub when possible.

    ``pr_created_at`` is when the PR opened; ``pr_merged_at`` is when it merged
    (Final approval). Prefer GitHub timestamps over wall clock so attach-at-merge
    does not collapse both into the same second.
    """
    from bigas.tickets.cycle_time import to_iso_utc
    from bigas.tickets.store import get_ticket_store

    key = (issue_key or "").strip().upper()
    if not key:
        return {}
    store = get_ticket_store()
    ticket = store.get_ticket_by_key(key)
    if not ticket:
        return {}

    stamps = fetch_pr_cycle_timestamps(
        pr_url or str((ticket.get("review") or {}).get("pr_url") or ""),
        github_token=github_token,
        pr=pr,
    )
    created = to_iso_utc(pr_created_at) or stamps.get("created_at") or ""
    merged = to_iso_utc(pr_merged_at) or stamps.get("merged_at") or ""
    fields = _cycle_stamp_fields(ticket, created=created, merged=merged, force=force)
    return _save_ticket_fields(store, ticket, fields)


def repair_collapsed_cycle_stamps_if_needed(
    ticket: Optional[Dict[str, Any]],
    *,
    github_token: str = "",
) -> Optional[Dict[str, Any]]:
    """Rewrite collapsed PR/merge stamps from the linked GitHub PR.

    Request handlers must not call this. Historical cards are repaired by
    ``scripts/repair_collapsed_cycle_stamps.py``. A GitHub check that still
    looks collapsed records ``cycle_stamps_verified_at`` so it is not fetched
    again.
    """
    from bigas.tickets.cycle_time import cycle_stamps_look_collapsed

    if not ticket or not cycle_stamps_look_collapsed(ticket):
        return ticket
    review = ticket.get("review") if isinstance(ticket.get("review"), dict) else {}
    pr_url = str(review.get("pr_url") or "").strip()
    key = str(ticket.get("key") or "").strip()
    if not pr_url or not key:
        return ticket
    updated = apply_pr_cycle_stamps(
        key,
        pr_url=pr_url,
        github_token=github_token,
        force=True,
    )
    return updated or ticket


def repair_collapsed_cycle_stamps(
    tickets: Iterable[Dict[str, Any]],
    *,
    github_token: str = "",
    limit: int = 0,
) -> Dict[str, int]:
    """Repair historical collapsed stamps outside a request.

    ``limit`` counts every attempt, including tickets that cannot be repaired,
    so the cap stops further GitHub calls.
    """
    from bigas.tickets.cycle_time import cycle_stamps_look_collapsed, to_iso_utc

    attempts = 0
    updated_count = 0
    failed = 0
    for ticket in tickets:
        if not isinstance(ticket, dict) or not cycle_stamps_look_collapsed(ticket):
            continue
        if limit and attempts >= limit:
            break
        attempts += 1
        repaired = repair_collapsed_cycle_stamps_if_needed(
            ticket,
            github_token=github_token,
        )
        changed = False
        if repaired and repaired is not ticket:
            changed = (
                to_iso_utc(repaired.get("pr_created_at"))
                != to_iso_utc(ticket.get("pr_created_at"))
                or to_iso_utc(repaired.get("pr_merged_at"))
                != to_iso_utc(ticket.get("pr_merged_at"))
                or str(repaired.get("cycle_stamps_verified_at") or "")
                != str(ticket.get("cycle_stamps_verified_at") or "")
            )
        if changed:
            updated_count += 1
        else:
            failed += 1
    return {"attempts": attempts, "updated": updated_count, "failed": failed}


def format_review_comment(review: Dict[str, Any]) -> str:
    data = normalize_review(review)
    lines = [f"{BIGAS_COMMENT_MARKER} Ready for review"]
    pr_url = data.get("pr_url") or ""
    pr_title = data.get("pr_title") or "Pull request"
    if pr_url:
        lines.append(f"PR: [{pr_title}]({pr_url})")
    items = data.get("items") or []
    if items:
        lines.append("Pages:")
        for item in items:
            lines.append(f"- [{item['label']}]({item['url']})")
    return "\n".join(lines)


def attach_review_from_pr(
    issue_key: str,
    *,
    pr_url: str,
    pr_title: str = "",
    file_paths: Optional[Sequence[str]] = None,
    project_key: Optional[str] = None,
    github_token: str = "",
    comment: bool = True,
    pr: Optional[Dict[str, Any]] = None,
    pr_created_at: str = "",
    pr_merged_at: str = "",
    force: bool = False,
) -> Dict[str, Any]:
    """Persist PR + inferred page URLs on the ticket and optionally comment."""
    from datetime import datetime, timezone

    from bigas.tickets.cycle_time import to_iso_utc
    from bigas.tickets.store import get_ticket_store

    key = (issue_key or "").strip().upper()
    url = (pr_url or "").strip()
    if not key or not url:
        return empty_review()

    store = get_ticket_store()
    ticket = store.get_ticket_by_key(key)
    if not ticket:
        return empty_review()

    paths = list(file_paths) if file_paths is not None else list_pr_file_paths(url, github_token=github_token)
    proj = (
        (project_key or "").strip().upper()
        or str(ticket.get("project_key") or "").strip().upper()
        or project_key_from_issue_key(key)
    )
    pages = public_page_items(paths, project_key=proj)
    review = merge_review(ticket.get("review"), pr_url=url, pr_title=pr_title, items=pages)
    fields: Dict[str, Any] = {"review": review}

    existing_created = to_iso_utc(ticket.get("pr_created_at"))
    existing_merged = to_iso_utc(ticket.get("pr_merged_at"))
    need_github = (
        bool(pr)
        or bool(pr_created_at)
        or bool(pr_merged_at)
        or not existing_created
        or not existing_merged
        or force
    )
    stamps = (
        fetch_pr_cycle_timestamps(url, github_token=github_token, pr=pr)
        if need_github
        else {"created_at": "", "merged_at": ""}
    )
    created = to_iso_utc(pr_created_at) or stamps.get("created_at") or ""
    merged = to_iso_utc(pr_merged_at) or stamps.get("merged_at") or ""
    # Prefer GitHub PR created_at (when the PR opened). Wall clock is last resort
    # so attach-at-merge does not invent a "PR" stamp equal to merge.
    stamp_fields = _cycle_stamp_fields(
        ticket, created=created, merged=merged, force=force
    )
    if "pr_created_at" not in stamp_fields and not existing_created:
        fields["pr_created_at"] = datetime.now(timezone.utc).isoformat()
    fields.update(stamp_fields)

    _save_ticket_fields(store, ticket, fields)
    if comment:
        store.add_comment(
            ticket["ticket_id"],
            format_review_comment(review),
            author_name="Bigas",
        )
    return review
