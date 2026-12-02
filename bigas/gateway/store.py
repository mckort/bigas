"""Storage for the agent gateway: agents, tokens, approvals, counters, audit, settings.

Firestore in production (collections prefixed ``gateway_``), in-memory for
tests and local runs. Chosen like the OAuth store: ``CHAT_STORAGE_MODE=memory``
or no Google project id → memory.
"""
from __future__ import annotations

import copy
import logging
import os
import secrets
import threading
import time
from typing import Any, Dict, List, Optional

from bigas import firestore_cache as fc

logger = logging.getLogger(__name__)

AUDIT_RETENTION_SECONDS = 30 * 24 * 3600
RECEIPT_RETENTION_SECONDS = 365 * 24 * 3600


def _now() -> float:
    return time.time()


def _ts(seconds: float):
    from datetime import datetime, timezone

    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def as_epoch(value: Any, default: float = 0.0) -> float:
    """Coerce Firestore timestamps, epoch numbers, or ISO strings to epoch seconds."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default
    if hasattr(value, "timestamp") and callable(value.timestamp):
        try:
            return float(value.timestamp())
        except (TypeError, ValueError, OSError):
            return default
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return default
        try:
            return float(text)
        except ValueError:
            pass
        try:
            from datetime import datetime

            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return float(parsed.timestamp())
        except (TypeError, ValueError, OSError):
            return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _normalize_receipt_row(row: Optional[dict]) -> Optional[dict]:
    if not row:
        return None
    out = dict(row)
    out.pop("expire_at", None)
    for key in ("started_at", "ended_at", "last_activity_at", "created_at", "expires_at"):
        if key in out and out[key] is not None:
            out[key] = as_epoch(out[key], default=0.0)
    return out


_RECEIPT_PAGE_SIZE = 500


def _parse_receipt_cursor(cursor: Optional[str]) -> Optional[tuple]:
    """Return ``(started_at, id)`` for a ``{epoch}:{id}`` cursor, or None."""
    if not cursor:
        return None
    parts = str(cursor).split(":", 1)
    try:
        after_ts = float(parts[0])
    except (TypeError, ValueError):
        after_ts = 0.0
    after_id = parts[1] if len(parts) > 1 else ""
    return after_ts, after_id


def _receipt_after_cursor(row: dict, cursor: Optional[tuple]) -> bool:
    if cursor is None:
        return True
    after_ts, after_id = cursor
    ts = as_epoch(row.get("started_at"))
    rid = row.get("id") or ""
    return ts < after_ts or (ts == after_ts and rid < after_id)


def _sort_receipts(items: List[dict]) -> List[dict]:
    items.sort(key=lambda r: (as_epoch(r.get("started_at")), r.get("id") or ""), reverse=True)
    return items


def _receipt_doc_key(doc) -> str:
    data = doc.to_dict() or {}
    return str(data.get("id") or getattr(doc, "id", "") or "")


def window_key(name: str, agent_id: str, window_seconds: int, now: Optional[float] = None) -> str:
    start = int((now if now is not None else _now()) // window_seconds) * window_seconds
    return f"{agent_id}:{name}:{start}"


class MemoryGatewayStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._agents: Dict[str, dict] = {}
        self._tokens: Dict[str, str] = {}
        self._approvals: Dict[str, dict] = {}
        self._counters: Dict[str, int] = {}
        self._audit: Dict[str, List[dict]] = {}
        self._receipts: Dict[str, dict] = {}
        self._settings: dict = {}

    # Agents
    def put_agent(self, agent: dict) -> None:
        with self._lock:
            self._agents[agent["id"]] = copy.deepcopy(agent)

    def get_agent(self, agent_id: str) -> Optional[dict]:
        with self._lock:
            a = self._agents.get(agent_id)
            return copy.deepcopy(a) if a else None

    def list_agents(self) -> List[dict]:
        with self._lock:
            return [copy.deepcopy(a) for a in self._agents.values()]

    def delete_agent(self, agent_id: str) -> None:
        with self._lock:
            self._agents.pop(agent_id, None)
            self._audit.pop(agent_id, None)

    # Tokens (sha256 → agent id)
    def put_token(self, token_hash: str, agent_id: str) -> None:
        with self._lock:
            self._tokens[token_hash] = agent_id

    def get_token(self, token_hash: str) -> Optional[str]:
        with self._lock:
            return self._tokens.get(token_hash)

    def delete_token(self, token_hash: str) -> None:
        with self._lock:
            self._tokens.pop(token_hash, None)

    # Approvals
    def put_approval(self, approval: dict) -> None:
        with self._lock:
            self._approvals[approval["id"]] = copy.deepcopy(approval)

    def get_approval(self, approval_id: str) -> Optional[dict]:
        with self._lock:
            a = self._approvals.get(approval_id)
            return copy.deepcopy(a) if a else None

    def list_approvals(
        self, *, status: Optional[str] = None, agent_id: Optional[str] = None, limit: int = 100
    ) -> List[dict]:
        with self._lock:
            items = [
                copy.deepcopy(a)
                for a in self._approvals.values()
                if (status is None or a.get("status") == status)
                and (agent_id is None or a.get("agent_id") == agent_id)
            ]
        items.sort(key=lambda a: a.get("created_at") or 0, reverse=True)
        return items[:limit]

    # Counters
    def incr_counter(self, key: str, amount: int = 1) -> int:
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + amount
            return self._counters[key]

    def get_counter(self, key: str) -> int:
        with self._lock:
            return self._counters.get(key, 0)

    # Audit
    def add_audit(self, agent_id: str, entry: dict) -> str:
        row = copy.deepcopy(entry)
        row.setdefault("id", secrets.token_urlsafe(9))
        cutoff = _now() - AUDIT_RETENTION_SECONDS
        with self._lock:
            rows = self._audit.setdefault(agent_id, [])
            rows.append(row)
            self._audit[agent_id] = [r for r in rows if (r.get("ts") or 0) >= cutoff][-1000:]
        return row["id"]

    def update_audit(self, agent_id: str, audit_id: str, patch: dict) -> None:
        with self._lock:
            rows = self._audit.get(agent_id, [])
            for row in rows:
                if row.get("id") == audit_id:
                    row.update(copy.deepcopy(patch))
                    return
        raise KeyError(f"audit row {audit_id!r} not found for agent {agent_id!r}")

    def list_audit(
        self,
        agent_id: str,
        limit: int = 50,
        *,
        since: Optional[float] = None,
        until: Optional[float] = None,
    ) -> List[dict]:
        cutoff = _now() - AUDIT_RETENTION_SECONDS
        with self._lock:
            rows = [copy.deepcopy(r) for r in self._audit.get(agent_id, []) if (r.get("ts") or 0) >= cutoff]
        if since is not None:
            rows = [r for r in rows if (r.get("ts") or 0) >= since]
        if until is not None:
            rows = [r for r in rows if (r.get("ts") or 0) <= until]
        rows.sort(key=lambda r: r.get("ts") or 0, reverse=True)
        return rows[:limit]

    # Settings
    def get_settings(self) -> dict:
        with self._lock:
            return dict(self._settings)

    def put_settings(self, settings: dict) -> None:
        with self._lock:
            self._settings = dict(settings)

    # Run receipts (1-year retention)
    def put_receipt(self, receipt: dict) -> None:
        cutoff = _now() - RECEIPT_RETENTION_SECONDS
        with self._lock:
            self._receipts[receipt["id"]] = copy.deepcopy(receipt)
            self._receipts = {
                k: v
                for k, v in self._receipts.items()
                if as_epoch(v.get("started_at")) >= cutoff
            }

    def get_receipt(self, run_id: str) -> Optional[dict]:
        with self._lock:
            row = self._receipts.get(run_id)
            return copy.deepcopy(row) if row else None

    def list_receipts(
        self,
        *,
        agent_id: Optional[str] = None,
        card_id: Optional[str] = None,
        outcome: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        cursor: Optional[str] = None,
    ) -> List[dict]:
        after_ts = 0.0
        after_id = ""
        if cursor:
            parts = str(cursor).split(":", 1)
            try:
                after_ts = float(parts[0])
            except (TypeError, ValueError):
                after_ts = 0.0
            after_id = parts[1] if len(parts) > 1 else ""
        with self._lock:
            rows = [copy.deepcopy(r) for r in self._receipts.values()]
        rows.sort(key=lambda r: (as_epoch(r.get("started_at")), r.get("id") or ""), reverse=True)

        def _matches(row: dict) -> bool:
            if agent_id and row.get("agent_id") != agent_id:
                return False
            if card_id and (row.get("card_id") or "").upper() != card_id.upper():
                return False
            if outcome and (row.get("outcome") or "") != outcome:
                return False
            if status and row.get("status") != status:
                return False
            return True

        def _after(row: dict) -> bool:
            ts = as_epoch(row.get("started_at"))
            rid = row.get("id") or ""
            if not cursor:
                return True
            if ts < after_ts:
                return True
            if ts == after_ts and rid < after_id:
                return True
            return False

        out = [_normalize_receipt_row(r) for r in rows if _matches(r) and _after(r)]
        return [r for r in out if r][:limit]


class FirestoreGatewayStore:
    def __init__(self, project_id: str):
        from google.cloud import firestore

        self._firestore = firestore
        self._db = firestore.Client(project=project_id or None)
        self._agents = self._db.collection("gateway_agents")
        self._tokens = self._db.collection("gateway_tokens")
        self._approvals = self._db.collection("gateway_approvals")
        self._counters = self._db.collection("gateway_counters")
        self._settings = self._db.collection("gateway_settings").document("global")
        self._receipts = self._db.collection("gateway_agent_runs")

    def put_agent(self, agent: dict) -> None:
        self._agents.document(agent["id"]).set(agent)
        fc.invalidate_firestore_cache("gateway_agent", agent["id"])

    def get_agent(self, agent_id: str) -> Optional[dict]:
        return fc.cached_firestore_read(
            "gateway_agent",
            agent_id,
            lambda: self._load_agent(agent_id),
            ttl=fc.TTL_GATEWAY_AGENT,
        )

    def _load_agent(self, agent_id: str) -> Optional[dict]:
        snap = self._agents.document(agent_id).get()
        return snap.to_dict() if snap.exists else None

    def list_agents(self) -> List[dict]:
        return [d.to_dict() for d in self._agents.stream()]

    def delete_agent(self, agent_id: str) -> None:
        ref = self._agents.document(agent_id)
        for row in ref.collection("gateway_audit").limit(500).stream():
            row.reference.delete()
        ref.delete()
        fc.invalidate_firestore_cache("gateway_agent", agent_id)

    def put_token(self, token_hash: str, agent_id: str) -> None:
        self._tokens.document(token_hash).set({"agent_id": agent_id, "created_at": _now()})
        fc.invalidate_firestore_cache("gateway_token", token_hash)

    def get_token(self, token_hash: str) -> Optional[str]:
        return fc.cached_firestore_read(
            "gateway_token",
            token_hash,
            lambda: self._load_token(token_hash),
            ttl=fc.TTL_GATEWAY_TOKEN,
            deep_copy=False,
        )

    def _load_token(self, token_hash: str) -> Optional[str]:
        snap = self._tokens.document(token_hash).get()
        if not snap.exists:
            return None
        return (snap.to_dict() or {}).get("agent_id")

    def delete_token(self, token_hash: str) -> None:
        self._tokens.document(token_hash).delete()
        fc.invalidate_firestore_cache("gateway_token", token_hash)

    def put_approval(self, approval: dict) -> None:
        self._approvals.document(approval["id"]).set(approval)
        fc.invalidate_firestore_cache("gateway_approval", approval["id"])

    def get_approval(self, approval_id: str) -> Optional[dict]:
        return fc.cached_firestore_read(
            "gateway_approval",
            approval_id,
            lambda: self._load_approval(approval_id),
            ttl=fc.TTL_GATEWAY_APPROVAL,
        )

    def _load_approval(self, approval_id: str) -> Optional[dict]:
        snap = self._approvals.document(approval_id).get()
        return snap.to_dict() if snap.exists else None

    def list_approvals(
        self, *, status: Optional[str] = None, agent_id: Optional[str] = None, limit: int = 100
    ) -> List[dict]:
        # Equality filters only: no composite index needed. Sorted here.
        query = self._approvals
        if status is not None:
            query = query.where("status", "==", status)
        if agent_id is not None:
            query = query.where("agent_id", "==", agent_id)
        items = [d.to_dict() for d in query.limit(500).stream()]
        items.sort(key=lambda a: a.get("created_at") or 0, reverse=True)
        return items[:limit]

    def incr_counter(self, key: str, amount: int = 1) -> int:
        ref = self._counters.document(key.replace("/", "_"))
        ref.set(
            {"count": self._firestore.Increment(amount), "expire_at": _ts(_now() + 2 * 86400)},
            merge=True,
        )
        snap = ref.get()
        return int((snap.to_dict() or {}).get("count") or 0)

    def get_counter(self, key: str) -> int:
        snap = self._counters.document(key.replace("/", "_")).get()
        if not snap.exists:
            return 0
        return int((snap.to_dict() or {}).get("count") or 0)

    def add_audit(self, agent_id: str, entry: dict) -> str:
        row = dict(entry)
        audit_id = row.setdefault("id", secrets.token_urlsafe(9))
        # A Firestore TTL policy on `expire_at` deletes old rows (see docs/agent-gateway.md).
        row["expire_at"] = _ts((entry.get("ts") or _now()) + AUDIT_RETENTION_SECONDS)
        self._agents.document(agent_id).collection("gateway_audit").document(audit_id).set(row)
        return audit_id

    def update_audit(self, agent_id: str, audit_id: str, patch: dict) -> None:
        ref = self._agents.document(agent_id).collection("gateway_audit").document(audit_id)
        row = dict(patch)
        if "ts" in row and row["ts"] is not None:
            row["expire_at"] = _ts(float(row["ts"]) + AUDIT_RETENTION_SECONDS)
        ref.set(row, merge=True)

    def list_audit(
        self,
        agent_id: str,
        limit: int = 50,
        *,
        since: Optional[float] = None,
        until: Optional[float] = None,
    ) -> List[dict]:
        cutoff = _now() - AUDIT_RETENTION_SECONDS
        collection = self._agents.document(agent_id).collection("gateway_audit")
        query = collection.order_by("ts", direction=self._firestore.Query.DESCENDING)
        if since is not None:
            query = query.where("ts", ">=", since)
        if until is not None:
            query = query.where("ts", "<=", until)
        query = query.limit(limit)
        rows = []
        for d in query.stream():
            row = d.to_dict() or {}
            row.pop("expire_at", None)
            if (row.get("ts") or 0) >= cutoff:
                rows.append(row)
        return rows

    def get_settings(self) -> dict:
        return fc.cached_firestore_read(
            "gateway_settings",
            "global",
            lambda: self._load_settings(),
            ttl=fc.TTL_GATEWAY_SETTINGS,
        )

    def _load_settings(self) -> dict:
        snap = self._settings.get()
        return snap.to_dict() if snap.exists else {}

    def put_settings(self, settings: dict) -> None:
        self._settings.set(settings)
        fc.invalidate_firestore_cache("gateway_settings", "global")

    def put_receipt(self, receipt: dict) -> None:
        row = dict(receipt)
        started = as_epoch(row.get("started_at"), default=_now())
        row["started_at"] = started
        row.setdefault("expires_at", started + RECEIPT_RETENTION_SECONDS)
        row["expire_at"] = _ts(as_epoch(row["expires_at"]))
        self._receipts.document(row["id"]).set(row)
        fc.invalidate_firestore_cache("gateway_receipt", row["id"])

    def get_receipt(self, run_id: str) -> Optional[dict]:
        return fc.cached_firestore_read(
            "gateway_receipt",
            run_id,
            lambda: self._load_receipt(run_id),
            ttl=fc.TTL_GATEWAY_APPROVAL,
        )

    def _load_receipt(self, run_id: str) -> Optional[dict]:
        snap = self._receipts.document(run_id).get()
        if not snap.exists:
            return None
        return _normalize_receipt_row(snap.to_dict() or {})

    def _iter_receipt_batches(self, query, *, ordered: bool, page_size: int = _RECEIPT_PAGE_SIZE):
        """Yield Firestore pages, following ``start_after`` past the first page."""
        last = None
        last_key = None
        while True:
            page = query.limit(page_size)
            if last is not None:
                page = page.start_after(last)
            try:
                batch = list(page.stream())
            except Exception as exc:
                if last is None and ordered:
                    logger.warning(
                        "gateway_agent_runs ordered query failed (%s); falling back without order_by",
                        exc,
                    )
                else:
                    logger.exception("gateway_agent_runs query failed")
                raise
            if not batch:
                return
            key = _receipt_doc_key(batch[-1])
            if last is not None and key and key == last_key:
                logger.warning("gateway_agent_runs pagination did not advance past %s", key)
                return
            yield batch
            last = batch[-1]
            last_key = key
            if len(batch) < page_size:
                return

    def _collect_ordered_receipts(self, query, *, limit: int, cursor_point) -> List[dict]:
        """Read an ordered query until ``limit`` rows are past the cursor.

        A full page is not enough when its oldest ``started_at`` still ties the
        last row we would return: the next page can hold another row with that
        timestamp and a smaller id. ``start_at`` on the cursor timestamp (set by
        the caller) keeps the scan from restarting at the newest receipt.
        """
        kept: List[dict] = []
        for batch in self._iter_receipt_batches(query, ordered=True):
            page_rows = []
            for doc in batch:
                row = _normalize_receipt_row(doc.to_dict() or {})
                if not row:
                    continue
                page_rows.append(row)
                if _receipt_after_cursor(row, cursor_point):
                    kept.append(row)
            if limit > 0 and len(kept) >= limit and page_rows:
                ranked = _sort_receipts(kept)
                boundary_ts = as_epoch(ranked[limit - 1].get("started_at"))
                oldest = min(as_epoch(row.get("started_at")) for row in page_rows)
                if oldest < boundary_ts:
                    return ranked[:limit]
        return _sort_receipts(kept)[:limit]

    def list_receipts(
        self,
        *,
        agent_id: Optional[str] = None,
        card_id: Optional[str] = None,
        outcome: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        cursor: Optional[str] = None,
    ) -> List[dict]:
        query = self._receipts
        if agent_id:
            query = query.where("agent_id", "==", agent_id)
        if card_id:
            query = query.where("card_id", "==", card_id.upper())
        if outcome:
            query = query.where("outcome", "==", outcome)
        if status:
            query = query.where("status", "==", status)
        ordered_query = query.order_by(
            "started_at", direction=self._firestore.Query.DESCENDING
        )
        cursor_point = _parse_receipt_cursor(cursor)
        if cursor_point is not None:
            # Inclusive bound: same-timestamp rows are kept and tie-broken by id.
            ordered_query = ordered_query.start_at({"started_at": cursor_point[0]})
        try:
            return self._collect_ordered_receipts(
                ordered_query, limit=limit, cursor_point=cursor_point
            )
        except Exception:
            # Missing composite index (or similar): equality filters only, sort here.
            items: List[dict] = []
            for batch in self._iter_receipt_batches(query, ordered=False):
                for doc in batch:
                    row = _normalize_receipt_row(doc.to_dict() or {})
                    if row and _receipt_after_cursor(row, cursor_point):
                        items.append(row)
            return _sort_receipts(items)[:limit]


_store: Optional[Any] = None
_store_lock = threading.Lock()


def reset_gateway_store_for_tests() -> None:
    global _store
    with _store_lock:
        _store = None
    fc.reset_firestore_caches_for_tests()


def get_gateway_store():
    global _store
    with _store_lock:
        if _store is not None:
            return _store
        storage_mode = (os.environ.get("CHAT_STORAGE_MODE") or "").strip().lower()
        project_id = (
            os.environ.get("FIREBASE_PROJECT_ID")
            or os.environ.get("GOOGLE_PROJECT_ID")
            or os.environ.get("GOOGLE_CLOUD_PROJECT")
            or os.environ.get("GCLOUD_PROJECT")
            or ""
        ).strip()
        if storage_mode == "memory" or (storage_mode != "firestore" and not project_id):
            _store = MemoryGatewayStore()
        else:
            try:
                _store = FirestoreGatewayStore(project_id)
            except Exception:
                logger.exception("Gateway Firestore store failed (project_id=%r); using memory", project_id)
                _store = MemoryGatewayStore()
        return _store
