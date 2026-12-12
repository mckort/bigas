"""Ticket storage backends: in-process dicts or unified document store."""
from __future__ import annotations

import threading
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from bigas.storage.base import DocumentStore

COL_BOARDS = "ticket_boards"
COL_TICKETS = "tickets"
COL_KEY_INDEX = "ticket_key_index"
COL_COUNTERS = "ticket_counters"


class DictTicketStorage:
    """In-process ticket indices (unit tests and direct MemoryTicketStore())."""

    def __init__(self) -> None:
        self._boards: Dict[str, Dict[str, Any]] = {}
        self._tickets: Dict[str, Dict[str, Any]] = {}
        self._key_index: Dict[str, str] = {}
        self._counters: Dict[str, int] = {}

    def board_get(self, board_id: str) -> Optional[Dict[str, Any]]:
        board = self._boards.get(board_id)
        return dict(board) if board else None

    def board_put(self, board_id: str, board: Dict[str, Any]) -> None:
        self._boards[board_id] = dict(board)

    def board_delete(self, board_id: str) -> None:
        self._boards.pop(board_id, None)

    def board_values(self) -> List[Dict[str, Any]]:
        return [dict(b) for b in self._boards.values()]

    def board_items(self) -> Iterable[Tuple[str, Dict[str, Any]]]:
        for board_id, board in self._boards.items():
            yield board_id, dict(board)

    def ticket_get(self, ticket_id: str) -> Optional[Dict[str, Any]]:
        ticket = self._tickets.get(ticket_id)
        return dict(ticket) if ticket else None

    def ticket_put(self, ticket_id: str, ticket: Dict[str, Any]) -> None:
        self._tickets[ticket_id] = dict(ticket)

    def ticket_delete(self, ticket_id: str) -> None:
        self._tickets.pop(ticket_id, None)

    def ticket_values(self) -> List[Dict[str, Any]]:
        return [dict(t) for t in self._tickets.values()]

    def ticket_items(self) -> Iterable[Tuple[str, Dict[str, Any]]]:
        for ticket_id, ticket in self._tickets.items():
            yield ticket_id, dict(ticket)

    def key_index_get(self, key: str) -> Optional[str]:
        return self._key_index.get(key)

    def key_index_put(self, key: str, ticket_id: str) -> None:
        self._key_index[key] = ticket_id

    def key_index_remove(self, key: str) -> None:
        self._key_index.pop(key, None)

    def key_in_index(self, key: str) -> bool:
        return key in self._key_index

    def counter_get(self, prefix: str) -> int:
        return int(self._counters.get(prefix, 0))

    def counter_put(self, prefix: str, seq: int) -> None:
        self._counters[prefix] = int(seq)


class DocumentTicketStorage:
    def __init__(self, documents: DocumentStore) -> None:
        self._doc = documents
        self._lock = threading.RLock()

    def board_get(self, board_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._doc.get(COL_BOARDS, board_id)
            return dict(row) if row else None

    def board_put(self, board_id: str, board: Dict[str, Any]) -> None:
        with self._lock:
            self._doc.put(COL_BOARDS, board_id, dict(board))

    def board_delete(self, board_id: str) -> None:
        with self._lock:
            self._doc.delete(COL_BOARDS, board_id)

    def board_values(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._doc.query(COL_BOARDS)]

    def board_items(self) -> Iterable[Tuple[str, Dict[str, Any]]]:
        with self._lock:
            for doc_id, data in self._doc.iter_collection(COL_BOARDS):
                yield doc_id, dict(data)

    def ticket_get(self, ticket_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._doc.get(COL_TICKETS, ticket_id)
            return dict(row) if row else None

    def ticket_put(self, ticket_id: str, ticket: Dict[str, Any]) -> None:
        with self._lock:
            self._doc.put(COL_TICKETS, ticket_id, dict(ticket))

    def ticket_delete(self, ticket_id: str) -> None:
        with self._lock:
            self._doc.delete(COL_TICKETS, ticket_id)

    def ticket_values(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(data) for _, data in self._doc.iter_collection(COL_TICKETS)]

    def ticket_items(self) -> Iterable[Tuple[str, Dict[str, Any]]]:
        with self._lock:
            for doc_id, data in self._doc.iter_collection(COL_TICKETS):
                yield doc_id, dict(data)

    def key_index_get(self, key: str) -> Optional[str]:
        with self._lock:
            row = self._doc.get(COL_KEY_INDEX, key)
            if not row:
                return None
            tid = str(row.get("ticket_id") or "")
            return tid or None

    def key_index_put(self, key: str, ticket_id: str) -> None:
        with self._lock:
            self._doc.put(COL_KEY_INDEX, key, {"ticket_id": ticket_id})

    def key_index_remove(self, key: str) -> None:
        with self._lock:
            self._doc.delete(COL_KEY_INDEX, key)

    def key_in_index(self, key: str) -> bool:
        with self._lock:
            return self._doc.get(COL_KEY_INDEX, key) is not None

    def counter_get(self, prefix: str) -> int:
        with self._lock:
            row = self._doc.get(COL_COUNTERS, prefix) or {}
            return int(row.get("seq") or 0)

    def counter_put(self, prefix: str, seq: int) -> None:
        with self._lock:
            self._doc.put(COL_COUNTERS, prefix, {"seq": int(seq)})


TicketStorage = Union[DictTicketStorage, DocumentTicketStorage]