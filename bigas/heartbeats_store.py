"""Best-effort storage for scheduled job heartbeat state (Firestore + memory fallback)."""
from __future__ import annotations

import copy
import logging
import os
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from bigas import firestore_cache as fc

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class MemoryHeartbeatsStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: Dict[str, dict] = {}

    def get(self, job_id: str) -> Optional[dict]:
        with self._lock:
            row = self._rows.get(job_id)
            return copy.deepcopy(row) if row else None

    def put(self, job_id: str, patch: Dict[str, Any]) -> None:
        with self._lock:
            row = copy.deepcopy(self._rows.get(job_id) or {})
            row.update(patch)
            row["id"] = job_id
            row["updated_at"] = _now_iso()
            self._rows[job_id] = row

    def set_enabled(self, job_id: str, enabled: bool) -> dict:
        self.put(job_id, {"enabled": bool(enabled)})
        return self.get(job_id) or {"id": job_id, "enabled": bool(enabled)}

    def is_enabled(self, job_id: str) -> bool:
        row = self.get(job_id)
        if not row:
            return True
        return bool(row.get("enabled", True))


class FirestoreHeartbeatsStore:
    def __init__(self, project_id: str) -> None:
        from google.cloud import firestore

        self._db = firestore.Client(project=project_id)
        self._collection = self._db.collection("heartbeats")

    def get(self, job_id: str) -> Optional[dict]:
        return fc.cached_firestore_read(
            "heartbeats",
            job_id,
            lambda: self._load(job_id),
            ttl=fc.TTL_GATEWAY_SETTINGS,
        )

    def _load(self, job_id: str) -> Optional[dict]:
        snap = self._collection.document(job_id).get()
        if not snap.exists:
            return None
        row = snap.to_dict() or {}
        row["id"] = job_id
        return row

    def put(self, job_id: str, patch: Dict[str, Any]) -> None:
        row = dict(patch)
        row["id"] = job_id
        row["updated_at"] = _now_iso()
        self._collection.document(job_id).set(row, merge=True)
        fc.invalidate_firestore_cache("heartbeats", job_id)

    def set_enabled(self, job_id: str, enabled: bool) -> dict:
        self.put(job_id, {"enabled": bool(enabled)})
        return self.get(job_id) or {"id": job_id, "enabled": bool(enabled)}

    def is_enabled(self, job_id: str) -> bool:
        row = self.get(job_id)
        if not row:
            return True
        return bool(row.get("enabled", True))


_store: Optional[Any] = None
_store_lock = threading.Lock()


def reset_heartbeats_store_for_tests() -> None:
    global _store
    with _store_lock:
        _store = None
    fc.reset_firestore_caches_for_tests()


def get_heartbeats_store():
    global _store
    with _store_lock:
        if _store is not None:
            return _store
        storage_mode = (os.environ.get("CHAT_STORAGE_MODE") or "").strip().lower()
        project_id = (
            os.environ.get("FIREBASE_PROJECT_ID")
            or os.environ.get("GOOGLE_PROJECT_ID")
            or os.environ.get("GOOGLE_CLOUD_PROJECT")
            or os.environ.get("GCLOUD_PROJECT")
            or ""
        ).strip()
        if storage_mode == "memory" or (storage_mode != "firestore" and not project_id):
            _store = MemoryHeartbeatsStore()
        else:
            try:
                _store = FirestoreHeartbeatsStore(project_id)
            except Exception:
                logger.exception(
                    "Heartbeats Firestore store failed (project_id=%r); using memory", project_id
                )
                _store = MemoryHeartbeatsStore()
        return _store


def record_job_run(
    job_id: str,
    status: str,
    *,
    error: Optional[str] = None,
) -> None:
    """Record a scheduled job run; never raises."""
    try:
        patch: Dict[str, Any] = {
            "type": "internal_cron",
            "last_run_at": _now_iso(),
            "last_status": status,
        }
        if error:
            patch["last_error"] = str(error)[:500]
        elif status == "success":
            patch["last_error"] = None
        get_heartbeats_store().put(job_id, patch)
    except Exception:
        logger.exception("Failed to record heartbeat for %s", job_id)


def safe_is_job_enabled(job_id: str) -> bool:
    try:
        return get_heartbeats_store().is_enabled(job_id)
    except Exception:
        logger.exception("Failed to read heartbeat enabled for %s", job_id)
        return True


def safe_set_job_enabled(job_id: str, enabled: bool) -> dict:
    try:
        return get_heartbeats_store().set_enabled(job_id, enabled)
    except Exception:
        logger.exception("Failed to set heartbeat enabled for %s", job_id)
        return {"id": job_id, "enabled": enabled}