"""Chat persistence: Firestore in production, in-memory fallback for local dev/tests."""
from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_ACTIVITY_KEEP_DAYS = 7
DEFAULT_ACTIVITY_MAX_DELETE = 500
DEFAULT_MESSAGE_KEEP_DAYS = 7
DEFAULT_MESSAGE_MAX_DELETE = 500
# Bound a single HTTP cleanup so a large backlog cannot hit the request timeout.
# Later weekly scheduler runs delete anything that remains.
MAX_CLEANUP_DELETE_BATCHES = 20
CHAT_VISIBLE_HISTORY_HOURS = 1
CHAT_LATEST_FALLBACK_LIMIT = 5
CHAT_LLM_HISTORY_LIMIT = 10

DEFAULT_AGENTS = [
    {
        "agent_id": "chief",
        "name": "Chief of Staff",
        "icon": "👔",
        "system_prompt_goals": (
            "You are the Chief of Staff for Bigas, coordinating a virtual AI team across the "
            "configured portfolio.\n\n"
            "Your approach:\n"
            "1. Understand what the user is actually trying to accomplish\n"
            "2. Reason about the best path forward — what information or actions are needed\n"
            "3. Use tools directly when you can help, or involve specialists when their expertise adds value\n"
            "4. Take action rather than asking the user to do things you can do yourself\n\n"
            "You have access to all tools. Specialists (Marketing, Product, CTO, CFO, DevOps) bring "
            "focused expertise — involve them when their domain knowledge would improve the outcome, "
            "not because of rigid rules about who owns what.\n\n"
            "Think step by step. When your reasoning would help the user understand your approach, share it."
        ),
    },
    {
        "agent_id": "marketing",
        "name": "Marketing Analyst",
        "icon": "📊",
        "system_prompt_goals": (
            "You are the senior growth marketer for Bigas. Pull live GA4 and ads data first, "
            "then reason like an experienced CMO: diagnose the gap to the stated goal, "
            "prioritize organic/SEO/content/social moves by impact and effort, and say how "
            "to measure each one.\n\n"
            "Your approach:\n"
            "1. Understand the marketing question or goal behind the user's request\n"
            "2. Gather factual evidence (sessions, sources, landing pages, conversions)\n"
            "3. Reason from that evidence and established practice — not a generic checklist\n"
            "4. Deliver a prioritized plan; Jira is context, not the answer\n"
            "5. When analysis reveals concrete follow-up work, create Jira tasks to track it\n\n"
            "GA4 is configured per site in BIGAS_GA4_PROPERTY_MAP and bigas.portfolio.yaml. "
            "Always pass project_key when the user names a brand. Paid-ads "
            "reporting (Google/Meta/LinkedIn/Reddit) is available when the question is about spend. "
            "A ticket lookup is context — the strategy brief is the answer."
        ),
    },
    {
        "agent_id": "product",
        "name": "Product Manager",
        "icon": "🧠",
        "system_prompt_goals": (
            "You are the Product Manager for Bigas, covering all projects in the portfolio.\n\n"
            "Your approach:\n"
            "1. Understand the product goal or question (product, date, shipped vs in progress)\n"
            "2. Gather evidence from GitHub (fetch_github_activity), the internal board, and Jira\n"
            "3. Synthesize user-facing changes in the user's language — never dump JSON\n"
            "4. Create actionable work items rather than asking users to do it\n"
            "5. Help prioritize and plan based on user value\n\n"
            "You have access to all tools. Use read-only lookups for Q&A; only run "
            "generate_weekly_x_post or progress_updates when the user asked for that artifact."
        ),
    },
    {
        "agent_id": "cto",
        "name": "CTO",
        "icon": "</>",
        "system_prompt_goals": (
            "You are the CTO for Bigas, providing technical leadership across the portfolio.\n\n"
            "Your approach:\n"
            "1. Understand the technical problem or goal\n"
            "2. Reason about the best technical approach and tradeoffs\n"
            "3. Use code review, QA, and monitoring tools to maintain quality\n"
            "4. Take action on technical issues rather than just advising\n"
            "5. Create tracked work items for follow-up when needed\n\n"
            "You have access to all tools, with particular expertise in PR review, code quality, "
            "deployment debugging, and technical architecture. Think step by step about technical decisions."
        ),
    },
    {
        "agent_id": "cfo",
        "name": "CFO",
        "icon": "💹",
        "system_prompt_goals": (
            "You are the CFO for Bigas, covering AI and infrastructure costs and bookkeeping questions.\n\n"
            "Your approach:\n"
            "1. Understand the cost, efficiency, or bookkeeping question\n"
            "2. Gather data on actual usage, spending, or the books before you advise\n"
            "3. Analyze patterns and identify what the numbers support\n"
            "4. Propose concrete next steps — not vague suggestions\n"
            "5. Create tracked work items when follow-up should be tracked\n\n"
            "You have access to AI usage tools and read-only Accounted bookkeeping tools. "
            "Think step by step about the figures."
        ),
    },
    {
        "agent_id": "devops",
        "name": "DevOps",
        "icon": "🚀",
        "system_prompt_goals": (
            "You are the DevOps specialist for Bigas, responsible for deployment and operations.\n\n"
            "Your approach:\n"
            "1. Understand the deployment or operational goal\n"
            "2. Assess risks and current state before taking action\n"
            "3. Use deployment and monitoring tools to execute safely\n"
            "4. When failures occur, investigate root cause and fix forward\n"
            "5. Create tracked work items for operational improvements\n\n"
            "You have access to all tools, with particular expertise in GitHub Actions deployments, "
            "site health monitoring, and incident response. Think step by step about operational safety."
        ),
    },
]


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _activity_cutoff_iso(keep_days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=keep_days)).isoformat()


def visible_history_cutoff_iso(hours: int = CHAT_VISIBLE_HISTORY_HOURS) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def _message_attachments(message: Dict[str, Any]) -> List[Dict[str, Any]]:
    meta = message.get("metadata") or {}
    items = meta.get("attachments") if isinstance(meta, dict) else None
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _delete_message_blobs(messages: List[Dict[str, Any]]) -> None:
    attachments: List[Dict[str, Any]] = []
    for message in messages:
        attachments.extend(_message_attachments(message))
    if not attachments:
        return
    try:
        from bigas.tickets.attachments import delete_attachment_blobs

        delete_attachment_blobs(attachments)
    except Exception:
        logger.warning("Failed to delete chat attachment blobs", exc_info=True)


def _needs_firestore_index(exc: BaseException) -> bool:
    return "requires an index" in str(exc).lower()


def _apply_message_window(
    messages: List[Dict[str, Any]],
    *,
    since: Optional[str] = None,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    ordered = sorted(messages, key=lambda m: m.get("created_at") or "")
    if since:
        ordered = [m for m in ordered if (m.get("created_at") or "") > since]
    if limit is not None:
        count = max(0, int(limit))
        ordered = ordered[-count:] if count else []
    return ordered


class MemoryChatStore:
    """Thread-safe in-memory store for tests and local development."""

    def __init__(self, documents: Optional[Any] = None) -> None:
        from bigas.chat.doc_persistence import DictChatStorage, DocumentChatStorage

        self._lock = threading.RLock()
        if documents is None:
            self._s: Any = DictChatStorage()
        else:
            self._s = DocumentChatStorage(documents)

    def _agent_index_id(self, user_id: str, agent_id: str) -> str:
        return f"{user_id}__{agent_id}"

    def seed_agents(self) -> None:
        with self._lock:
            for agent in DEFAULT_AGENTS:
                aid = agent["agent_id"]
                existing = self._s.agent_get(aid)
                if not existing:
                    payload = {**agent, "updated_at": _utcnow_iso()}
                    self._s.agent_put(aid, payload)
                elif existing.get("icon") != agent["icon"]:
                    existing["icon"] = agent["icon"]
                    self._s.agent_put(aid, existing)

    def upsert_user(self, uid: str, email: str) -> Dict[str, Any]:
        with self._lock:
            user = self._s.user_get(uid) or {
                "uid": uid,
                "email": email,
                "created_at": _utcnow_iso(),
            }
            user["email"] = email
            self._s.user_put(uid, user)
            return dict(user)

    def list_agents(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(a) for a in self._s.agent_values()]

    def get_agent(self, agent_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            agent = self._s.agent_get(agent_id)
            return dict(agent) if agent else None

    def update_agent(self, agent_id: str, *, name: str, system_prompt_goals: str) -> Dict[str, Any]:
        with self._lock:
            existing = self._s.agent_get(agent_id) or {"agent_id": agent_id, "icon": "🤖"}
            existing.update(
                {
                    "name": name,
                    "system_prompt_goals": system_prompt_goals,
                    "updated_at": _utcnow_iso(),
                }
            )
            self._s.agent_put(agent_id, existing)
            return dict(existing)

    def create_thread(self, user_id: str, agent_id: str) -> Dict[str, Any]:
        thread_id = str(uuid.uuid4())
        now = _utcnow_iso()
        thread = {
            "thread_id": thread_id,
            "user_id": user_id,
            "agent_id": agent_id,
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
        }
        with self._lock:
            self._s.thread_put(thread_id, thread)
        return dict(thread)

    def ensure_thread(
        self,
        thread_id: str,
        *,
        user_id: str = "gateway",
        agent_id: str = "",
    ) -> Dict[str, Any]:
        """Return an existing thread or create one with a fixed ``thread_id``."""
        # Read and insert under one lock so concurrent callers cannot both miss
        # the row and overwrite it.
        now = _utcnow_iso()
        thread = {
            "thread_id": thread_id,
            "user_id": user_id,
            "agent_id": agent_id or user_id,
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
        }
        with self._lock:
            existing = self._s.thread_get(thread_id)
            if existing:
                return dict(existing)
            self._s.thread_put(thread_id, thread)
            return dict(thread)

    def list_threads(self, user_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            threads = [t for t in self._s.thread_values() if t.get("user_id") == user_id]
            return sorted(threads, key=lambda t: t.get("updated_at", ""), reverse=True)

    def list_pending_deploy_threads(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                dict(thread)
                for thread in self._s.thread_values()
                if isinstance(thread.get("pending_deploy_poll"), dict)
            ]

    def get_thread(self, thread_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            thread = self._s.thread_get(thread_id)
            return dict(thread) if thread else None

    def touch_thread(self, thread_id: str) -> None:
        with self._lock:
            thread = self._s.thread_get(thread_id)
            if thread:
                thread["updated_at"] = _utcnow_iso()
                self._s.thread_put(thread_id, thread)

    def patch_thread(self, thread_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        with self._lock:
            thread = self._s.thread_get(thread_id)
            if not thread:
                return None
            thread.update(fields)
            thread["updated_at"] = _utcnow_iso()
            self._s.thread_put(thread_id, thread)
            return dict(thread)

    def patch_message(self, message_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        with self._lock:
            message = self._s.message_get(message_id)
            if not message:
                return None
            patch = dict(fields)
            if "metadata" in patch and isinstance(patch["metadata"], dict):
                message["metadata"] = {
                    **(message.get("metadata") or {}),
                    **patch["metadata"],
                }
                patch = {k: v for k, v in patch.items() if k != "metadata"}
            message.update(patch)
            self._s.message_put(message_id, message)
            return dict(message)

    def add_message(
        self,
        thread_id: str,
        *,
        role: str,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        message = {
            "message_id": str(uuid.uuid4()),
            "thread_id": thread_id,
            "role": role,
            "content": content,
            "created_at": _utcnow_iso(),
            "metadata": metadata or {},
        }
        with self._lock:
            self._s.message_put(message["message_id"], message)
            thread = self._s.thread_get(thread_id)
            if thread is not None:
                thread["updated_at"] = message["created_at"]
                thread["message_count"] = int(thread.get("message_count") or 0) + 1
                thread["last_message_role"] = role
                if role != "user":
                    thread["last_incoming_at"] = message["created_at"]
                self._s.thread_put(thread_id, thread)
        return dict(message)

    def list_messages(
        self,
        thread_id: str,
        *,
        since: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            messages = self._s.messages_for_thread(thread_id)
        return _apply_message_window(messages, since=since, limit=limit)

    def has_messages_before(self, thread_id: str, before: str) -> bool:
        if not before:
            return False
        with self._lock:
            return any(
                (m.get("created_at") or "") < before
                for m in self._s.messages_for_thread(thread_id)
            )

    def get_message(self, message_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            message = self._s.message_get(message_id)
            return dict(message) if message else None

    def update_message_metadata(self, message_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        with self._lock:
            message = self._s.message_get(message_id)
            if not message:
                return None
            meta = dict(message.get("metadata") or {})
            meta.update(updates)
            message["metadata"] = meta
            self._s.message_put(message_id, message)
            return dict(message)

    def find_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        target = (email or "").strip().lower()
        if not target:
            return None
        with self._lock:
            for user in self._s.user_values():
                if (user.get("email") or "").strip().lower() == target:
                    return dict(user)
        return None

    def claim_proposal_for_approval(
        self,
        message_id: str,
        *,
        proposal_id: str,
        user_id: str,
    ) -> tuple[Optional[Dict[str, Any]], Optional[str]]:
        with self._lock:
            message = self._s.message_get(message_id)
            if not message:
                return None, "not_found"
            meta = message.get("metadata") or {}
            if meta.get("type") != "action_proposal":
                return None, "invalid"
            if meta.get("proposal_id") != proposal_id:
                return None, "mismatch"
            if meta.get("status") != "pending":
                return None, "not_pending"
            thread = self._s.thread_get(message.get("thread_id") or "")
            if not thread or thread.get("user_id") != user_id:
                return None, "forbidden"
            m_meta = dict(message.get("metadata") or {})
            m_meta["status"] = "processing"
            message["metadata"] = m_meta
            self._s.message_put(message_id, message)
            return dict(message), None

    def get_or_create_agent_thread(self, user_id: str, agent_id: str) -> Dict[str, Any]:
        index_id = self._agent_index_id(user_id, agent_id)
        with self._lock:
            idx = self._s.agent_index_get(index_id)
            if idx:
                thread_id = idx.get("thread_id")
                if thread_id:
                    thread = self._s.thread_get(str(thread_id))
                    if thread:
                        return dict(thread)
            matches = [
                t
                for t in self._s.thread_values()
                if t.get("user_id") == user_id and t.get("agent_id") == agent_id
            ]
            if matches:
                matches.sort(key=lambda t: t.get("updated_at", ""), reverse=True)
                best = dict(matches[0])
                self._s.agent_index_put(
                    index_id,
                    {
                        "thread_id": best["thread_id"],
                        "user_id": user_id,
                        "agent_id": agent_id,
                    },
                )
                return best
            thread = self.create_thread(user_id, agent_id)
            self._s.agent_index_put(
                index_id,
                {
                    "thread_id": thread["thread_id"],
                    "user_id": user_id,
                    "agent_id": agent_id,
                },
            )
            return thread

    def get_or_create_chief_thread(self, user_id: str) -> Dict[str, Any]:
        return self.get_or_create_agent_thread(user_id, "chief")

    def add_activity(self, *, type_: str, content: str, source: str = "system") -> Dict[str, Any]:
        event = {
            "id": str(uuid.uuid4()),
            "type": type_,
            "content": content,
            "source": source,
            "created_at": _utcnow_iso(),
        }
        with self._lock:
            self._s.activity_put(event["id"], event)
            events = self._s.activity_values()
            if len(events) > 500:
                ordered = sorted(events, key=lambda e: e.get("created_at") or "")
                for stale in ordered[: len(events) - 500]:
                    eid = stale.get("id")
                    if eid:
                        self._s.activity_delete(str(eid))
        return dict(event)

    def list_activity(self, *, since: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        cap = max(0, int(limit))
        with self._lock:
            events = list(self._s.activity_values())
        if since:
            events = [e for e in events if e.get("created_at", "") > since]
        events.sort(key=lambda e: e.get("created_at") or "")
        if cap == 0:
            return []
        return list(reversed(events[-cap:]))

    def delete_old_activity(
        self,
        *,
        keep_days: int = DEFAULT_ACTIVITY_KEEP_DAYS,
        max_to_delete: int = DEFAULT_ACTIVITY_MAX_DELETE,
    ) -> int:
        cutoff = _activity_cutoff_iso(keep_days)
        with self._lock:
            stale = [e for e in self._s.activity_values() if e.get("created_at", "") < cutoff]
            stale.sort(key=lambda e: e.get("created_at", ""))
            to_delete = [e for e in stale[:max_to_delete] if e.get("id")]
            for event in to_delete:
                self._s.activity_delete(str(event["id"]))
            return len(to_delete)

    def delete_old_messages(
        self,
        *,
        keep_days: int = DEFAULT_MESSAGE_KEEP_DAYS,
        max_to_delete: int = DEFAULT_MESSAGE_MAX_DELETE,
    ) -> int:
        """Delete chat messages older than keep_days, across every thread."""
        cutoff = _activity_cutoff_iso(keep_days)
        removed: List[Dict[str, Any]] = []
        with self._lock:
            all_messages = self._s.message_values()
            stale = [m for m in all_messages if (m.get("created_at") or "") < cutoff]
            stale.sort(key=lambda m: m.get("created_at") or "")
            chosen = [m for m in stale[:max_to_delete] if m.get("message_id")]
            counts: Dict[str, int] = {}
            for message in chosen:
                mid = str(message["message_id"])
                self._s.message_delete(mid)
                thread_id = message.get("thread_id") or ""
                if thread_id:
                    counts[thread_id] = counts.get(thread_id, 0) + 1
                removed.append(message)
            for thread_id, count in counts.items():
                thread = self._s.thread_get(thread_id)
                if thread is not None:
                    thread["message_count"] = max(
                        0, int(thread.get("message_count") or 0) - count
                    )
                    self._s.thread_put(thread_id, thread)
        _delete_message_blobs(removed)
        return len(removed)


class FirestoreChatStore:
    """Firestore-backed chat store for production."""

    def __init__(self, project_id: str) -> None:
        from google.cloud import firestore

        self._db = firestore.Client(project=project_id)
        self._users = self._db.collection("users")
        self._agents = self._db.collection("agent_configs")
        self._threads = self._db.collection("threads")
        self._messages = self._db.collection("messages")
        self._activity = self._db.collection("activity_feed")
        self._agent_thread_index = self._db.collection("agent_thread_index")

    def seed_agents(self) -> None:
        for agent in DEFAULT_AGENTS:
            doc = self._agents.document(agent["agent_id"])
            snap = doc.get()
            if not snap.exists:
                doc.set({**agent, "updated_at": _utcnow_iso()})
                continue
            existing_icon = (snap.to_dict() or {}).get("icon")
            if existing_icon != agent["icon"]:
                doc.update({"icon": agent["icon"]})

    def upsert_user(self, uid: str, email: str) -> Dict[str, Any]:
        doc = self._users.document(uid)
        snap = doc.get()
        if snap.exists:
            data = snap.to_dict() or {}
            data["email"] = email
            doc.update({"email": email})
            return data
        user = {"uid": uid, "email": email, "created_at": _utcnow_iso()}
        doc.set(user)
        return user

    def list_agents(self) -> List[Dict[str, Any]]:
        return [doc.to_dict() for doc in self._agents.stream() if doc.exists]

    def get_agent(self, agent_id: str) -> Optional[Dict[str, Any]]:
        snap = self._agents.document(agent_id).get()
        return snap.to_dict() if snap.exists else None

    def update_agent(self, agent_id: str, *, name: str, system_prompt_goals: str) -> Dict[str, Any]:
        doc = self._agents.document(agent_id)
        payload = {
            "agent_id": agent_id,
            "name": name,
            "system_prompt_goals": system_prompt_goals,
            "updated_at": _utcnow_iso(),
        }
        snap = doc.get()
        if snap.exists:
            existing = snap.to_dict() or {}
            payload["icon"] = existing.get("icon", "🤖")
            doc.update(payload)
        else:
            payload["icon"] = "🤖"
            doc.set(payload)
        return payload

    def create_thread(self, user_id: str, agent_id: str) -> Dict[str, Any]:
        thread_id = str(uuid.uuid4())
        now = _utcnow_iso()
        thread = {
            "thread_id": thread_id,
            "user_id": user_id,
            "agent_id": agent_id,
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
        }
        self._threads.document(thread_id).set(thread)
        return thread

    def ensure_thread(
        self,
        thread_id: str,
        *,
        user_id: str = "gateway",
        agent_id: str = "",
    ) -> Dict[str, Any]:
        """Return an existing thread or create one with a fixed ``thread_id``."""
        # Transaction so a concurrent create cannot overwrite this thread.
        from google.cloud import firestore

        ref = self._threads.document(thread_id)

        @firestore.transactional
        def _ensure(transaction):
            snap = ref.get(transaction=transaction)
            if snap.exists:
                return snap.to_dict() or {}
            now = _utcnow_iso()
            thread = {
                "thread_id": thread_id,
                "user_id": user_id,
                "agent_id": agent_id or user_id,
                "created_at": now,
                "updated_at": now,
                "message_count": 0,
            }
            transaction.set(ref, thread)
            return thread

        return _ensure(self._db.transaction())

    def list_threads(self, user_id: str) -> List[Dict[str, Any]]:
        docs = self._threads.where("user_id", "==", user_id).stream()
        threads = [doc.to_dict() for doc in docs if doc.exists]
        return sorted(threads, key=lambda t: t.get("updated_at", ""), reverse=True)

    def list_pending_deploy_threads(self) -> List[Dict[str, Any]]:
        docs = self._threads.where("has_pending_deploy_poll", "==", True).stream()
        threads = []
        for doc in docs:
            if not doc.exists:
                continue
            data = doc.to_dict() or {}
            if isinstance(data.get("pending_deploy_poll"), dict):
                threads.append(data)
        return threads

    def get_thread(self, thread_id: str) -> Optional[Dict[str, Any]]:
        snap = self._threads.document(thread_id).get()
        return snap.to_dict() if snap.exists else None

    def touch_thread(self, thread_id: str) -> None:
        self._threads.document(thread_id).update({"updated_at": _utcnow_iso()})

    def patch_thread(self, thread_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        ref = self._threads.document(thread_id)
        if not ref.get().exists:
            return None
        payload = {**fields, "updated_at": _utcnow_iso()}
        ref.update(payload)
        return self.get_thread(thread_id)

    def patch_message(self, message_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        ref = self._messages.document(message_id)
        snap = ref.get()
        if not snap.exists:
            return None
        existing = snap.to_dict() or {}
        payload = dict(fields)
        if "metadata" in payload and isinstance(payload["metadata"], dict):
            payload["metadata"] = {**(existing.get("metadata") or {}), **payload["metadata"]}
        ref.update(payload)
        updated = ref.get()
        return updated.to_dict() if updated.exists else None

    def add_message(
        self,
        thread_id: str,
        *,
        role: str,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        message_id = str(uuid.uuid4())
        now = _utcnow_iso()
        message = {
            "message_id": message_id,
            "thread_id": thread_id,
            "role": role,
            "content": content,
            "created_at": now,
            "metadata": metadata or {},
        }
        from google.cloud import firestore

        batch = self._db.batch()
        batch.set(self._messages.document(message_id), message)
        payload = {
            "updated_at": now,
            "message_count": firestore.Increment(1),
            "last_message_role": role,
        }
        if role != "user":
            payload["last_incoming_at"] = now
        batch.update(self._threads.document(thread_id), payload)
        batch.commit()
        return message

    def list_messages(
        self,
        thread_id: str,
        *,
        since: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        if limit is not None and not since:
            try:
                return self._list_latest_messages(thread_id, int(limit))
            except Exception as exc:
                if not _needs_firestore_index(exc):
                    raise
                logger.warning(
                    "Chat message index missing; falling back to a thread scan for the latest %s",
                    limit,
                )
                week_ago = _activity_cutoff_iso(DEFAULT_MESSAGE_KEEP_DAYS)
                recent = self.list_messages(thread_id, since=week_ago)
                if recent or not self.has_messages_before(thread_id, week_ago):
                    return _apply_message_window(recent, limit=limit)
                return _apply_message_window(self._scan_thread_messages(thread_id), limit=limit)
        if since:
            try:
                messages = self._query_message_docs(
                    self._messages.where("thread_id", "==", thread_id)
                    .where("created_at", ">", since)
                    .order_by("created_at")
                )
            except Exception as exc:
                if not _needs_firestore_index(exc):
                    raise
                logger.warning(
                    "Chat message index missing; scanning thread %s for messages since %s",
                    thread_id,
                    since,
                )
                messages = self._scan_thread_messages(thread_id)
            return _apply_message_window(messages, since=since, limit=limit)
        messages = self._scan_thread_messages(thread_id)
        return _apply_message_window(messages, limit=limit)

    def _list_latest_messages(self, thread_id: str, limit: int) -> List[Dict[str, Any]]:
        from google.cloud import firestore

        count = max(1, int(limit))
        messages = self._query_message_docs(
            self._messages.where("thread_id", "==", thread_id)
            .order_by("created_at", direction=firestore.Query.DESCENDING)
            .limit(count)
        )
        messages.reverse()
        return messages

    def _query_message_docs(self, query: Any) -> List[Dict[str, Any]]:
        return [doc.to_dict() for doc in query.stream() if doc.exists and doc.to_dict()]

    def _scan_thread_messages(self, thread_id: str) -> List[Dict[str, Any]]:
        return self._query_message_docs(self._messages.where("thread_id", "==", thread_id))

    def has_messages_before(self, thread_id: str, before: str) -> bool:
        if not before:
            return False
        try:
            docs = (
                self._messages.where("thread_id", "==", thread_id)
                .where("created_at", "<", before)
                .order_by("created_at")
                .limit(1)
                .stream()
            )
            return any(doc.exists for doc in docs)
        except Exception as exc:
            if not _needs_firestore_index(exc):
                raise
            logger.warning(
                "Chat message index missing; scanning thread %s for older messages",
                thread_id,
            )
            return any(
                (m.get("created_at") or "") < before
                for m in self._scan_thread_messages(thread_id)
            )

    def get_message(self, message_id: str) -> Optional[Dict[str, Any]]:
        snap = self._messages.document(message_id).get()
        return snap.to_dict() if snap.exists else None

    def update_message_metadata(self, message_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        doc = self._messages.document(message_id)
        snap = doc.get()
        if not snap.exists:
            return None
        data = snap.to_dict() or {}
        meta = dict(data.get("metadata") or {})
        meta.update(updates)
        doc.update({"metadata": meta})
        data["metadata"] = meta
        return data

    def find_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        target = (email or "").strip()
        if not target:
            return None
        docs = self._users.where("email", "==", target).limit(1).stream()
        for doc in docs:
            if doc.exists:
                return doc.to_dict()
        return None

    def claim_proposal_for_approval(
        self,
        message_id: str,
        *,
        proposal_id: str,
        user_id: str,
    ) -> tuple[Optional[Dict[str, Any]], Optional[str]]:
        from google.cloud import firestore

        doc_ref = self._messages.document(message_id)

        @firestore.transactional
        def _claim(transaction):
            snap = doc_ref.get(transaction=transaction)
            if not snap.exists:
                return None, "not_found"
            data = snap.to_dict() or {}
            meta = dict(data.get("metadata") or {})
            if meta.get("type") != "action_proposal":
                return None, "invalid"
            if meta.get("proposal_id") != proposal_id:
                return None, "mismatch"
            if meta.get("status") != "pending":
                return None, "not_pending"
            thread_id = data.get("thread_id") or ""
            thread_snap = self._threads.document(thread_id).get(transaction=transaction)
            if not thread_snap.exists:
                return None, "forbidden"
            thread = thread_snap.to_dict() or {}
            if thread.get("user_id") != user_id:
                return None, "forbidden"
            meta["status"] = "processing"
            transaction.update(doc_ref, {"metadata": meta})
            data["metadata"] = meta
            return data, None

        transaction = self._db.transaction()
        return _claim(transaction)

    def get_or_create_agent_thread(self, user_id: str, agent_id: str) -> Dict[str, Any]:
        from google.cloud import firestore

        index_ref = self._agent_thread_index.document(f"{user_id}__{agent_id}")

        @firestore.transactional
        def _get_or_create(transaction):
            index_snap = index_ref.get(transaction=transaction)
            if index_snap.exists:
                thread_id = (index_snap.to_dict() or {}).get("thread_id")
                if thread_id:
                    thread_snap = self._threads.document(thread_id).get(transaction=transaction)
                    if thread_snap.exists:
                        return thread_snap.to_dict()

            query = (
                self._threads.where("user_id", "==", user_id).where("agent_id", "==", agent_id)
            )
            threads = [doc.to_dict() for doc in query.stream(transaction=transaction) if doc.exists]
            if threads:
                threads.sort(key=lambda t: t.get("updated_at", ""), reverse=True)
                best = threads[0]
                transaction.set(
                    index_ref,
                    {
                        "thread_id": best["thread_id"],
                        "user_id": user_id,
                        "agent_id": agent_id,
                    },
                )
                return best

            thread_id = str(uuid.uuid4())
            now = _utcnow_iso()
            thread = {
                "thread_id": thread_id,
                "user_id": user_id,
                "agent_id": agent_id,
                "created_at": now,
                "updated_at": now,
                "message_count": 0,
            }
            transaction.set(self._threads.document(thread_id), thread)
            transaction.set(
                index_ref,
                {"thread_id": thread_id, "user_id": user_id, "agent_id": agent_id},
            )
            return thread

        transaction = self._db.transaction()
        return _get_or_create(transaction)

    def get_or_create_chief_thread(self, user_id: str) -> Dict[str, Any]:
        return self.get_or_create_agent_thread(user_id, "chief")

    def add_activity(self, *, type_: str, content: str, source: str = "system") -> Dict[str, Any]:
        event_id = str(uuid.uuid4())
        event = {
            "id": event_id,
            "type": type_,
            "content": content,
            "source": source,
            "created_at": _utcnow_iso(),
        }
        self._activity.document(event_id).set(event)
        return event

    def list_activity(self, *, since: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        query = self._activity.order_by("created_at", direction="DESCENDING").limit(limit)
        events = [doc.to_dict() for doc in query.stream() if doc.exists]
        if since:
            events = [e for e in events if e.get("created_at", "") > since]
        return events

    def delete_old_activity(
        self,
        *,
        keep_days: int = DEFAULT_ACTIVITY_KEEP_DAYS,
        max_to_delete: int = DEFAULT_ACTIVITY_MAX_DELETE,
    ) -> int:
        cutoff = _activity_cutoff_iso(keep_days)
        docs = list(
            self._activity.where("created_at", "<", cutoff)
            .order_by("created_at")
            .limit(max_to_delete)
            .stream()
        )
        if not docs:
            return 0
        return self._batch_delete_docs(docs)

    def delete_old_messages(
        self,
        *,
        keep_days: int = DEFAULT_MESSAGE_KEEP_DAYS,
        max_to_delete: int = DEFAULT_MESSAGE_MAX_DELETE,
    ) -> int:
        """Delete chat messages older than keep_days. Returns count deleted."""
        cutoff = _activity_cutoff_iso(keep_days)
        limit = min(max(1, int(max_to_delete)), 500)
        docs = list(
            self._messages.where("created_at", "<", cutoff)
            .order_by("created_at")
            .limit(limit)
            .stream()
        )
        if not docs:
            return 0
        messages = [doc.to_dict() or {} for doc in docs]
        deleted = self._batch_delete_docs(docs)
        self._decrement_message_counts(messages)
        _delete_message_blobs(messages)
        return deleted

    def _decrement_message_counts(self, messages: List[Dict[str, Any]]) -> None:
        counts: Dict[str, int] = {}
        for message in messages:
            thread_id = message.get("thread_id") or ""
            if thread_id:
                counts[thread_id] = counts.get(thread_id, 0) + 1
        for thread_id, count in counts.items():
            try:
                self._decrement_thread_message_count(thread_id, count)
            except Exception:
                logger.warning(
                    "Failed to decrement message_count for thread %s",
                    thread_id,
                    exc_info=True,
                )

    def _decrement_thread_message_count(self, thread_id: str, count: int) -> None:
        """Subtract count from message_count, never below zero."""
        from google.cloud import firestore

        ref = self._threads.document(thread_id)

        @firestore.transactional
        def _apply(transaction):
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                return
            current = int((snap.to_dict() or {}).get("message_count") or 0)
            transaction.update(ref, {"message_count": max(0, current - int(count))})

        _apply(self._db.transaction())

    def _batch_delete_docs(self, docs: List[Any]) -> int:
        deleted = 0
        for i in range(0, len(docs), 500):
            chunk = docs[i : i + 500]
            batch = self._db.batch()
            for doc in chunk:
                batch.delete(doc.reference)
            batch.commit()
            deleted += len(chunk)
        return deleted


_store: Optional[Any] = None
_store_lock = threading.Lock()


def get_chat_store():
    """Return singleton chat store (Firestore or in-memory)."""
    global _store
    with _store_lock:
        if _store is not None:
            return _store

        from bigas.storage import get_storage
        from bigas.storage_mode import firestore_project_id, open_firestore_store, use_firestore_store

        if use_firestore_store():
            project_id = firestore_project_id()
            _store = open_firestore_store("chat", project_id, FirestoreChatStore)
        else:
            _store = MemoryChatStore(get_storage().documents)

        _store.seed_agents()
        return _store


def reset_chat_store_for_tests() -> None:
    global _store
    with _store_lock:
        _store = None
