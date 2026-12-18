"""Persistent store for scheduled social posts and per-project cadence."""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from bigas.social_posts.models import (
    extend_recent_posted_texts,
    merge_schedule_update,
    normalize_post,
    normalize_schedule,
    schedule_doc_id,
)


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _with_status_change(current: Dict[str, Any], fields: Dict[str, Any]) -> Dict[str, Any]:
    """Stamp ``status_changed_at`` when ``status`` actually changes."""
    merged = {**fields}
    next_status = merged.get("status")
    if next_status is None:
        return merged
    prev = str(current.get("status") or "").strip().lower()
    nxt = str(next_status or "").strip().lower()
    if nxt and nxt != prev and "status_changed_at" not in merged:
        merged["status_changed_at"] = _utcnow()
    return merged


class MemorySocialPostStore:
    def __init__(self) -> None:
        self._posts: Dict[str, Dict[str, Any]] = {}
        self._schedules: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def list_posts(
        self,
        *,
        project_key: Optional[str] = None,
        channel: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        proj = (project_key or "").strip().upper()
        ch = (channel or "").strip().lower()
        st = (status or "").strip().lower()
        with self._lock:
            items = [dict(v) for v in self._posts.values()]
        if proj:
            items = [i for i in items if i.get("project_key") == proj]
        if ch:
            items = [i for i in items if i.get("channel") == ch]
        if st:
            items = [i for i in items if i.get("status") == st]
        return sorted(
            items,
            key=lambda r: (
                r.get("scheduled_at") or "",
                r.get("sort_order") or 0,
                r.get("created_at") or "",
            ),
        )

    def get_post(self, post_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._posts.get((post_id or "").strip())
            return dict(row) if row else None

    def stored_channel(self, post_id: str) -> Optional[str]:
        """Channel as stored, before ``normalize_post`` rewrites unknown values to ``x``."""
        row = self.get_post(post_id)
        if not row:
            return None
        return str(row.get("channel") or "").strip().lower()

    def put_post(self, row: Dict[str, Any]) -> Dict[str, Any]:
        norm = normalize_post(row)
        if not norm:
            raise ValueError("invalid social post")
        with self._lock:
            self._posts[norm["post_id"]] = norm
            return dict(norm)

    def patch_post(self, post_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        with self._lock:
            current = self._posts.get((post_id or "").strip())
            if not current:
                return None
            merged = {**current, **_with_status_change(current, fields)}
            norm = normalize_post(merged, default_project=current.get("project_key") or "")
            if not norm:
                return None
            self._posts[post_id] = norm
            return dict(norm)

    def delete_post(self, post_id: str) -> bool:
        key = (post_id or "").strip()
        with self._lock:
            if key not in self._posts:
                return False
            del self._posts[key]
            return True

    def claim_post(
        self,
        post_id: str,
        fields: Dict[str, Any],
        *,
        expect_status: str,
    ) -> Optional[Dict[str, Any]]:
        """Apply ``fields`` only while the row is still ``expect_status``."""
        key = (post_id or "").strip()
        expected = (expect_status or "").strip().lower()
        with self._lock:
            current = self._posts.get(key)
            if not current or str(current.get("status") or "") != expected:
                return None
            merged = {**current, **_with_status_change(current, fields)}
            norm = normalize_post(merged, default_project=current.get("project_key") or "")
            if not norm or str(norm.get("status") or "") == str(current.get("status") or ""):
                return None
            self._posts[key] = norm
            return dict(norm)

    def has_series(self, project_key: str, series: str) -> bool:
        proj = (project_key or "").strip().upper()
        name = (series or "").strip()
        with self._lock:
            for row in self._posts.values():
                if row.get("project_key") == proj and row.get("series") == name:
                    return True
        return False

    def get_schedule(self, project_key: str, channel: str) -> Dict[str, Any]:
        doc_id = schedule_doc_id(project_key, channel)
        with self._lock:
            row = self._schedules.get(doc_id)
        if row:
            return dict(row)
        return {
            "project_key": (project_key or "").strip().upper(),
            "channel": (channel or "x").strip().lower(),
            **normalize_schedule({}),
        }

    def put_schedule(self, project_key: str, channel: str, cadence: Dict[str, Any]) -> Dict[str, Any]:
        doc_id = schedule_doc_id(project_key, channel)
        with self._lock:
            existing = self._schedules.get(doc_id) or {
                "project_key": (project_key or "").strip().upper(),
                "channel": (channel or "x").strip().lower(),
                **normalize_schedule({}),
            }
            payload = {
                "project_key": (project_key or "").strip().upper(),
                "channel": (channel or "x").strip().lower(),
                **merge_schedule_update(existing, cadence),
            }
            self._schedules[doc_id] = payload
            return dict(payload)

    def append_recent_posted_text(
        self,
        project_key: str,
        channel: str,
        entry: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Append one history row under the store lock.

        Only ``recent_posted_texts`` changes. Cadence and brief fields already
        on the document are left as they were when the lock was taken.
        """
        doc_id = schedule_doc_id(project_key, channel)
        proj = (project_key or "").strip().upper()
        ch = (channel or "x").strip().lower()
        with self._lock:
            current = self._schedules.get(doc_id)
            if current:
                existing = dict(current)
            else:
                existing = {
                    "project_key": proj,
                    "channel": ch,
                    **normalize_schedule({}),
                }
            updated = extend_recent_posted_texts(existing.get("recent_posted_texts"), entry)
            if updated is None:
                return dict(current) if current else dict(existing)
            existing["project_key"] = proj
            existing["channel"] = ch
            existing["recent_posted_texts"] = updated
            self._schedules[doc_id] = existing
            return dict(existing)


class FirestoreSocialPostStore:
    """Collections ``bigas_social_posts`` and ``bigas_social_schedules``."""

    def __init__(self, project_id: str) -> None:
        from google.cloud import firestore

        client = firestore.Client(project=project_id or None)
        self._client = client
        self._posts = client.collection("bigas_social_posts")
        self._schedules = client.collection("bigas_social_schedules")

    def list_posts(
        self,
        *,
        project_key: Optional[str] = None,
        channel: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        query = self._posts
        proj = (project_key or "").strip().upper()
        ch = (channel or "").strip().lower()
        st = (status or "").strip().lower()
        if proj:
            query = query.where("project_key", "==", proj)
        if ch:
            query = query.where("channel", "==", ch)
        if st:
            query = query.where("status", "==", st)
        items = []
        for doc in query.stream():
            if not doc.exists:
                continue
            norm = normalize_post(doc.to_dict())
            if norm:
                items.append(norm)
        return sorted(
            items,
            key=lambda r: (
                r.get("scheduled_at") or "",
                r.get("sort_order") or 0,
                r.get("created_at") or "",
            ),
        )

    def get_post(self, post_id: str) -> Optional[Dict[str, Any]]:
        snap = self._posts.document((post_id or "").strip()).get()
        if not snap.exists:
            return None
        return normalize_post(snap.to_dict())

    def stored_channel(self, post_id: str) -> Optional[str]:
        """Channel as stored, before ``normalize_post`` rewrites unknown values to ``x``."""
        snap = self._posts.document((post_id or "").strip()).get()
        if not snap.exists:
            return None
        data = snap.to_dict() or {}
        return str(data.get("channel") or "").strip().lower()

    def put_post(self, row: Dict[str, Any]) -> Dict[str, Any]:
        norm = normalize_post(row)
        if not norm:
            raise ValueError("invalid social post")
        self._posts.document(norm["post_id"]).set(norm, merge=True)
        snap = self._posts.document(norm["post_id"]).get()
        return normalize_post(snap.to_dict()) or norm

    def patch_post(self, post_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        current = self.get_post(post_id)
        if not current:
            return None
        merged = {**current, **_with_status_change(current, fields)}
        return self.put_post(merged)

    def delete_post(self, post_id: str) -> bool:
        key = (post_id or "").strip()
        if not key:
            return False
        snap = self._posts.document(key).get()
        if not snap.exists:
            return False
        self._posts.document(key).delete()
        return True

    def claim_post(
        self,
        post_id: str,
        fields: Dict[str, Any],
        *,
        expect_status: str,
    ) -> Optional[Dict[str, Any]]:
        """Apply ``fields`` only while the row is still ``expect_status``."""
        from google.cloud import firestore

        key = (post_id or "").strip()
        if not key:
            return None
        expected = (expect_status or "").strip().lower()
        doc_ref = self._posts.document(key)

        @firestore.transactional
        def _claim(transaction):
            snap = doc_ref.get(transaction=transaction)
            if not snap.exists:
                return None
            current = snap.to_dict() or {}
            if str(current.get("status") or "") != expected:
                return None
            merged = {**current, **_with_status_change(current, fields)}
            norm = normalize_post(merged, default_project=current.get("project_key") or "")
            if not norm or str(norm.get("status") or "") == str(current.get("status") or ""):
                return None
            transaction.set(doc_ref, norm)
            return norm

        return _claim(self._client.transaction())

    def has_series(self, project_key: str, series: str) -> bool:
        proj = (project_key or "").strip().upper()
        name = (series or "").strip()
        for doc in self._posts.where("project_key", "==", proj).where("series", "==", name).limit(1).stream():
            if doc.exists:
                return True
        return False

    def get_schedule(self, project_key: str, channel: str) -> Dict[str, Any]:
        doc_id = schedule_doc_id(project_key, channel)
        snap = self._schedules.document(doc_id).get()
        if snap.exists:
            data = snap.to_dict() or {}
            return {
                "project_key": (project_key or "").strip().upper(),
                "channel": (channel or "x").strip().lower(),
                **normalize_schedule(data),
            }
        return {
            "project_key": (project_key or "").strip().upper(),
            "channel": (channel or "x").strip().lower(),
            **normalize_schedule({}),
        }

    def put_schedule(self, project_key: str, channel: str, cadence: Dict[str, Any]) -> Dict[str, Any]:
        from google.cloud import firestore

        doc_id = schedule_doc_id(project_key, channel)
        doc_ref = self._schedules.document(doc_id)
        proj = (project_key or "").strip().upper()
        ch = (channel or "x").strip().lower()

        @firestore.transactional
        def _put(transaction):
            snap = doc_ref.get(transaction=transaction)
            data = snap.to_dict() if snap.exists else None
            if data:
                existing = {
                    "project_key": proj,
                    "channel": ch,
                    **normalize_schedule(data),
                }
            else:
                existing = {
                    "project_key": proj,
                    "channel": ch,
                    **normalize_schedule({}),
                }
            payload = {
                "project_key": proj,
                "channel": ch,
                **merge_schedule_update(existing, cadence),
            }
            transaction.set(doc_ref, payload, merge=True)
            return payload

        return _put(self._client.transaction())

    def append_recent_posted_text(
        self,
        project_key: str,
        channel: str,
        entry: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Append one history row in a transaction, writing only that field."""
        from google.cloud import firestore

        doc_id = schedule_doc_id(project_key, channel)
        doc_ref = self._schedules.document(doc_id)
        proj = (project_key or "").strip().upper()
        ch = (channel or "x").strip().lower()

        @firestore.transactional
        def _append(transaction):
            snap = doc_ref.get(transaction=transaction)
            data = snap.to_dict() if snap.exists else {}
            if not isinstance(data, dict):
                data = {}
            normalized = extend_recent_posted_texts(data.get("recent_posted_texts"), entry)
            if normalized is None:
                return {
                    "project_key": proj,
                    "channel": ch,
                    **normalize_schedule(data),
                }
            transaction.set(doc_ref, {"recent_posted_texts": normalized}, merge=True)
            return {
                "project_key": proj,
                "channel": ch,
                **normalize_schedule({**data, "recent_posted_texts": normalized}),
            }

        return _append(self._client.transaction())


_store = None
_store_lock = threading.Lock()


def get_social_post_store():
    global _store
    with _store_lock:
        if _store is not None:
            return _store
        from bigas.storage_mode import firestore_project_id, open_firestore_store, use_memory_store

        if use_memory_store():
            _store = MemorySocialPostStore()
        else:
            project_id = firestore_project_id()
            _store = open_firestore_store("social_posts", project_id, FirestoreSocialPostStore)
        return _store


def new_post_id(catalog_id: str, series: str, project_key: str) -> str:
    base = f"{(project_key or '').upper()}-{(series or '')}-{(catalog_id or '')}"
    cleaned = "".join(c if c.isalnum() or c in "-_" else "-" for c in base.lower())
    return cleaned.strip("-") or str(uuid.uuid4())