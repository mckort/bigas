"""Resolve Firestore vs in-memory persistence from environment."""
from __future__ import annotations

import logging
import os
from typing import Callable, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


class StorageInitializationError(RuntimeError):
    """Persistence could not be opened, or the storage mode is not recognized."""


def configured_storage_mode_raw() -> str:
    """Return the configured mode, preferring ``BIGAS_STORAGE_MODE``.

    Each variable is stripped before the fallback so a whitespace-only
    ``BIGAS_STORAGE_MODE`` does not hide ``CHAT_STORAGE_MODE``.
    """
    bigas_mode = (os.environ.get("BIGAS_STORAGE_MODE") or "").strip()
    chat_mode = (os.environ.get("CHAT_STORAGE_MODE") or "").strip()
    return (bigas_mode or chat_mode).lower()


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
    """Return ``memory`` or ``firestore`` for the configured persistence target.

    An empty mode still follows ``firestore_project_id()``. Any other value is a
    configuration typo and raises ``StorageInitializationError``.
    """
    mode = configured_storage_mode_raw()
    if mode == "memory":
        return "memory"
    if mode == "firestore":
        return "firestore"
    if mode:
        raise StorageInitializationError(
            f"Unrecognized storage mode {mode!r}. "
            "Set BIGAS_STORAGE_MODE or CHAT_STORAGE_MODE to 'memory' or 'firestore'."
        )
    if firestore_project_id():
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