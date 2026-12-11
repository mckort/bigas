"""Last successful deploy SHA per project (for fast cockpit git compare).

After a Bigas-triggered deploy of the production branch finishes cleanly, we
store that SHA so Ship → Next deploy can ``compare(sha…production)`` instead
of listing GitHub Actions workflow runs on every cockpit refresh.

Staging, preview, and versioned refs are not stored. A deploy started outside
Bigas (a direct ``workflow_dispatch`` or a push to the production branch in
GitHub Actions) does not move this SHA. Cockpit freshness keeps the last
Bigas production deploy until Bigas finishes another one. Callers that read
the SHA pass the current product repo and ignore a row stored for a different
repository.
"""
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


class MemoryDeployBaselineStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: Dict[str, dict] = {}

    def get(self, project_key: str) -> Optional[dict]:
        key = (project_key or "").strip().upper()
        if not key:
            return None
        with self._lock:
            row = self._rows.get(key)
            return copy.deepcopy(row) if row else None

    def put(self, project_key: str, patch: Dict[str, Any]) -> dict:
        key = (project_key or "").strip().upper()
        if not key:
            return {}
        with self._lock:
            row = copy.deepcopy(self._rows.get(key) or {})
            row.update(patch)
            row["project_key"] = key
            row["updated_at"] = _now_iso()
            self._rows[key] = row
            return copy.deepcopy(row)


class FirestoreDeployBaselineStore:
    def __init__(self, project_id: str) -> None:
        from google.cloud import firestore

        self._db = firestore.Client(project=project_id)
        self._collection = self._db.collection("deploy_baselines")

    def get(self, project_key: str) -> Optional[dict]:
        key = (project_key or "").strip().upper()
        if not key:
            return None
        return fc.cached_firestore_read(
            "deploy_baselines",
            key,
            lambda: self._load(key),
            ttl=fc.TTL_GATEWAY_SETTINGS,
        )

    def _load(self, key: str) -> Optional[dict]:
        snap = self._collection.document(key).get()
        if not snap.exists:
            return None
        row = snap.to_dict() or {}
        row["project_key"] = key
        return row

    def put(self, project_key: str, patch: Dict[str, Any]) -> dict:
        key = (project_key or "").strip().upper()
        if not key:
            return {}
        row = dict(patch)
        row["project_key"] = key
        row["updated_at"] = _now_iso()
        self._collection.document(key).set(row, merge=True)
        fc.invalidate_firestore_cache("deploy_baselines", key)
        return self.get(key) or row


_store: Optional[Any] = None
_store_lock = threading.Lock()


def reset_deploy_baseline_store_for_tests() -> None:
    global _store
    with _store_lock:
        _store = None
    fc.reset_firestore_caches_for_tests()


def get_deploy_baseline_store():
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
            _store = MemoryDeployBaselineStore()
        else:
            try:
                _store = FirestoreDeployBaselineStore(project_id)
            except Exception:
                logger.exception(
                    "Deploy baseline Firestore store failed (project_id=%r); using memory",
                    project_id,
                )
                _store = MemoryDeployBaselineStore()
        return _store


def get_deploy_baseline_sha(project_key: str, *, repo: str = "") -> str:
    """Return the stored deploy SHA, or empty when none.

    When ``repo`` is set and the stored row names a different repository, the
    SHA is ignored. A row with no repo (older records) is still returned.
    """
    try:
        row = get_deploy_baseline_store().get(project_key)
    except Exception:
        logger.exception("Failed to read deploy baseline for %s", project_key)
        return ""
    if not isinstance(row, dict):
        return ""
    stored_repo = str(row.get("repo") or "").strip()
    wanted = (repo or "").strip()
    if wanted and stored_repo and stored_repo.lower() != wanted.lower():
        logger.warning(
            "Ignoring deploy baseline for %s: stored repo %s does not match %s",
            (project_key or "").strip().upper(),
            stored_repo,
            wanted,
        )
        return ""
    return str(row.get("sha") or "").strip()


def record_deploy_baseline(
    project_key: str,
    sha: str,
    *,
    repo: str = "",
) -> None:
    """Persist a successful deploy SHA; never raises."""
    key = (project_key or "").strip().upper()
    value = (sha or "").strip()
    if not key or not value:
        return
    try:
        get_deploy_baseline_store().put(
            key,
            {
                "sha": value,
                "repo": (repo or "").strip(),
                "recorded_at": _now_iso(),
            },
        )
    except Exception:
        logger.exception("Failed to record deploy baseline for %s", key)
        return
    try:
        from bigas.cockpit_freshness import invalidate_cache_for_project

        invalidate_cache_for_project(key)
    except Exception:
        logger.warning("Could not invalidate freshness cache for %s", key, exc_info=True)
