"""Unit tests for bigas.storage backends (BIG-316)."""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

import bigas.storage.sqlite as sqlite_store
from bigas.storage.disk import DiskFileStore
from bigas.storage.gcs import GcsFileStore
from bigas.storage.memory import MemoryDocumentStore
from bigas.storage.sqlite import SQLiteDocumentStore
from bigas.storage_mode import StorageInitializationError, resolved_storage_backend
from bigas.storage import reset_storage_for_tests
from bigas.tickets import store as ticket_store_module
from bigas.tickets.attachments import FileStoreAttachmentBlobStore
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


def test_disk_rejects_directory_markers(tmp_path: Path) -> None:
    files = DiskFileStore(tmp_path / "files")
    with pytest.raises(ValueError):
        files.write("attachments/", b"")
    files.write("attachments/a.txt", b"hello")
    assert files.read("attachments/a.txt") == b"hello"
    assert (tmp_path / "files" / "attachments").is_dir()
    assert not (tmp_path / "files" / "attachments").is_file()


def test_disk_list_walks_prefix_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = DiskFileStore(tmp_path / "files")
    files.write("attachments/a.txt", b"a")
    files.write("attachments/nested/b.txt", b"b")
    files.write("other/c.txt", b"c")
    walked: list[Path] = []
    original = Path.rglob

    def tracking(self: Path, pattern: str):
        walked.append(Path(self))
        return original(self, pattern)

    monkeypatch.setattr(Path, "rglob", tracking)
    assert files.list("attachments/") == [
        "attachments/a.txt",
        "attachments/nested/b.txt",
    ]
    assert files.list("attachments/n") == ["attachments/nested/b.txt"]
    assert files.list("missing/nope") == []
    attachments = (tmp_path / "files" / "attachments").resolve()
    assert walked == [attachments, attachments]

    walked.clear()
    assert files.list("att") == ["attachments/a.txt", "attachments/nested/b.txt"]
    assert walked == [files._root]


def test_gcs_list_skips_directory_markers() -> None:
    class Blob:
        def __init__(self, name: str) -> None:
            self.name = name

    class Bucket:
        def __init__(self) -> None:
            self.prefix = None

        def list_blobs(self, prefix: str = ""):
            self.prefix = prefix
            names = ["attachments/", "attachments/a.txt", "notes.txt"]
            return [Blob(name) for name in names if name.startswith(prefix)]

    store = GcsFileStore.__new__(GcsFileStore)
    bucket = Bucket()
    store._bucket = bucket
    assert store.list("attachments/") == ["attachments/a.txt"]
    assert bucket.prefix == "attachments/"


def test_gcs_write_passes_content_type() -> None:
    uploaded: dict[str, object] = {}

    class Blob:
        def upload_from_string(self, data: bytes, content_type: str | None = None) -> None:
            uploaded["data"] = data
            uploaded["content_type"] = content_type

    class Bucket:
        def blob(self, name: str) -> Blob:
            uploaded["name"] = name
            return Blob()

    store = GcsFileStore.__new__(GcsFileStore)
    store._bucket = Bucket()
    store.write("ticket_attachments/a.png", b"png", content_type="image/png")
    assert uploaded["name"] == "ticket_attachments/a.png"
    assert uploaded["content_type"] == "image/png"
    store.write("x.bin", b"x")
    assert uploaded["content_type"] == "application/octet-stream"


def test_attachment_blob_store_passes_content_type() -> None:
    class Files:
        def __init__(self) -> None:
            self.saved = None

        def write(self, path: str, data: bytes, content_type: str | None = None) -> None:
            self.saved = (path, data, content_type)

    files = Files()
    FileStoreAttachmentBlobStore(files).put("p", b"hi", "text/plain")
    assert files.saved == ("p", b"hi", "text/plain")


def test_sqlite_not_equal_includes_missing_fields(tmp_path: Path) -> None:
    sqlite_docs = SQLiteDocumentStore(tmp_path / "ne.db")
    memory_docs = MemoryDocumentStore()
    rows = [
        ("has", {"id": "has", "status": "Done"}),
        ("other", {"id": "other", "status": "To Do"}),
        ("missing", {"id": "missing", "title": "no status"}),
    ]
    for doc_id, data in rows:
        sqlite_docs.put("tickets", doc_id, data)
        memory_docs.put("tickets", doc_id, data)
    sqlite_ids = {row["id"] for row in sqlite_docs.query("tickets", filters=[("status", "!=", "Done")])}
    memory_ids = {row["id"] for row in memory_docs.query("tickets", filters=[("status", "!=", "Done")])}
    assert sqlite_ids == memory_ids == {"other", "missing"}
    present = {row["id"] for row in sqlite_docs.query("tickets", filters=[("status", "!=", None)])}
    assert present == {"has", "other"}


def test_sqlite_serializes_datetime_as_isoformat(tmp_path: Path) -> None:
    class DatetimeWithNanoseconds(datetime):
        pass

    store = SQLiteDocumentStore(tmp_path / "dt.db")
    created = DatetimeWithNanoseconds(2026, 4, 1, 12, 0, tzinfo=timezone.utc)
    store.put("tickets", "t1", {"created_at": created, "meta": {"updated_at": created}})
    loaded = store.get("tickets", "t1")
    assert loaded["created_at"] == "2026-04-01T12:00:00+00:00"
    assert loaded["meta"]["updated_at"] == "2026-04-01T12:00:00+00:00"
    assert " " not in loaded["created_at"]
    matched = store.query(
        "tickets",
        filters=[("created_at", ">=", "2026-04-01T00:00:00+00:00")],
    )
    assert len(matched) == 1
    later = store.query(
        "tickets",
        filters=[("created_at", ">=", "2026-04-02T00:00:00+00:00")],
    )
    assert later == []


def test_memory_query_sorts_nulls_last_and_mixed_types() -> None:
    store = MemoryDocumentStore()
    store.put("items", "low", {"id": "low", "n": 1})
    store.put("items", "high", {"id": "high", "n": 3})
    store.put("items", "missing", {"id": "missing"})
    assert [row["id"] for row in store.query("items", order_by="n")] == ["low", "high", "missing"]
    assert [row["id"] for row in store.query("items", order_by="n", order_desc=True)] == [
        "high",
        "low",
        "missing",
    ]
    store.put("items", "text", {"id": "text", "n": "a"})
    mixed = store.query("items", order_by="n", order_desc=True)
    assert [row["id"] for row in mixed][-1] == "missing"
    assert {row["id"] for row in mixed} == {"low", "high", "missing", "text"}


def test_worker_thread_closes_sqlite_connection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[int] = []
    real_close = sqlite_store._close_sqlite

    def tracking(conn) -> None:
        closed.append(threading.get_ident())
        real_close(conn)

    monkeypatch.setattr(sqlite_store, "_close_sqlite", tracking)
    store = SQLiteDocumentStore(tmp_path / "threads.db")
    worker_ids: list[int] = []

    def worker() -> None:
        worker_ids.append(threading.get_ident())
        store.put("loads", "t", {"v": 1})

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    assert worker_ids[0] in closed
    assert store.get("loads", "t")["v"] == 1


def test_list_tickets_loads_boards_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BIGAS_STORAGE", "sqlite")
    monkeypatch.setenv("BIGAS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("BIGAS_STORAGE_MODE", raising=False)
    monkeypatch.delenv("CHAT_STORAGE_MODE", raising=False)
    reset_storage_for_tests()
    ticket_store_module._store = None
    try:
        store = get_ticket_store()
        board = store.create_board("u1", name="Big board", project_key="BIG")
        store.create_ticket(board["board_id"], title="One", user_id="u1")
        store.create_ticket(board["board_id"], title="Two", user_id="u1")
        calls = {"n": 0}
        original = store._s.board_get

        def counting(board_id: str):
            calls["n"] += 1
            return original(board_id)

        store._s.board_get = counting
        assert len(store.list_tickets_by_project("BIG")) == 2
        assert len(store.list_tickets_by_status("To Do")) == 2
        assert store.list_project_keys() == ["BIG"]
        assert calls["n"] == 0
    finally:
        reset_storage_for_tests()
        ticket_store_module._store = None
