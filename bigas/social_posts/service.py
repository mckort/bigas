"""CRUD, seeding, summary, and publish for scheduled social posts."""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from bigas.providers.notifications.x import TWEET_MAX_CHARS, XProvider, clamp_tweet
from bigas.social_posts.accounts import account_for_project
from bigas.social_posts.catalog import load_catalog
from bigas.social_posts.images import (
    MAX_IMAGES_PER_POST,
    build_image_record,
    delete_image_bytes,
    image_blob_name,
    load_image_bytes,
    store_image_bytes,
    validate_social_image,
)
from bigas.social_posts.models import (
    SOCIAL_POST_TERMINAL_TTL_DAYS,
    TERMINAL_SOCIAL_POST_STATUSES,
    normalize_post,
    source_urls_error,
)
from bigas.social_posts.schedule import assign_series_schedule, due_posts
from bigas.social_posts.store import get_social_post_store, new_post_id
from bigas.tickets.attachments import AttachmentError

logger = logging.getLogger(__name__)

# Posted tweets cannot be edited on X. Publishing races with publish_due.
_IMAGE_LOCKED_STATUSES = frozenset({"posted", "publishing"})


class SocialPostsError(RuntimeError):
    pass


def _reject_locked_images(row: Dict[str, Any]) -> None:
    status = str(row.get("status") or "").strip().lower()
    if status in _IMAGE_LOCKED_STATUSES:
        raise SocialPostsError(f"Cannot change images while the post is {status}")


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(value: str) -> Optional[datetime]:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def require_scheduled_at(value: Any, *, empty_message: str) -> str:
    """Return a trimmed ISO-8601 timestamp or raise SocialPostsError."""
    when = str(value or "").strip()
    if not when:
        raise SocialPostsError(empty_message)
    if _parse_iso(when) is None:
        raise SocialPostsError("scheduled_at must be an ISO-8601 timestamp")
    return when


def _outside_agent_may_edit_channel(store: Any, post_id: str, existing: Dict[str, Any]) -> bool:
    """True only for channel ``x``.

    ``normalize_post`` rewrites unknown channels to ``x`` on Firestore reads, so a
    check of the normalized row would let an outside agent edit a non-X document.
    Prefer the channel stored on the document when the store can report it.
    """
    channel = str(existing.get("channel") or "").strip().lower()
    reader = getattr(store, "stored_channel", None)
    if callable(reader):
        stored = reader(post_id)
        if isinstance(stored, str) and stored.strip():
            channel = stored.strip().lower()
    return channel == "x"


class SocialPostsService:
    def __init__(self, *, store=None, x_provider: Optional[XProvider] = None) -> None:
        self._store = store if store is not None else get_social_post_store()
        self._x = x_provider if x_provider is not None else XProvider()

    def _x_configured(self) -> bool:
        accounts = getattr(self._x, "configured_accounts", None)
        if callable(accounts):
            try:
                if accounts():
                    return True
            except Exception:
                pass
        return XProvider.is_configured()

    def purge_stale_posts(self, *, now: Optional[datetime] = None) -> Dict[str, Any]:
        """Delete terminal-status posts older than the retention window.

        Keeps ``scheduled`` and ``paused`` forever. Removes ``posted``, ``failed``,
        ``cancelled``, and ``publishing`` once ``status_changed_at`` is older than
        ``SOCIAL_POST_TERMINAL_TTL_DAYS``. ``normalize_post`` always fills that
        field (from ``posted_at``, a stored ``updated_at``, or ``created_at``).

        Call this from a worker (non-dry-run ``publish_due``), not from reads.
        """
        cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=SOCIAL_POST_TERMINAL_TTL_DAYS)
        deleted: List[str] = []
        for row in self._store.list_posts():
            status = str(row.get("status") or "").strip().lower()
            if status not in TERMINAL_SOCIAL_POST_STATUSES:
                continue
            anchor = _parse_iso(str(row.get("status_changed_at") or ""))
            if anchor is None:
                continue
            if anchor.tzinfo is None:
                anchor = anchor.replace(tzinfo=timezone.utc)
            if anchor > cutoff:
                continue
            post_id = str(row.get("post_id") or "").strip()
            if not post_id:
                continue
            if self._store.delete_post(post_id):
                deleted.append(post_id)
        if deleted:
            logger.info("Purged %s stale social posts", len(deleted))
        return {"deleted": deleted, "count": len(deleted)}

    def list_posts(
        self,
        *,
        project_key: Optional[str] = None,
        channel: Optional[str] = None,
        status: Optional[str] = None,
        ensure_catalog: bool = False,
    ) -> List[Dict[str, Any]]:
        rows = self._store.list_posts(project_key=project_key, channel=channel, status=status)
        if ensure_catalog and not rows:
            catalog = load_catalog("ai-team-tips")
            catalog_key = str((catalog or {}).get("project_key") or "").strip().upper()
            queried = (project_key or "").strip().upper()
            if catalog and (not queried or queried == catalog_key):
                try:
                    self.seed_series("ai-team-tips")
                except SocialPostsError:
                    logger.debug("Default social catalog seed skipped", exc_info=True)
                else:
                    rows = self._store.list_posts(
                        project_key=project_key, channel=channel, status=status
                    )
        return rows

    def get_post(self, post_id: str) -> Dict[str, Any]:
        row = self._store.get_post(post_id)
        if not row:
            raise SocialPostsError("Post not found")
        return row

    def create_post(
        self,
        *,
        project_key: str,
        text: str,
        scheduled_at: str,
        channel: str = "x",
        status: str = "scheduled",
        created_by: Optional[str] = None,
        account: Optional[str] = None,
    ) -> Dict[str, Any]:
        body = str(text or "").strip()
        if not body:
            raise SocialPostsError("text is required")
        if len(body) > TWEET_MAX_CHARS:
            raise SocialPostsError(f"text must be at most {TWEET_MAX_CHARS} characters for X")
        when = require_scheduled_at(scheduled_at, empty_message="scheduled_at is required")
        pk = str(project_key or "").strip().upper()
        if not pk:
            raise SocialPostsError("project_key is required")
        st = str(status or "scheduled").strip().lower()
        if st not in {"scheduled", "paused"}:
            raise SocialPostsError("status must be scheduled or paused")
        acct = (account or account_for_project(pk) or "").strip().lstrip("@").lower()
        stamp = int(datetime.now(timezone.utc).timestamp())
        row = normalize_post(
            {
                "post_id": new_post_id(f"agent-{stamp}-{uuid.uuid4().hex}", "adhoc", pk),
                "project_key": pk,
                "channel": channel or "x",
                "account": acct,
                "text": body,
                "status": st,
                "scheduled_at": when,
                "series": "",
                "created_by": created_by,
            },
            default_project=pk,
        )
        if not row:
            raise SocialPostsError("Could not create post")
        self._store.put_post(row)
        return row

    def update_post(self, post_id: str, fields: Dict[str, Any]) -> Dict[str, Any]:
        allowed = {
            k: v
            for k, v in fields.items()
            if k
            in {
                "text",
                "status",
                "scheduled_at",
                "account",
                "tags",
                "pillar",
                "sort_order",
            }
        }
        if "text" in allowed:
            allowed["char_count"] = len(str(allowed["text"] or ""))
        allowed["updated_at"] = _utcnow()
        row = self._store.patch_post(post_id, allowed)
        if not row:
            raise SocialPostsError("Post not found")
        return row

    def update_post_for_outside_agent(self, post_id: str, fields: Dict[str, Any]) -> Dict[str, Any]:
        from bigas.social_posts.gateway_auth import (
            OUTSIDE_AGENT_EDITABLE_STATUSES,
            OUTSIDE_AGENT_SETTABLE_STATUSES,
            validate_outside_status,
            validate_text_length,
        )

        existing = self.get_post(post_id)
        if not _outside_agent_may_edit_channel(self._store, post_id, existing):
            raise SocialPostsError("Outside agents may only edit x posts")
        status_now = str(existing.get("status") or "").strip().lower()
        if status_now not in OUTSIDE_AGENT_EDITABLE_STATUSES:
            raise SocialPostsError(
                f"Cannot edit post in status '{status_now}'; only scheduled or paused posts are editable"
            )
        allowed_fields: Dict[str, Any] = {}
        if "text" in fields:
            body = str(fields.get("text") or "").strip()
            err = validate_text_length(body)
            if err:
                raise SocialPostsError(err)
            allowed_fields["text"] = body
        if "scheduled_at" in fields:
            allowed_fields["scheduled_at"] = require_scheduled_at(
                fields.get("scheduled_at"),
                empty_message="scheduled_at must be a non-empty ISO timestamp",
            )
        if "status" in fields:
            err = validate_outside_status(str(fields.get("status") or ""), required=True)
            if err:
                raise SocialPostsError(err)
            st = str(fields["status"]).strip().lower()
            if st not in OUTSIDE_AGENT_SETTABLE_STATUSES:
                raise SocialPostsError(
                    "Outside agents may only set status to scheduled, paused, or cancelled"
                )
            allowed_fields["status"] = st
        if not allowed_fields:
            raise SocialPostsError(
                "Provide at least one of: text, status, scheduled_at"
            )
        return self.update_post(post_id, allowed_fields)

    def add_image(
        self,
        post_id: str,
        *,
        filename: str,
        content_type: Optional[str],
        data: bytes,
        uploaded_by: Optional[str] = None,
        alt_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        row = self.get_post(post_id)
        _reject_locked_images(row)
        images = list(row.get("images") or [])
        try:
            safe_name, mime = validate_social_image(
                filename=filename,
                content_type=content_type,
                size_bytes=len(data or b""),
                existing_count=len(images),
                existing_images=images,
            )
        except AttachmentError as exc:
            raise SocialPostsError(str(exc)) from exc
        record = build_image_record(
            filename=safe_name,
            content_type=mime,
            size_bytes=len(data or b""),
            storage_path="",
            uploaded_by=uploaded_by,
            alt_text=alt_text,
        )
        path = image_blob_name(post_id, record["id"], safe_name)
        record["storage_path"] = path
        store_image_bytes(path, data or b"", mime)
        images.append(record)
        try:
            updated = self._store.patch_post(
                post_id,
                {"images": images[:MAX_IMAGES_PER_POST], "updated_at": _utcnow()},
            )
        except Exception:
            try:
                delete_image_bytes(path)
            except Exception:
                logger.exception("Could not delete orphaned social image blob %s", path)
            raise
        if not updated:
            delete_image_bytes(path)
            raise SocialPostsError("Post not found")
        return record

    def delete_image(self, post_id: str, image_id: str) -> Dict[str, Any]:
        row = self.get_post(post_id)
        _reject_locked_images(row)
        image_id = (image_id or "").strip()
        images = list(row.get("images") or [])
        match = next((item for item in images if item.get("id") == image_id), None)
        if not match:
            raise SocialPostsError("Image not found")
        remaining = [item for item in images if item.get("id") != image_id]
        updated = self._store.patch_post(
            post_id,
            {"images": remaining, "updated_at": _utcnow()},
        )
        if not updated:
            raise SocialPostsError("Post not found")
        path = str(match.get("storage_path") or "").strip()
        if path:
            delete_image_bytes(path)
        return match

    def get_image_bytes(self, post_id: str, image_id: str) -> Tuple[Dict[str, Any], bytes]:
        row = self.get_post(post_id)
        image_id = (image_id or "").strip()
        match = next(
            (item for item in (row.get("images") or []) if item.get("id") == image_id),
            None,
        )
        if not match:
            raise SocialPostsError("Image not found")
        path = str(match.get("storage_path") or "").strip()
        data = load_image_bytes(path) if path else None
        if data is None:
            raise SocialPostsError("Image not found")
        return match, data

    def _media_ids_for_post(self, account: str, images: List[Dict[str, Any]]) -> List[str]:
        media_ids: List[str] = []
        for item in (images or [])[:MAX_IMAGES_PER_POST]:
            path = str(item.get("storage_path") or "").strip()
            data = load_image_bytes(path) if path else None
            if not data:
                raise SocialPostsError(
                    f"Missing image bytes for {item.get('filename') or item.get('id')}"
                )
            media_ids.append(
                self._x.upload_media(
                    account,
                    data,
                    filename=str(item.get("filename") or "image.jpg"),
                    content_type=str(item.get("content_type") or ""),
                    alt_text=str(item.get("alt_text") or ""),
                )
            )
        return media_ids

    def get_schedule(self, project_key: str, channel: str = "x") -> Dict[str, Any]:
        stored = self._store.get_schedule(project_key, channel)
        account = account_for_project(project_key) or ""
        return {**stored, "account": account}

    def update_schedule(
        self,
        project_key: str,
        channel: str,
        cadence: Dict[str, Any],
    ) -> Dict[str, Any]:
        if isinstance(cadence, dict) and "source_urls" in cadence:
            err = source_urls_error(cadence.get("source_urls"))
            if err:
                raise SocialPostsError(err)
        row = self._store.put_schedule(project_key, channel, cadence)
        account = account_for_project(project_key) or ""
        return {**row, "account": account}

    def append_recent_posted_text(
        self,
        project_key: str,
        *,
        text: str,
        post_id: str,
        posted_at: str,
        channel: str = "x",
    ) -> None:
        """Record a successfully posted body for agent dedup (survives row TTL).

        The store appends inside its lock or transaction and writes only
        ``recent_posted_texts``, so a concurrent cadence edit is not overwritten.
        """
        body = clamp_tweet(str(text or "").strip())
        if not body or not (project_key or "").strip():
            return
        self._store.append_recent_posted_text(
            project_key,
            channel,
            {
                "text": body,
                "posted_at": str(posted_at or "").strip() or _utcnow(),
                "post_id": str(post_id or "").strip(),
            },
        )

    def posting_brief(
        self,
        project_key: str,
        *,
        channel: str = "x",
        limit: int = 30,
    ) -> Dict[str, Any]:
        """AI context: instructions, source URLs, and recent texts for a project."""
        key = (project_key or "").strip().upper()
        if not key:
            raise SocialPostsError("project_key is required")
        ch = (channel or "x").strip().lower() or "x"
        try:
            cap = int(limit)
        except (TypeError, ValueError):
            cap = 30
        cap = max(1, min(100, cap))
        schedule = self.get_schedule(key, ch)
        queue_statuses = ("scheduled", "paused", "posted")
        queue_rows: List[Dict[str, Any]] = []
        for status in queue_statuses:
            queue_rows.extend(
                self._store.list_posts(project_key=key, channel=ch, status=status)
            )

        def _norm(text: str) -> str:
            return " ".join((text or "").split()).casefold()

        def _row_sort_key(row: Dict[str, Any]) -> str:
            return (
                str(row.get("posted_at") or "")
                or str(row.get("status_changed_at") or "")
                or str(row.get("scheduled_at") or "")
                or str(row.get("updated_at") or "")
            )

        recent: List[Dict[str, Any]] = []
        seen = set()

        def _take(row: Dict[str, Any], *, source: str) -> None:
            text = str(row.get("text") or "").strip()
            if not text:
                return
            norm = _norm(text)
            if norm in seen:
                return
            seen.add(norm)
            recent.append(
                {
                    "text": text,
                    "status": str(row.get("status") or "").strip() or None,
                    "posted_at": str(row.get("posted_at") or "").strip() or None,
                    "scheduled_at": str(row.get("scheduled_at") or "").strip() or None,
                    "post_id": str(row.get("post_id") or "").strip() or None,
                    "source": source,
                }
            )

        # Upcoming queue rows first so a long posted history cannot crowd them out.
        queued_rows: List[Dict[str, Any]] = []
        posted_rows: List[Dict[str, Any]] = []
        for row in queue_rows:
            status = str(row.get("status") or "").strip().lower()
            if status in {"scheduled", "paused"}:
                queued_rows.append(row)
            elif status == "posted":
                posted_rows.append(row)
        for row in sorted(queued_rows, key=_row_sort_key, reverse=True):
            _take(row, source="queue")
        for item in reversed(list(schedule.get("recent_posted_texts") or [])):
            if not isinstance(item, dict):
                continue
            _take(
                {
                    "text": item.get("text"),
                    "status": "posted",
                    "posted_at": item.get("posted_at"),
                    "scheduled_at": "",
                    "post_id": item.get("post_id"),
                },
                source="history",
            )
        for row in sorted(posted_rows, key=_row_sort_key, reverse=True):
            _take(row, source="queue")
        recent = recent[:cap]
        source_urls = list(schedule.get("source_urls") or [])
        instructions = str(schedule.get("ai_instructions") or "").strip()
        raw_hour = schedule.get("post_hour_utc")
        if raw_hour is None:
            post_hour = 14
        else:
            try:
                post_hour = int(raw_hour)
            except (TypeError, ValueError):
                post_hour = 14
        post_hour = max(0, min(23, post_hour))
        return {
            "ok": True,
            "project_key": key,
            "channel": ch,
            "account": schedule.get("account") or account_for_project(key) or "",
            "ai_instructions": instructions,
            "source_urls": source_urls,
            "cadence": {
                "weekdays_only": bool(schedule.get("weekdays_only", True)),
                "post_hour_utc": post_hour,
                "minutes_between_posts": int(schedule.get("minutes_between_posts") or 0),
            },
            "recent_texts": recent,
            "guidance": (
                "Follow ai_instructions. Treat source_urls as hub/entry pages "
                "(home, case index, advice index)—not an exhaustive list. Fetch "
                "each listed URL, then follow same-host links to individual "
                "articles or cases as needed (you do not need every case URL "
                "pre-listed). Also fetch any URLs named in ai_instructions. Do "
                "not repeat any recent_texts verbatim. Then call "
                "create_social_post (or schedule_social_post) to queue. For "
                "scheduled_at, the calendar date is enough: an external weekday "
                "cron posts due rows at the "
                f"project post hour (UTC {post_hour}); "
                "use that day's date (midnight UTC or the post hour)."
            ),
        }

    def seed_series(self, series: str, *, force: bool = False) -> Dict[str, Any]:
        catalog = load_catalog(series)
        if not catalog:
            raise SocialPostsError(f"Unknown catalog series '{series}'")
        project_key = str(catalog.get("project_key") or "").strip().upper()
        channel = str(catalog.get("channel") or "x").strip().lower()
        account = str(catalog.get("account") or account_for_project(project_key) or "").strip().lower()
        if not project_key:
            raise SocialPostsError("Catalog missing project_key")
        if self._store.has_series(project_key, series) and not force:
            return {
                "ok": True,
                "seeded": 0,
                "skipped": True,
                "reason": "Series already loaded",
                "series": series,
                "project_key": project_key,
            }
        # Omitted brief and cadence fields stay on the stored schedule.
        cadence = catalog.get("cadence") or {}
        saved = self._store.put_schedule(project_key, channel, cadence)
        posts_raw = catalog.get("posts") or []
        if not isinstance(posts_raw, list):
            raise SocialPostsError("Catalog posts must be a list")
        times = assign_series_schedule(len(posts_raw), cadence=saved)
        created = 0
        for idx, item in enumerate(posts_raw):
            if not isinstance(item, dict):
                continue
            catalog_id = str(item.get("id") or f"item-{idx + 1}").strip()
            post_id = new_post_id(catalog_id, series, project_key)
            if self._store.get_post(post_id) and not force:
                continue
            row = normalize_post(
                {
                    "post_id": post_id,
                    "project_key": project_key,
                    "channel": channel,
                    "account": account,
                    "text": item.get("text") or "",
                    "status": "scheduled",
                    "series": series,
                    "catalog_id": catalog_id,
                    "pillar": item.get("pillar") or "",
                    "tags": item.get("tags") or [],
                    "sort_order": idx + 1,
                    "scheduled_at": times[idx] if idx < len(times) else "",
                },
                default_project=project_key,
            )
            if not row:
                continue
            self._store.put_post(row)
            created += 1
        return {
            "ok": True,
            "seeded": created,
            "skipped": False,
            "series": series,
            "project_key": project_key,
            "channel": channel,
            "account": account,
        }

    def summary(self) -> Dict[str, Any]:
        rows = self._store.list_posts()
        by_project: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            proj = row.get("project_key") or ""
            ch = row.get("channel") or "x"
            key = f"{proj}:{ch}"
            bucket = by_project.setdefault(
                key,
                {
                    "project_key": proj,
                    "channel": ch,
                    "account": row.get("account") or account_for_project(proj) or "",
                    "scheduled_count": 0,
                    "posted_count": 0,
                    "paused_count": 0,
                    "failed_count": 0,
                    "next_post_at": "",
                    "next_preview": "",
                },
            )
            status = row.get("status") or ""
            if status == "scheduled":
                bucket["scheduled_count"] += 1
                when = str(row.get("scheduled_at") or "")
                if when and (not bucket["next_post_at"] or when < bucket["next_post_at"]):
                    bucket["next_post_at"] = when
                    text = str(row.get("text") or "").replace("\n", " ")
                    bucket["next_preview"] = text[:96] + ("…" if len(text) > 96 else "")
            elif status == "posted":
                bucket["posted_count"] += 1
            elif status == "paused":
                bucket["paused_count"] += 1
            elif status == "failed":
                bucket["failed_count"] += 1
        projects = sorted(by_project.values(), key=lambda p: p.get("project_key") or "")
        return {
            "configured": bool(projects),
            "projects": projects,
            "x_configured": XProvider.is_configured(),
        }

    def publish_due(
        self,
        *,
        project_key: Optional[str] = None,
        limit: int = 5,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        purged = self.purge_stale_posts() if not dry_run else {"deleted": [], "count": 0}
        rows = self._store.list_posts(project_key=project_key, status="scheduled")
        candidates = due_posts(rows)[: max(1, min(limit, 20))]
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "purged": purged.get("count", 0),
                "due": [
                    {
                        "post_id": r.get("post_id"),
                        "project_key": r.get("project_key"),
                        "scheduled_at": r.get("scheduled_at"),
                    }
                    for r in candidates
                ],
            }
        if not self._x_configured():
            return {"ok": False, "error": "X credentials not configured", "posted": [], "failed": []}
        posted: List[Dict[str, Any]] = []
        failed: List[Dict[str, Any]] = []
        for row in candidates:
            post_id = str(row.get("post_id") or "")
            try:
                claimed = self._store.claim_post(
                    post_id,
                    {"status": "publishing", "updated_at": _utcnow()},
                    expect_status="scheduled",
                )
            except Exception:
                logger.error("Could not claim scheduled social post %s", post_id, exc_info=True)
                failed.append({"post_id": post_id, "error": "Could not claim post"})
                continue
            if not claimed:
                continue
            account = str(
                claimed.get("account") or account_for_project(claimed.get("project_key") or "") or ""
            )
            text = clamp_tweet(str(claimed.get("text") or ""))
            if not text or not account:
                self._store.patch_post(
                    post_id,
                    {
                        "status": "failed",
                        "error": "Missing text or X account",
                        "updated_at": _utcnow(),
                    },
                )
                failed.append({"post_id": post_id, "error": "Missing text or X account"})
                continue
            try:
                media_ids = self._media_ids_for_post(account, list(claimed.get("images") or []))
                ids = self._x.post_thread(account, [text], media_ids=media_ids or None)
            except Exception as exc:
                logger.error("Scheduled social post failed for %s", post_id, exc_info=True)
                self._store.patch_post(
                    post_id,
                    {
                        "status": "failed",
                        "error": str(exc)[:500],
                        "updated_at": _utcnow(),
                    },
                )
                failed.append({"post_id": post_id, "error": str(exc)})
                continue
            tweet_id = ids[0] if ids else ""
            url = f"https://x.com/{account}/status/{tweet_id}" if tweet_id else ""
            posted_at = _utcnow()
            updated = self._store.patch_post(
                post_id,
                {
                    "status": "posted",
                    "posted_at": posted_at,
                    "x_tweet_id": tweet_id,
                    "x_url": url,
                    "error": None,
                    "updated_at": posted_at,
                },
            )
            proj = str(
                (updated.get("project_key") if updated else None)
                or claimed.get("project_key")
                or row.get("project_key")
                or ""
            )
            ch = str(
                (updated.get("channel") if updated else None)
                or claimed.get("channel")
                or row.get("channel")
                or "x"
            )
            try:
                self.append_recent_posted_text(
                    proj,
                    text=text,
                    post_id=post_id,
                    posted_at=posted_at,
                    channel=ch,
                )
            except Exception:
                logger.warning(
                    "Could not append recent_posted_texts for %s",
                    post_id,
                    exc_info=True,
                )
            posted.append(
                {
                    "post_id": post_id,
                    "account": account,
                    "tweet_id": tweet_id,
                    "url": url,
                    "project_key": proj,
                }
            )
        return {
            "ok": not failed or bool(posted),
            "posted": posted,
            "failed": failed,
            "purged": purged.get("count", 0),
        }