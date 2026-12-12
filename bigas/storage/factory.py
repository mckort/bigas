"""Storage backend factory."""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Optional

from bigas.storage.base import StorageBackend
from bigas.storage.disk import DiskFileStore
from bigas.storage.gcs import GcsFileStore
from bigas.storage.memory import MemoryDocumentStore, MemoryFileStore
from bigas.storage.sqlite import SQLiteDocumentStore
from bigas.storage_mode import StorageInitializationError, resolved_storage_backend, firestore_project_id

logger = logging.getLogger(__name__)

_storage: Optional[StorageBackend] = None
_storage_lock = threading.Lock()


def default_data_dir() -> Path:
    raw = (os.environ.get("BIGAS_DATA_DIR") or "./data").strip() or "./data"
    path = Path(raw)
    if not path.is_absolute():
        path = Path.cwd() / path
    return path.resolve()


def reset_storage_for_tests() -> None:
    global _storage
    with _storage_lock:
        _storage = None


def get_storage() -> StorageBackend:
    global _storage
    with _storage_lock:
        if _storage is not None:
            return _storage
        _storage = _build_storage()
        return _storage


def _build_storage() -> StorageBackend:
    backend = resolved_storage_backend()
    if backend == "memory":
        return StorageBackend(
            documents=MemoryDocumentStore(),
            files=MemoryFileStore(),
            backend_name="memory",
        )
    if backend == "sqlite":
        data_dir = default_data_dir()
        data_dir.mkdir(parents=True, exist_ok=True)
        healthcheck(data_dir)
        db_path = data_dir / "bigas.db"
        files_root = data_dir / "files"
        return StorageBackend(
            documents=SQLiteDocumentStore(db_path),
            files=DiskFileStore(files_root),
            backend_name="sqlite",
        )
    if backend == "firestore":
        project_id = firestore_project_id()
        if not project_id:
            raise StorageInitializationError(
                "BIGAS_STORAGE=firestore requires FIREBASE_PROJECT_ID, GOOGLE_PROJECT_ID, "
                "or another configured GCP project id. No silent fallback."
            )
        bucket = (os.environ.get("STORAGE_BUCKET_NAME") or "").strip()
        try:
            from bigas.storage.firestore import FirestoreDocumentStore

            documents = FirestoreDocumentStore(project_id)
        except Exception as exc:
            logger.exception("Firestore document store failed (project_id=%r)", project_id)
            raise StorageInitializationError(
                "Failed to initialize Firestore document store. "
                "Fix GCP credentials and project configuration."
            ) from exc
        if not bucket:
            raise StorageInitializationError(
                "BIGAS_STORAGE=firestore requires STORAGE_BUCKET_NAME for file storage."
            )
        try:
            files: MemoryFileStore | DiskFileStore | GcsFileStore = GcsFileStore(bucket)
        except Exception as exc:
            logger.exception("GCS file store failed (bucket=%r)", bucket)
            raise StorageInitializationError(
                f"Failed to initialize GCS file store for bucket {bucket!r}."
            ) from exc
        return StorageBackend(documents=documents, files=files, backend_name="firestore")
    raise StorageInitializationError(f"Unrecognized storage backend {backend!r}")


def healthcheck(data_dir: Optional[Path] = None) -> None:
    """Verify data directory exists and is writable."""
    root = data_dir or default_data_dir()
    root.mkdir(parents=True, exist_ok=True)
    probe = root / ".write_probe"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
    except OSError as exc:
        raise StorageInitializationError(
            f"BIGAS_DATA_DIR {root} is not writable: {exc}"
        ) from exc