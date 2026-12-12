"""Chat storage backends: in-process dicts or unified document store."""
from __future__ import annotations

import threading
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from bigas.storage.base import DocumentStore

COL_USERS = "users"
COL_AGENT_CONFIGS = "agent_configs"
COL_THREADS = "threads"
COL_MESSAGES = "messages"
COL_ACTIVITY_FEED = "activity_feed"
COL_AGENT_THREAD_INDEX = "agent_thread_index"


class DictChatStorage:
    """In-process chat indices (unit tests and direct MemoryChatStore())."""

    def __init__(self) -> None:
        self._users: Dict[str, Dict[str, Any]] = {}
        self._agents: Dict[str, Dict[str, Any]] = {}
        self._threads: Dict[str, Dict[str, Any]] = {}
        self._messages: Dict[str, Dict[str, Any]] = {}
        self._activity: Dict[str, Dict[str, Any]] = {}
        self._agent_index: Dict[str, Dict[str, Any]] = {}

    def user_get(self, uid: str) -> Optional[Dict[str, Any]]:
        row = self._users.get(uid)
        return dict(row) if row else None

    def user_put(self, uid: str, user: Dict[str, Any]) -> None:
        self._users[uid] = dict(user)

    def user_values(self) -> List[Dict[str, Any]]:
        return [dict(u) for u in self._users.values()]

    def agent_get(self, agent_id: str) -> Optional[Dict[str, Any]]:
        row = self._agents.get(agent_id)
        return dict(row) if row else None

    def agent_put(self, agent_id: str, agent: Dict[str, Any]) -> None:
        self._agents[agent_id] = dict(agent)

    def agent_values(self) -> List[Dict[str, Any]]:
        return [dict(a) for a in self._agents.values()]

    def thread_get(self, thread_id: str) -> Optional[Dict[str, Any]]:
        row = self._threads.get(thread_id)
        return dict(row) if row else None

    def thread_put(self, thread_id: str, thread: Dict[str, Any]) -> None:
        self._threads[thread_id] = dict(thread)

    def thread_values(self) -> List[Dict[str, Any]]:
        return [dict(t) for t in self._threads.values()]

    def message_get(self, message_id: str) -> Optional[Dict[str, Any]]:
        row = self._messages.get(message_id)
        return dict(row) if row else None

    def message_put(self, message_id: str, message: Dict[str, Any]) -> None:
        self._messages[message_id] = dict(message)

    def message_delete(self, message_id: str) -> None:
        self._messages.pop(message_id, None)

    def message_values(self) -> List[Dict[str, Any]]:
        return [dict(m) for m in self._messages.values()]

    def messages_for_thread(self, thread_id: str) -> List[Dict[str, Any]]:
        return [
            dict(m)
            for m in self._messages.values()
            if (m.get("thread_id") or "") == thread_id
        ]

    def activity_get(self, event_id: str) -> Optional[Dict[str, Any]]:
        row = self._activity.get(event_id)
        return dict(row) if row else None

    def activity_put(self, event_id: str, event: Dict[str, Any]) -> None:
        self._activity[event_id] = dict(event)

    def activity_delete(self, event_id: str) -> None:
        self._activity.pop(event_id, None)

    def activity_values(self) -> List[Dict[str, Any]]:
        return [dict(e) for e in self._activity.values()]

    def agent_index_get(self, index_id: str) -> Optional[Dict[str, Any]]:
        row = self._agent_index.get(index_id)
        return dict(row) if row else None

    def agent_index_put(self, index_id: str, data: Dict[str, Any]) -> None:
        self._agent_index[index_id] = dict(data)


class DocumentChatStorage:
    def __init__(self, documents: DocumentStore) -> None:
        self._doc = documents
        self._lock = threading.RLock()

    def user_get(self, uid: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._doc.get(COL_USERS, uid)
            return dict(row) if row else None

    def user_put(self, uid: str, user: Dict[str, Any]) -> None:
        with self._lock:
            self._doc.put(COL_USERS, uid, dict(user))

    def user_values(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._doc.query(COL_USERS)]

    def agent_get(self, agent_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._doc.get(COL_AGENT_CONFIGS, agent_id)
            return dict(row) if row else None

    def agent_put(self, agent_id: str, agent: Dict[str, Any]) -> None:
        with self._lock:
            self._doc.put(COL_AGENT_CONFIGS, agent_id, dict(agent))

    def agent_values(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._doc.query(COL_AGENT_CONFIGS)]

    def thread_get(self, thread_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._doc.get(COL_THREADS, thread_id)
            return dict(row) if row else None

    def thread_put(self, thread_id: str, thread: Dict[str, Any]) -> None:
        with self._lock:
            self._doc.put(COL_THREADS, thread_id, dict(thread))

    def thread_values(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._doc.query(COL_THREADS)]

    def message_get(self, message_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._doc.get(COL_MESSAGES, message_id)
            return dict(row) if row else None

    def message_put(self, message_id: str, message: Dict[str, Any]) -> None:
        with self._lock:
            self._doc.put(COL_MESSAGES, message_id, dict(message))

    def message_delete(self, message_id: str) -> None:
        with self._lock:
            self._doc.delete(COL_MESSAGES, message_id)

    def message_values(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(data) for _, data in self._doc.iter_collection(COL_MESSAGES)]

    def messages_for_thread(self, thread_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._doc.query(
                COL_MESSAGES,
                filters=[("thread_id", "==", thread_id)],
            )
            return [dict(r) for r in rows]

    def activity_get(self, event_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._doc.get(COL_ACTIVITY_FEED, event_id)
            return dict(row) if row else None

    def activity_put(self, event_id: str, event: Dict[str, Any]) -> None:
        with self._lock:
            self._doc.put(COL_ACTIVITY_FEED, event_id, dict(event))

    def activity_delete(self, event_id: str) -> None:
        with self._lock:
            self._doc.delete(COL_ACTIVITY_FEED, event_id)

    def activity_values(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(data) for _, data in self._doc.iter_collection(COL_ACTIVITY_FEED)]

    def agent_index_get(self, index_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._doc.get(COL_AGENT_THREAD_INDEX, index_id)
            return dict(row) if row else None

    def agent_index_put(self, index_id: str, data: Dict[str, Any]) -> None:
        with self._lock:
            self._doc.put(COL_AGENT_THREAD_INDEX, index_id, dict(data))


ChatStorage = Union[DictChatStorage, DocumentChatStorage]