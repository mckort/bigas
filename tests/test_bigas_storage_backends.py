"""Unit tests for bigas.storage backends (BIG-316)."""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

from bigas.storage.disk import DiskFileStore
from bigas.storage.sqlite import SQLiteDocumentStore
from bigas.storage_mode import StorageInitializationError, resolved_storage_backend
from bigas.storage import reset_storage_for_tests
from bigas.tickets import store as ticket_store_module
from bigas.tickets.store import MemoryTicketStore, get_ticket_store


def test_sqlite_document_crud_and_query(tmp_path: Path) -> None:
    store = SQLiteDocumentStore(tmp_path / "test.db")
    store.put("tickets", "t1", {"board_id": "b1", "status": "To Do", "n": 1})
    store.put("tickets", "t2", {"board_id": "b1", "status": "Done", "n": 2})
    assert store.get("tickets", "t1")["status"] == "To Do"
    rows = store.query("tickets", filters=[("board_id", "==", "b1"), ("status", "==", "Done")])
    assert len(rows) == 1
    assert store.delete("tickets", "t2") is True


def test_disk_file_store_blocks_traversal(tmp_path: Path) -> None:
    files = DiskFileStore(tmp_path / "files")
    files.write("attachments/a.txt", b"hello")
    assert files.read("attachments/a.txt") == b"hello"
    with pytest.raises(ValueError):
        files.read("../../etc/passwd")


def test_sqlite_query_in_filter_with_limit(tmp_path: Path) -> None:
    store = SQLiteDocumentStore(tmp_path / "in-limit.db")
    for i in range(5):
        store.put("items", f"x{i}", {"group": "a" if i % 2 == 0 else "b", "n": i})
    rows = store.query(
        "items",
        filters=[("group", "in", ("a",))],
        limit=2,
    )
    assert len(rows) == 2
    assert all(r["group"] == "a" for r in rows)


def test_sqlite_transaction_rolls_back(tmp_path: Path) -> None:
    store = SQLiteDocumentStore(tmp_path / "txn.db")
    store.put("c", "1", {"v": 1})
    try:
        with store.transaction():
            store.put("c", "2", {"v": 2})
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert store.get("c", "2") is None
    assert store.get("c", "1")["v"] == 1


def test_sqlite_concurrent_writes(tmp_path: Path) -> None:
    store = SQLiteDocumentStore(tmp_path / "concurrent.db")
    errors: list[str] = []

    def worker(i: int) -> None:
        try:
            for j in range(20):
                store.put("loads", f"{i}-{j}", {"i": i, "j": j})
        except Exception as exc:
            errors.append(str(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert len(store.query("loads")) >= 160


def test_resolved_storage_default_sqlite(monkeypatch) -> None:
    monkeypatch.delenv("BIGAS_STORAGE", raising=False)
    monkeypatch.delenv("BIGAS_STORAGE_MODE", raising=False)
    monkeypatch.delenv("CHAT_STORAGE_MODE", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)
    assert resolved_storage_backend() == "sqlite"


def test_firestore_mode_without_project_raises(monkeypatch) -> None:
    monkeypatch.setenv("BIGAS_STORAGE", "firestore")
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)
    reset_storage_for_tests()
    ticket_store_module._store = None
    with pytest.raises(StorageInitializationError):
        get_ticket_store()


@pytest.mark.parametrize("storage", ("memory", "sqlite"))
def test_ticket_store_roundtrip(storage: str, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("BIGAS_STORAGE", storage)
    if storage == "sqlite":
        monkeypatch.setenv("BIGAS_DATA_DIR", str(tmp_path / "data"))
    reset_storage_for_tests()
    ticket_store_module._store = None

    store = get_ticket_store()
    board = store.create_board("u1", name="Big board", project_key="BIG")
    ticket = store.create_ticket(board["board_id"], title="Persist me", user_id="u1")
    ticket_store_module._store = None
    store2 = get_ticket_store()
    loaded = store2.get_ticket(ticket["ticket_id"])
    assert loaded and loaded["title"] == "Persist me"

    direct = MemoryTicketStore()
    assert direct is not None


def test_firestore_attachment_store_skips_document_client(monkeypatch) -> None:
    from bigas.core.settings import reset_core_config_for_tests
    from bigas.tickets.attachments import (
        get_attachment_blob_store,
        reset_attachment_blob_store_for_tests,
    )

    monkeypatch.setenv("BIGAS_STORAGE", "firestore")
    monkeypatch.setenv("STORAGE_BUCKET_NAME", "attach-bucket")
    monkeypatch.delenv("BIGAS_STORAGE_MODE", raising=False)
    reset_core_config_for_tests()

    created: dict[str, str] = {}

    class _Gcs:
        def __init__(self, bucket_name: str) -> None:
            created["bucket"] = bucket_name

    monkeypatch.setattr("bigas.storage.gcs.GcsFileStore", _Gcs)

    def _boom():
        raise AssertionError("get_storage should not run")

    monkeypatch.setattr("bigas.storage.factory.get_storage", _boom)
    monkeypatch.setattr("bigas.storage.get_storage", _boom)
    reset_attachment_blob_store_for_tests()
    store = get_attachment_blob_store()
    assert created["bucket"] == "attach-bucket"
    assert store is not None
    reset_attachment_blob_store_for_tests()
    reset_core_config_for_tests()