"""Resolve Firestore vs in-memory persistence from environment."""
from __future__ import annotations

import logging
import os
from typing import Callable, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


class StorageInitializationError(RuntimeError):
    """Firestore was required by configuration but the store could not be opened."""


def configured_storage_mode_raw() -> str:
    return (
        (os.environ.get("BIGAS_STORAGE_MODE") or os.environ.get("CHAT_STORAGE_MODE") or "")
        .strip()
        .lower()
    )


def firestore_project_id() -> str:
    return (
        os.environ.get("FIREBASE_PROJECT_ID")
        or os.environ.get("GOOGLE_PROJECT_ID")
        or os.environ.get("GOOGLE_CLOUD_PROJECT")
        or os.environ.get("GCLOUD_PROJECT")
        or os.environ.get("GCP_PROJECT")
        or ""
    ).strip()


def resolved_storage_backend() -> str:
    """Return ``memory`` or ``firestore`` for the configured persistence target."""
    mode = configured_storage_mode_raw()
    project_id = firestore_project_id()
    if mode == "memory":
        return "memory"
    if mode == "firestore":
        return "firestore"
    if project_id:
        return "firestore"
    return "memory"


def use_memory_store() -> bool:
    return resolved_storage_backend() == "memory"


def open_firestore_store(label: str, project_id: str, factory: Callable[[str], T]) -> T:
    try:
        return factory(project_id)
    except Exception as exc:
        logger.exception("%s Firestore store failed (project_id=%r)", label, project_id)
        raise StorageInitializationError(
            f"Failed to initialize {label} Firestore store"
            + (f" for project {project_id!r}" if project_id else "")
            + ". Fix Firestore credentials and access, or set CHAT_STORAGE_MODE=memory for "
            "ephemeral local use."
        ) from exc