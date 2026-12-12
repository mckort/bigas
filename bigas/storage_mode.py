"""Resolve persistence backend from environment."""
from __future__ import annotations

import logging
import os
from typing import Callable, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


class StorageInitializationError(RuntimeError):
    """Persistence could not be opened, or the storage mode is not recognized."""


def configured_storage_mode_raw() -> str:
    """Return the configured mode string (may be empty).

    Precedence: ``BIGAS_STORAGE``, then ``BIGAS_STORAGE_MODE``, then ``CHAT_STORAGE_MODE``.
    Legacy ``CHAT_STORAGE_MODE=firestore`` maps to the firestore backend.
    """
    from bigas.core.settings import get_core_config

    cfg = get_core_config()
    bigas_storage = (os.environ.get("BIGAS_STORAGE") or "").strip().lower()
    if bigas_storage:
        return bigas_storage
    bigas_mode = (cfg.bigas_storage_mode or "").strip()
    chat_mode = (cfg.chat_storage_mode or "").strip()
    return (bigas_mode or chat_mode).lower()


def firestore_project_id() -> str:
    from bigas.core.settings import get_core_config

    return get_core_config().firestore_project_id()


def resolved_storage_backend() -> str:
    """Return ``memory``, ``sqlite``, or ``firestore`` for persistence."""
    mode = configured_storage_mode_raw()
    if mode == "memory":
        return "memory"
    if mode == "sqlite":
        return "sqlite"
    if mode == "firestore":
        return "firestore"
    if mode:
        raise StorageInitializationError(
            f"Unrecognized storage mode {mode!r}. "
            "Set BIGAS_STORAGE to 'sqlite', 'memory', or 'firestore' "
            "(or use legacy BIGAS_STORAGE_MODE / CHAT_STORAGE_MODE)."
        )
    return "sqlite"


def use_memory_store() -> bool:
    return resolved_storage_backend() == "memory"


def use_firestore_store() -> bool:
    return resolved_storage_backend() == "firestore"


def use_sqlite_store() -> bool:
    return resolved_storage_backend() == "sqlite"


def open_firestore_store(label: str, project_id: str, factory: Callable[[str], T]) -> T:
    try:
        return factory(project_id)
    except Exception as exc:
        logger.exception("%s Firestore store failed (project_id=%r)", label, project_id)
        raise StorageInitializationError(
            f"Failed to initialize {label} Firestore store"
            + (f" for project {project_id!r}" if project_id else "")
            + ". Fix Firestore credentials and access, or set BIGAS_STORAGE=sqlite for local persistence."
        ) from exc