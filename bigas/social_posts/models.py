"""Normalize social post queue rows and schedule settings."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from bigas.providers.notifications.x import TWEET_MAX_CHARS
from bigas.social_posts.images import normalize_images

_CHANNELS = frozenset({"x"})
_STATUSES = frozenset({"scheduled", "publishing", "posted", "paused", "failed", "cancelled"})
# Kept indefinitely in the queue UI / store.
RETAINED_SOCIAL_POST_STATUSES = frozenset({"scheduled", "paused"})
# Deleted after SOCIAL_POST_TERMINAL_TTL_DAYS in that status (see service.purge_stale_posts).
TERMINAL_SOCIAL_POST_STATUSES = _STATUSES - RETAINED_SOCIAL_POST_STATUSES
SOCIAL_POST_TERMINAL_TTL_DAYS = 7
# Public aliases for MCP/API validation (same sets as normalize_post).
SOCIAL_POST_CHANNELS = _CHANNELS
SOCIAL_POST_STATUSES = _STATUSES

AI_INSTRUCTIONS_MAX_CHARS = 4000
SOURCE_URLS_MAX = 20
RECENT_POSTED_TEXTS_MAX = 100
# Schedule fields that seed/cadence-only updates must not wipe when omitted.
SCHEDULE_BRIEF_KEYS = frozenset({"ai_instructions", "source_urls", "recent_posted_texts"})
SCHEDULE_CADENCE_KEYS = frozenset(
    {"weekdays_only", "post_hour_utc", "minutes_between_posts"}
)


def _is_https_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and bool(parsed.netloc)


def _source_url_identity(url: str) -> str:
    """Dedupe key. Host is case-insensitive; path, query, and fragment are not."""
    trimmed = url.rstrip("/")
    parsed = urlparse(trimmed)
    query = f"?{parsed.query}" if parsed.query else ""
    fragment = f"#{parsed.fragment}" if parsed.fragment else ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path}{query}{fragment}"


def _source_url_entries(raw: Any) -> Optional[List[str]]:
    """Non-empty source URL entries. None when ``raw`` is not a list or string."""
    if isinstance(raw, str):
        return [part.strip() for part in raw.splitlines() if part.strip()]
    if isinstance(raw, (list, tuple)):
        return [str(item or "").strip() for item in raw if str(item or "").strip()]
    return None


def source_urls_error(raw: Any) -> Optional[str]:
    """Error when a schedule write would drop source URLs. None when acceptable.

    ``None`` (field omitted) is acceptable. Blank entries are ignored. Invalid
    ``https`` URLs and lists longer than ``SOURCE_URLS_MAX`` are rejected so the
    caller can surface them instead of saving a silently trimmed list.
    """
    if raw is None:
        return None
    entries = _source_url_entries(raw)
    if entries is None:
        return "source_urls must be a list of https URLs"
    if len(entries) > SOURCE_URLS_MAX:
        return f"source_urls accepts at most {SOURCE_URLS_MAX} URLs"
    invalid = [url for url in entries if not _is_https_url(url)]
    if not invalid:
        return None
    shown = ", ".join(invalid[:5])
    extra = len(invalid) - 5
    suffix = f" (+{extra} more)" if extra > 0 else ""
    return f"source_urls must be https URLs with a host: {shown}{suffix}"


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_source_urls(raw: Any) -> List[str]:
    """Accept a list or newline-separated string of https URLs.

    Commas are kept: a query or path may contain them. Invalid entries are
    dropped here so stored documents still load; schedule writes use
    ``source_urls_error`` and reject the payload instead.
    """
    items = _source_url_entries(raw) or []
    out: List[str] = []
    seen = set()
    for url in items:
        if not _is_https_url(url):
            continue
        key = _source_url_identity(url)
        if key in seen:
            continue
        seen.add(key)
        out.append(url)
        if len(out) >= SOURCE_URLS_MAX:
            break
    return out


def normalize_recent_posted_texts(raw: Any) -> List[Dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        if len(text) > TWEET_MAX_CHARS:
            text = text[: TWEET_MAX_CHARS - 1].rstrip() + "…"
        out.append(
            {
                "text": text,
                "posted_at": str(item.get("posted_at") or "").strip(),
                "post_id": str(item.get("post_id") or "").strip(),
            }
        )
    if len(out) > RECENT_POSTED_TEXTS_MAX:
        out = out[-RECENT_POSTED_TEXTS_MAX:]
    return out


def extend_recent_posted_texts(
    history: Any, entry: Dict[str, Any]
) -> Optional[List[Dict[str, str]]]:
    """Append one posted text. ``None`` means this ``post_id`` is already stored."""
    prior = list(history) if isinstance(history, list) else []
    pid = str((entry or {}).get("post_id") or "").strip()
    if pid and any(
        isinstance(item, dict) and str(item.get("post_id") or "").strip() == pid
        for item in prior
    ):
        return None
    return normalize_recent_posted_texts([*prior, entry if isinstance(entry, dict) else {}])


def normalize_schedule(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raw = {}
    weekdays_only = bool(raw.get("weekdays_only", True))
    try:
        hour = int(raw.get("post_hour_utc", 14))
    except (TypeError, ValueError):
        hour = 14
    hour = max(0, min(23, hour))
    try:
        gap = int(raw.get("minutes_between_posts", 0))
    except (TypeError, ValueError):
        gap = 0
    gap = max(0, min(24 * 60, gap))
    instructions = str(raw.get("ai_instructions") or "").strip()
    if len(instructions) > AI_INSTRUCTIONS_MAX_CHARS:
        instructions = instructions[:AI_INSTRUCTIONS_MAX_CHARS].rstrip()
    return {
        "weekdays_only": weekdays_only,
        "post_hour_utc": hour,
        "minutes_between_posts": gap,
        "ai_instructions": instructions,
        "source_urls": normalize_source_urls(raw.get("source_urls")),
        "recent_posted_texts": normalize_recent_posted_texts(
            raw.get("recent_posted_texts")
        ),
    }


def merge_schedule_update(existing: Dict[str, Any], updates: Any) -> Dict[str, Any]:
    """Normalize ``updates`` while preserving fields omitted from the payload.

    Brief fields (instructions, source URLs, posted history) and cadence fields
    (``weekdays_only``, ``post_hour_utc``, ``minutes_between_posts``) stay as
    stored when the update does not include them. ``post_hour_utc`` of ``0`` and
    ``weekdays_only`` of ``False`` are kept; they must not fall through to the
    normalize defaults.
    """
    raw = updates if isinstance(updates, dict) else {}
    base = existing if isinstance(existing, dict) else {}
    merged = dict(raw)
    for key in SCHEDULE_BRIEF_KEYS:
        if key not in raw:
            if key == "ai_instructions":
                merged[key] = base.get(key) or ""
            else:
                merged[key] = base.get(key) or []
    for key in SCHEDULE_CADENCE_KEYS:
        if key not in raw and key in base:
            merged[key] = base[key]
    return normalize_schedule(merged)


def schedule_doc_id(project_key: str, channel: str) -> str:
    proj = (project_key or "").strip().upper()
    ch = (channel or "x").strip().lower()
    return f"{proj}:{ch}"


def normalize_post(raw: Any, *, default_project: str = "") -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    post_id = str(raw.get("post_id") or raw.get("id") or "").strip() or str(uuid.uuid4())
    project_key = str(raw.get("project_key") or default_project or "").strip().upper()
    channel = str(raw.get("channel") or "x").strip().lower()
    if channel not in _CHANNELS:
        channel = "x"
    account = str(raw.get("account") or "").strip().lstrip("@").lower()
    text = str(raw.get("text") or "").strip()
    if not project_key or not text:
        return None
    if len(text) > TWEET_MAX_CHARS:
        text = text[: TWEET_MAX_CHARS - 1].rstrip() + "…"
    status = str(raw.get("status") or "scheduled").strip().lower()
    if status not in _STATUSES:
        status = "scheduled"
    series = str(raw.get("series") or "").strip()
    catalog_id = str(raw.get("catalog_id") or raw.get("tip_id") or "").strip()
    pillar = str(raw.get("pillar") or "").strip()
    tags = [str(t).strip().lstrip("#") for t in (raw.get("tags") or []) if str(t).strip()]
    sort_order = raw.get("sort_order")
    try:
        sort_order = int(sort_order) if sort_order is not None else 0
    except (TypeError, ValueError):
        sort_order = 0
    created_at = str(raw.get("created_at") or "").strip() or _utcnow()
    raw_updated = str(raw.get("updated_at") or "").strip()
    # Keep a missing updated_at equal to created_at. Filling it with "now" made
    # status_changed_at look fresh and hid terminal posts from the retention purge.
    updated_at = raw_updated or created_at
    posted_at = str(raw.get("posted_at") or "").strip() or None
    status_changed_at = (
        str(raw.get("status_changed_at") or "").strip()
        or posted_at
        or raw_updated
        or created_at
    )
    created_by = str(raw.get("created_by") or "").strip() or None
    row = {
        "post_id": post_id,
        "project_key": project_key,
        "channel": channel,
        "account": account,
        "text": text,
        "char_count": len(text),
        "status": status,
        "series": series,
        "catalog_id": catalog_id,
        "pillar": pillar,
        "tags": tags,
        "sort_order": sort_order,
        "images": normalize_images(raw.get("images")),
        "scheduled_at": str(raw.get("scheduled_at") or "").strip(),
        "posted_at": posted_at,
        "x_tweet_id": str(raw.get("x_tweet_id") or "").strip() or None,
        "x_url": str(raw.get("x_url") or "").strip() or None,
        "error": str(raw.get("error") or "").strip() or None,
        "created_at": created_at,
        "updated_at": updated_at,
        "status_changed_at": status_changed_at,
    }
    if created_by:
        row["created_by"] = created_by
    return row