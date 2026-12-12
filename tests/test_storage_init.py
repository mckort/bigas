"""Storage backend initialization (BIG-308, BIG-316)."""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("CHAT_STORAGE_MODE", "memory")

from bigas.chat.db import MemoryChatStore, get_chat_store, reset_chat_store_for_tests
from bigas.storage import reset_storage_for_tests
from bigas.storage_mode import StorageInitializationError, resolved_storage_backend, use_memory_store


def test_resolved_storage_backend_memory_explicit(monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("BIGAS_STORAGE", raising=False)
    monkeypatch.delenv("BIGAS_STORAGE_MODE", raising=False)
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)
    assert resolved_storage_backend() == "memory"
    assert use_memory_store() is True


def test_resolved_storage_backend_sqlite_default(monkeypatch):
    monkeypatch.delenv("BIGAS_STORAGE", raising=False)
    monkeypatch.delenv("BIGAS_STORAGE_MODE", raising=False)
    monkeypatch.delenv("CHAT_STORAGE_MODE", raising=False)
    monkeypatch.setenv("GOOGLE_PROJECT_ID", "my-gcp-project")
    assert resolved_storage_backend() == "sqlite"


def test_resolved_storage_backend_firestore_explicit(monkeypatch):
    monkeypatch.delenv("CHAT_STORAGE_MODE", raising=False)
    monkeypatch.delenv("BIGAS_STORAGE_MODE", raising=False)
    monkeypatch.setenv("BIGAS_STORAGE", "firestore")
    assert resolved_storage_backend() == "firestore"
    assert use_memory_store() is False


def test_memory_store_initializes(monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    reset_chat_store_for_tests()
    reset_storage_for_tests()
    store = get_chat_store()
    assert isinstance(store, MemoryChatStore)


def test_whitespace_bigas_storage_mode_does_not_shadow_chat_mode(monkeypatch):
    monkeypatch.setenv("BIGAS_STORAGE_MODE", "   ")
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("GOOGLE_PROJECT_ID", "my-gcp-project")
    assert resolved_storage_backend() == "memory"
    assert use_memory_store() is True


def test_unknown_storage_mode_raises(monkeypatch):
    monkeypatch.setenv("BIGAS_STORAGE_MODE", "memroy")
    monkeypatch.delenv("CHAT_STORAGE_MODE", raising=False)
    with pytest.raises(StorageInitializationError, match="Unrecognized storage mode"):
        resolved_storage_backend()


def test_firestore_init_failure_raises(monkeypatch):
    monkeypatch.delenv("BIGAS_STORAGE_MODE", raising=False)
    monkeypatch.setenv("CHAT_STORAGE_MODE", "firestore")
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "test-project")
    reset_chat_store_for_tests()
    reset_storage_for_tests()

    def boom(_project_id: str):
        raise RuntimeError("password failed for user@domain")

    monkeypatch.setattr("bigas.chat.db.FirestoreChatStore", boom)
    with pytest.raises(StorageInitializationError):
        get_chat_store()