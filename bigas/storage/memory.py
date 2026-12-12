"""In-memory document and file stores for tests."""
from __future__ import annotations

import copy
import threading
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from bigas.storage.base import DocumentStore, FileStore, Filter


class MemoryDocumentStore(DocumentStore):
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._docs: Dict[str, Dict[str, dict]] = {}

    def get(self, collection: str, doc_id: str) -> Optional[dict]:
        with self._lock:
            doc = self._docs.get(collection, {}).get(doc_id)
            return copy.deepcopy(doc) if doc else None

    def put(self, collection: str, doc_id: str, data: dict) -> None:
        with self._lock:
            self._docs.setdefault(collection, {})[doc_id] = copy.deepcopy(data)

    def delete(self, collection: str, doc_id: str) -> bool:
        with self._lock:
            bucket = self._docs.get(collection)
            if not bucket or doc_id not in bucket:
                return False
            del bucket[doc_id]
            return True

    def query(
        self,
        collection: str,
        *,
        filters: Optional[Sequence[Filter]] = None,
        order_by: Optional[str] = None,
        order_desc: bool = False,
        limit: Optional[int] = None,
    ) -> List[dict]:
        with self._lock:
            rows = [copy.deepcopy(d) for d in self._docs.get(collection, {}).values()]
        rows = _apply_filters(rows, filters)
        if order_by:
            rows = _sort_rows(rows, order_by, order_desc=order_desc)
        if limit is not None:
            rows = rows[: max(0, int(limit))]
        return rows

    def list_collections(self) -> List[str]:
        with self._lock:
            return sorted(self._docs.keys())

    def iter_collection(self, collection: str) -> Iterator[Tuple[str, dict]]:
        with self._lock:
            items = list((doc_id, copy.deepcopy(data)) for doc_id, data in self._docs.get(collection, {}).items())
        yield from items

    def clear(self) -> None:
        with self._lock:
            self._docs.clear()


class MemoryFileStore(FileStore):
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._files: Dict[str, bytes] = {}

    def read(self, path: str) -> Optional[bytes]:
        key = _norm_path(path)
        with self._lock:
            data = self._files.get(key)
            return bytes(data) if data is not None else None

    def write(self, path: str, data: bytes, content_type: Optional[str] = None) -> None:
        del content_type
        key = _norm_path(path)
        with self._lock:
            self._files[key] = bytes(data)

    def delete(self, path: str) -> bool:
        key = _norm_path(path)
        with self._lock:
            return self._files.pop(key, None) is not None

    def exists(self, path: str) -> bool:
        key = _norm_path(path)
        with self._lock:
            return key in self._files

    def list(self, prefix: str = "") -> List[str]:
        norm = _norm_path(prefix)
        with self._lock:
            keys = sorted(self._files.keys())
        if not norm:
            return keys
        return [k for k in keys if k.startswith(norm)]

    def clear(self) -> None:
        with self._lock:
            self._files.clear()


def _norm_path(path: str) -> str:
    return (path or "").strip().lstrip("/").replace("\\", "/")


def _field_value(doc: dict, path: str) -> Any:
    parts = (path or "").split(".")
    cur: Any = doc
    for part in parts:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _order_key(value: Any) -> tuple:
    """Comparable key for mixed field types. Homogeneous values use natural order."""
    if isinstance(value, (int, float)):
        return (0, value)
    if isinstance(value, str):
        return (1, value)
    return (2, str(value))


def _sort_rows(rows: List[dict], order_by: str, *, order_desc: bool) -> List[dict]:
    """Sort with missing values last in both directions.

    Reversing ``(is None, value)`` puts nulls first and raises TypeError when
    a field mixes types (for example a number and a string).
    """
    keyed = [(_field_value(row, order_by), row) for row in rows]
    present = [(value, row) for value, row in keyed if value is not None]
    missing = [row for value, row in keyed if value is None]

    def _natural(pair: tuple) -> Any:
        return pair[0]

    try:
        present.sort(key=_natural, reverse=order_desc)
    except TypeError:
        present.sort(key=lambda pair: _order_key(pair[0]), reverse=order_desc)
    return [row for _value, row in present] + missing


def _apply_filters(rows: List[dict], filters: Optional[Sequence[Filter]]) -> List[dict]:
    if not filters:
        return rows
    out: List[dict] = []
    for row in rows:
        if all(_match_filter(row, f) for f in filters):
            out.append(row)
    return out


def _match_filter(row: dict, filt: Filter) -> bool:
    field, op, value = filt
    actual = _field_value(row, field)
    if op == "==":
        return actual == value
    if op == "!=":
        return actual != value
    if op == "<":
        return actual is not None and actual < value
    if op == "<=":
        return actual is not None and actual <= value
    if op == ">":
        return actual is not None and actual > value
    if op == ">=":
        return actual is not None and actual >= value
    if op == "in":
        try:
            return actual in value
        except TypeError:
            return False
    raise ValueError(f"unsupported filter operator {op!r}")