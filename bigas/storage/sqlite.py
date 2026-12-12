"""SQLite-backed document store."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import weakref
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, List, Optional, Sequence, Tuple

from bigas.storage.base import DocumentStore, Filter
from bigas.storage.memory import _apply_filters


class SQLiteDocumentStore(DocumentStore):
    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._init_lock = threading.Lock()
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
            self._local.txn_depth = 0
            # The sentinel is dropped when this thread's local state is cleared,
            # which closes the connection after a short-lived worker exits.
            sentinel = _ThreadSentinel()
            self._local.sentinel = sentinel
            self._local.finalizer = weakref.finalize(sentinel, _close_sqlite, conn)
        return conn

    def _txn_depth(self) -> int:
        return int(getattr(self._local, "txn_depth", 0) or 0)

    def _commit_if_top_level(self, conn: sqlite3.Connection) -> None:
        if self._txn_depth() == 0:
            conn.commit()

    def _ensure_schema(self) -> None:
        with self._init_lock:
            conn = self._connect()
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    collection TEXT NOT NULL,
                    doc_id TEXT NOT NULL,
                    data JSON NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (collection, doc_id)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_documents_collection ON documents(collection)"
            )
            self._commit_if_top_level(conn)

    def get(self, collection: str, doc_id: str) -> Optional[dict]:
        row = self._connect().execute(
            "SELECT data FROM documents WHERE collection = ? AND doc_id = ?",
            (collection, doc_id),
        ).fetchone()
        if not row:
            return None
        return json.loads(row["data"])

    def put(self, collection: str, doc_id: str, data: dict) -> None:
        now = time.time()
        payload = json.dumps(data, separators=(",", ":"), default=_json_default)
        conn = self._connect()
        conn.execute(
            """
            INSERT INTO documents (collection, doc_id, data, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(collection, doc_id) DO UPDATE SET
                data = excluded.data,
                updated_at = excluded.updated_at
            """,
            (collection, doc_id, payload, now, now),
        )
        self._commit_if_top_level(conn)

    def delete(self, collection: str, doc_id: str) -> bool:
        conn = self._connect()
        cur = conn.execute(
            "DELETE FROM documents WHERE collection = ? AND doc_id = ?",
            (collection, doc_id),
        )
        self._commit_if_top_level(conn)
        return cur.rowcount > 0

    def query(
        self,
        collection: str,
        *,
        filters: Optional[Sequence[Filter]] = None,
        order_by: Optional[str] = None,
        order_desc: bool = False,
        limit: Optional[int] = None,
    ) -> List[dict]:
        all_filters = list(filters or [])
        post_filters = [f for f in all_filters if f[1] == "in"]
        sql_filters = [f for f in all_filters if f[1] != "in"]
        sql, params = _build_sql_filters(collection, sql_filters)
        order_sql = ""
        if order_by:
            path = _json_path(order_by)
            direction = "DESC" if order_desc else "ASC"
            order_sql = f" ORDER BY json_extract(data, ?) {direction}"
            params.append(path)
        limit_sql = ""
        capped_limit = max(0, int(limit)) if limit is not None else None
        if capped_limit is not None and not post_filters:
            limit_sql = " LIMIT ?"
            params.append(capped_limit)
        rows = self._connect().execute(
            f"SELECT data FROM documents WHERE collection = ?{sql}{order_sql}{limit_sql}",
            [collection, *params],
        ).fetchall()
        docs = [json.loads(r["data"]) for r in rows]
        if post_filters:
            docs = _apply_filters(docs, post_filters)
        if capped_limit is not None and post_filters:
            docs = docs[:capped_limit]
        return docs

    def list_collections(self) -> List[str]:
        rows = self._connect().execute(
            "SELECT DISTINCT collection FROM documents ORDER BY collection"
        ).fetchall()
        return [str(r["collection"]) for r in rows]

    def iter_collection(self, collection: str) -> Iterator[Tuple[str, dict]]:
        rows = self._connect().execute(
            "SELECT doc_id, data FROM documents WHERE collection = ?",
            (collection,),
        ).fetchall()
        for row in rows:
            yield str(row["doc_id"]), json.loads(row["data"])

    @contextmanager
    def transaction(self) -> Iterator[None]:
        conn = self._connect()
        depth = self._txn_depth()
        setattr(self._local, "txn_depth", depth + 1)
        if depth == 0:
            conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            if depth == 0:
                conn.commit()
        except Exception:
            if depth == 0:
                conn.rollback()
            raise
        finally:
            setattr(self._local, "txn_depth", depth)


class _ThreadSentinel:
    """Weakref target stored in thread-local state."""


def _close_sqlite(conn: sqlite3.Connection) -> None:
    try:
        conn.close()
    except Exception:
        pass


def _json_default(value: Any) -> str:
    # Firestore DatetimeWithNanoseconds is a datetime. str() uses a space
    # ("2026-04-01 12:00:00+00:00"), which sorts before ISO-8601 "T".
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _json_path(field: str) -> str:
    parts = [p for p in (field or "").split(".") if p]
    if not parts:
        return "$"
    return "$." + ".".join(parts)


def _build_sql_filters(
    collection: str, filters: Sequence[Filter]
) -> Tuple[str, List[Any]]:
    del collection  # collection bound by caller
    clauses: List[str] = []
    params: List[Any] = []
    for field, op, value in filters:
        if op == "in":
            continue
        path = _json_path(field)
        if op == "==":
            if value is None:
                clauses.append(" AND json_extract(data, ?) IS NULL")
                params.append(path)
            else:
                clauses.append(" AND json_extract(data, ?) = ?")
                params.extend([path, value])
        elif op == "!=":
            if value is None:
                clauses.append(" AND json_extract(data, ?) IS NOT NULL")
                params.append(path)
            else:
                # `!=` is unknown when the field is missing (SQL NULL). `IS NOT`
                # keeps those rows, matching MemoryDocumentStore (`None != value`).
                clauses.append(" AND json_extract(data, ?) IS NOT ?")
                params.extend([path, value])
        elif op in ("<", "<=", ">", ">="):
            clauses.append(f" AND json_extract(data, ?) {op} ?")
            params.extend([path, value])
        else:
            raise ValueError(f"unsupported filter operator {op!r}")
    return "".join(clauses), params