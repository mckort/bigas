"""Pending external-publish drafts (GCS in production, in-memory for tests)."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from bigas.resources.product.x_posts.drafts import (
    DEFAULT_TTL_HOURS,
    InMemoryDraftStore,
    is_expired,
)

logger = logging.getLogger(__name__)

DRAFT_PREFIX = "external_publish_drafts/"


def draft_blob_name(draft_id: str) -> str:
    key = (draft_id or "").strip()
    if not key:
        raise ValueError("draft_id is required")
    return f"{DRAFT_PREFIX}{key}.json"


class GcsExternalDraftStore:
    def __init__(
        self,
        *,
        bucket_name: Optional[str] = None,
        bucket: Any = None,
    ) -> None:
        self._bucket = bucket
        if self._bucket is None:
            name = (bucket_name or os.environ.get("STORAGE_BUCKET_NAME") or "").strip()
            if not name:
                raise RuntimeError("STORAGE_BUCKET_NAME is required to store publish drafts")
            from google.cloud import storage as gcs

            self._bucket = gcs.Client().bucket(name)

    def save(self, draft_id: str, payload: Dict[str, Any]) -> str:
        blob_name = draft_blob_name(draft_id)
        blob = self._bucket.blob(blob_name)
        blob.upload_from_string(
            json.dumps(payload, indent=2),
            content_type="application/json",
        )
        return blob_name

    def load(self, draft_id: str) -> Optional[Dict[str, Any]]:
        blob_name = draft_blob_name(draft_id)
        blob = self._bucket.blob(blob_name)
        try:
            if not blob.exists():
                return None
            content = blob.download_as_text()
            return json.loads(content) if content else None
        except Exception:
            logger.warning("Failed to load external publish draft %s", blob_name, exc_info=True)
            return None

    def delete(self, draft_id: str) -> None:
        blob_name = draft_blob_name(draft_id)
        blob = self._bucket.blob(blob_name)
        try:
            blob.delete()
        except Exception:
            logger.warning("Failed to delete external publish draft %s", blob_name, exc_info=True)

    def cleanup_expired(
        self, *, ttl_hours: int = DEFAULT_TTL_HOURS, max_to_delete: int = 50
    ) -> int:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=max(1, int(ttl_hours)))
        deleted = 0
        try:
            blobs = list(self._bucket.list_blobs(prefix=DRAFT_PREFIX))
        except Exception:
            logger.warning("Failed to list external publish drafts", exc_info=True)
            return 0
        for blob in blobs:
            if deleted >= max_to_delete:
                break
            created = getattr(blob, "time_created", None) or getattr(blob, "updated", None)
            if created is None:
                continue
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if created > cutoff:
                continue
            try:
                blob.delete()
                deleted += 1
            except Exception:
                logger.warning(
                    "Failed to delete expired external draft %s",
                    getattr(blob, "name", ""),
                    exc_info=True,
                )
        return deleted


def default_draft_store():
    try:
        return GcsExternalDraftStore()
    except Exception:
        logger.warning("Falling back to in-memory external publish draft store")
        return InMemoryDraftStore()


__all__ = [
    "DEFAULT_TTL_HOURS",
    "DRAFT_PREFIX",
    "GcsExternalDraftStore",
    "InMemoryDraftStore",
    "default_draft_store",
    "draft_blob_name",
    "is_expired",
]
