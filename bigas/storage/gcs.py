"""Google Cloud Storage file store adapter."""
from __future__ import annotations

import logging
from typing import List, Optional

from bigas.storage.base import FileStore

logger = logging.getLogger(__name__)


class GcsFileStore(FileStore):
    def __init__(self, bucket_name: str) -> None:
        from google.cloud import storage as gcs

        if not (bucket_name or "").strip():
            raise ValueError("GCS bucket name is required")
        self._bucket = gcs.Client().bucket(bucket_name.strip())

    def read(self, path: str) -> Optional[bytes]:
        blob = self._bucket.blob(_norm(path))
        try:
            if not blob.exists():
                return None
            return blob.download_as_bytes()
        except Exception:
            logger.warning("Failed to read GCS object %s", path, exc_info=True)
            return None

    def write(self, path: str, data: bytes, content_type: Optional[str] = None) -> None:
        blob = self._bucket.blob(_norm(path))
        mime = (content_type or "").strip() or "application/octet-stream"
        blob.upload_from_string(data, content_type=mime)

    def delete(self, path: str) -> bool:
        blob = self._bucket.blob(_norm(path))
        try:
            if not blob.exists():
                return False
            blob.delete()
            return True
        except Exception:
            logger.warning("Failed to delete GCS object %s", path, exc_info=True)
            return False

    def exists(self, path: str) -> bool:
        return self._bucket.blob(_norm(path)).exists()

    def list(self, prefix: str = "") -> List[str]:
        norm = _norm(prefix)
        names = [
            blob.name
            for blob in self._bucket.list_blobs(prefix=norm)
            if blob.name and not str(blob.name).endswith("/")
        ]
        return sorted(names)


def _norm(path: str) -> str:
    return (path or "").strip().lstrip("/").replace("\\", "/")