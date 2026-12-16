"""Normalize social post queue rows and schedule settings."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from bigas.providers.notifications.x import TWEET_MAX_CHARS
from bigas.social_posts.images import normalize_images

_CHANNELS = frozenset({"x"})
_STATUSES = frozenset({"scheduled", "publishing", "posted", "paused", "failed", "cancelled"})
# Kept indefinitely in the queue UI / store.
RETAINED_SOCIAL_POST_STATUSES = frozenset({"scheduled", "paused"})
# Deleted after SOCIAL_POST_TERMINAL_TTL_DAYS in that status (see service.purge_stale_posts).
TERMINAL_SOCIAL_POST_STATUSES = _STATUSES - RETAINED_SOCIAL_POST_STATUSES
SOCIAL_POST_TERMINAL_TTL_DAYS = 7
# Public alias for MCP/API validation (same set as normalize_post).
SOCIAL_POST_STATUSES = _STATUSES


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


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
    return {
        "weekdays_only": weekdays_only,
        "post_hour_utc": hour,
        "minutes_between_posts": gap,
    }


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