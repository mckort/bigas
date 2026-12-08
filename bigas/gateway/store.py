"""Storage for the agent gateway: agents, tokens, approvals, counters, audit, settings.

Firestore in production (collections prefixed ``gateway_``), in-memory for
tests and local runs. Chosen like the OAuth store: ``CHAT_STORAGE_MODE=memory``
or no Google project id → memory.
"""
from __future__ import annotations

import copy
import logging
import math
import os
import secrets
import threading
import time
from typing import Any, Dict, List, Optional

from bigas import firestore_cache as fc

logger = logging.getLogger(__name__)

AUDIT_RETENTION_SECONDS = 30 * 24 * 3600
RECEIPT_RETENTION_SECONDS = 365 * 24 * 3600
# Ordered audit reads walk the log in batches. A filter or cursor must be able
# to move past the newest rows instead of stopping on one fixed window.
_AUDIT_QUERY_BATCH = 300
# Cap how many batches one request may read. Filters such as decision and
# project_key are applied in process, so a rare match could otherwise scan the
# whole 30-day window. Five batches is about 1,500 rows. When the page is still
# short, the response cursor points at the last row scanned.
_AUDIT_SCAN_BATCHES = 5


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


def _cursor_parts(cursor: Optional[str]) -> Optional[tuple[float, str]]:
    """Return ``(ts, id)`` for a finite ``ts:id`` cursor, else None.

    A missing cursor and a non-empty cursor whose prefix is not a finite
    timestamp are both None. Callers must not treat that as timestamp 0: an
    upper bound of 0 would make the query window empty.
    """
    if cursor is None:
        return None
    text = str(cursor).strip()
    if not text:
        return None
    ts_text, _, after_id = text.partition(":")
    try:
        after_ts = float(ts_text)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(after_ts):
        return None
    return after_ts, after_id


def _parse_audit_cursor(cursor: Optional[str]) -> tuple[float, str]:
    parsed = _cursor_parts(cursor)
    if parsed is None:
        return 0.0, ""
    return parsed


def valid_audit_cursor(cursor: Optional[str]) -> bool:
    """True when ``cursor`` is empty or a finite ``ts:id`` value."""
    if cursor is None or not str(cursor).strip():
        return True
    return _cursor_parts(cursor) is not None


def _audit_sort_key(row: dict) -> tuple[float, str]:
    return (as_epoch(row.get("ts")), str(row.get("id") or ""))


def _audit_before_cursor(row: dict, after_ts: float, after_id: str) -> bool:
    ts = as_epoch(row.get("ts"))
    rid = str(row.get("id") or "")
    return ts < after_ts or (ts == after_ts and rid < after_id)


def _filter_audit_rows(
    rows: List[dict],
    *,
    decision: Optional[str] = None,
    exec_status: Optional[str] = None,
    project_key: Optional[str] = None,
    service: Optional[str] = None,
) -> List[dict]:
    return [
        row
        for row in rows
        if _audit_row_matches(
            row,
            decision=decision,
            exec_status=exec_status,
            project_key=project_key,
            service=service,
        )
    ]


def _page_audit_rows(
    rows: List[dict],
    *,
    cursor: Optional[str],
    limit: int,
) -> List[dict]:
    parsed = _cursor_parts(cursor)
    rows = sorted(rows, key=_audit_sort_key, reverse=True)
    if parsed is not None:
        after_ts, after_id = parsed
        rows = [r for r in rows if _audit_before_cursor(r, after_ts, after_id)]
    return rows[:limit]


class _AuditRead(list):
    """Matching audit rows from one Firestore read.

    ``resume_cursor`` is set when the scan budget stopped the read before the
    page filled and later documents may still match. It points at the last
    document scanned, which is not always itself a match.
    """

    def __init__(self, rows, resume_cursor: Optional[str] = None):
        super().__init__(rows)
        self.resume_cursor = resume_cursor


def format_audit_cursor(row: dict) -> str:
    """Build a ``ts:id`` cursor without rounding the timestamp.

    ``time.time()`` values can sit between microseconds. Formatting with six
    decimal places rounds those up, and the next page then treats the boundary
    row as strictly older and returns it again.
    """
    return f"{as_epoch(row.get('ts'))!r}:{row.get('id')}"


def _audit_read_bounds(
    *,
    since: Optional[float],
    until: Optional[float],
    cursor: Optional[str],
) -> tuple[float, Optional[float], float, str]:
    """Return ``(lower, upper, cursor_ts, cursor_id)`` for an audit read.

    ``upper`` includes the cursor timestamp so rows that share that timestamp
    and sort earlier by id stay reachable. The id half is applied separately.
    """
    lower = _now() - AUDIT_RETENTION_SECONDS
    if since is not None:
        lower = max(lower, float(since))
    parsed = _cursor_parts(cursor)
    after_ts, after_id = parsed if parsed is not None else (0.0, "")
    upper = None if until is None else float(until)
    if parsed is not None:
        upper = after_ts if upper is None else min(upper, after_ts)
    return lower, upper, after_ts, after_id


def _audit_row_in_window(row: dict, lower: float, upper: Optional[float]) -> bool:
    ts = as_epoch(row.get("ts"))
    if ts < lower:
        return False
    if upper is not None and ts > upper:
        return False
    return True


def _audit_row_matches(
    row: dict,
    *,
    decision: Optional[str] = None,
    exec_status: Optional[str] = None,
    project_key: Optional[str] = None,
    service: Optional[str] = None,
) -> bool:
    if decision and row.get("decision") != decision:
        return False
    if exec_status and row.get("exec_status") != exec_status:
        return False
    if project_key and (row.get("project_key") or "").upper() != project_key.strip().upper():
        return False
    if service and (row.get("service") or "").lower() != service.strip().lower():
        return False
    return True


def _normalize_receipt_row(row: Optional[dict]) -> Optional[dict]:
    if not row:
        return None
    out = dict(row)
    out.pop("expire_at", None)
    for key in ("started_at", "ended_at", "last_activity_at", "created_at", "expires_at"):
        if key in out and out[key] is not None:
            out[key] = as_epoch(out[key], default=0.0)
    return out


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

    def list_audits(
        self,
        *,
        agent_id: Optional[str] = None,
        limit: int = 50,
        cursor: Optional[str] = None,
        decision: Optional[str] = None,
        exec_status: Optional[str] = None,
        project_key: Optional[str] = None,
        service: Optional[str] = None,
        since: Optional[float] = None,
        until: Optional[float] = None,
    ) -> List[dict]:
        cap = max(1, min(int(limit), 100))
        # Cursor timestamp is the upper bound of this read. Memory keeps the
        # retained log in process, so the whole window is scanned and filters
        # are not applied to a truncated prefix.
        lower, upper, _, _ = _audit_read_bounds(since=since, until=until, cursor=cursor)
        with self._lock:
            buckets = [self._audit.get(agent_id, [])] if agent_id else list(self._audit.values())
            rows: List[dict] = []
            for bucket in buckets:
                for raw in bucket:
                    if not _audit_row_in_window(raw, lower, upper):
                        continue
                    rows.append(copy.deepcopy(raw))
        rows = _filter_audit_rows(
            rows,
            decision=decision,
            exec_status=exec_status,
            project_key=project_key,
            service=service,
        )
        return _page_audit_rows(rows, cursor=cursor, limit=cap + 1)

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

    def _audit_collection(self, agent_id: Optional[str]):
        if agent_id:
            return self._agents.document(agent_id).collection("gateway_audit")
        return self._db.collection_group("gateway_audit")

    def _audit_search_query(
        self,
        agent_id: Optional[str],
        *,
        lower: float,
        upper: Optional[float],
        cursor: Optional[str],
        after_ts: float,
        after_id: str,
    ):
        desc = self._firestore.Query.DESCENDING
        query = self._audit_collection(agent_id)
        query = query.order_by("ts", direction=desc).order_by("id", direction=desc)
        query = query.where("ts", ">=", lower)
        if upper is not None:
            query = query.where("ts", "<=", upper)
        if cursor:
            # Exclusive on (ts, id). ``upper`` still includes this timestamp so
            # same-timestamp rows with a smaller id remain in the query.
            # google-cloud-firestore wants field values in order_by order, not a map.
            query = query.start_after([after_ts, after_id])
        return query

    def list_audits(
        self,
        *,
        agent_id: Optional[str] = None,
        limit: int = 50,
        cursor: Optional[str] = None,
        decision: Optional[str] = None,
        exec_status: Optional[str] = None,
        project_key: Optional[str] = None,
        service: Optional[str] = None,
        since: Optional[float] = None,
        until: Optional[float] = None,
    ) -> List[dict]:
        cap = max(1, min(int(limit), 100))
        target = cap + 1
        parsed_cursor = _cursor_parts(cursor)
        lower, upper, after_ts, after_id = _audit_read_bounds(
            since=since, until=until, cursor=cursor if parsed_cursor is not None else None
        )
        query = self._audit_search_query(
            agent_id,
            lower=lower,
            upper=upper,
            cursor=cursor if parsed_cursor is not None else None,
            after_ts=after_ts,
            after_id=after_id,
        )
        matched: List[dict] = []
        previous_tail = None
        scanned_batches = 0
        resume_cursor = None
        # One collection-group query when every agent is included. Scan ordered
        # batches until the page is full, the log ends, or the per-request
        # budget is spent. A rare filter then continues from the last scanned
        # row instead of reading the rest of the retention window here.
        while len(matched) < target:
            snaps = list(query.limit(_AUDIT_QUERY_BATCH).stream())
            scanned_batches += 1
            if not snaps:
                break
            for snap in snaps:
                row = dict(snap.to_dict() or {})
                row.pop("expire_at", None)
                row.setdefault("id", snap.id)
                if not _audit_row_in_window(row, lower, upper):
                    continue
                if parsed_cursor is not None and not _audit_before_cursor(row, after_ts, after_id):
                    continue
                if not _audit_row_matches(
                    row,
                    decision=decision,
                    exec_status=exec_status,
                    project_key=project_key,
                    service=service,
                ):
                    continue
                matched.append(row)
                if len(matched) >= target:
                    break
            if len(matched) >= target or len(snaps) < _AUDIT_QUERY_BATCH:
                break
            tail = snaps[-1]
            tail_row = tail.to_dict() or {}
            tail_key = (as_epoch(tail_row.get("ts")), str(tail_row.get("id") or ""))
            if tail_key == previous_tail:
                break
            previous_tail = tail_key
            query = query.start_after(tail)
            if scanned_batches >= _AUDIT_SCAN_BATCHES:
                resume_cursor = format_audit_cursor(tail_row)
                break
        rows = _page_audit_rows(
            matched,
            cursor=cursor if parsed_cursor is not None else None,
            limit=target,
        )
        if resume_cursor and len(rows) <= cap:
            return _AuditRead(rows, resume_cursor=resume_cursor)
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
        row["expire_at"] = _ts(float(row["expires_at"]))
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

    def _stream_receipts(self, query, *, ordered: bool) -> List[dict]:
        try:
            stream = query.limit(500).stream()
            items = [_normalize_receipt_row(d.to_dict() or {}) for d in stream]
            return [row for row in items if row]
        except Exception as exc:
            if ordered:
                logger.warning(
                    "gateway_agent_runs ordered query failed (%s); falling back without order_by",
                    exc,
                )
                raise
            logger.exception("gateway_agent_runs query failed")
            raise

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
        try:
            items = self._stream_receipts(ordered_query, ordered=True)
        except Exception:
            # Missing composite index (or similar): equality filters only, sort here.
            items = self._stream_receipts(query, ordered=False)
        items.sort(key=lambda r: (as_epoch(r.get("started_at")), r.get("id") or ""), reverse=True)
        if cursor:
            parts = str(cursor).split(":", 1)
            try:
                after_ts = float(parts[0])
            except (TypeError, ValueError):
                after_ts = 0.0
            after_id = parts[1] if len(parts) > 1 else ""
            items = [
                r
                for r in items
                if as_epoch(r.get("started_at")) < after_ts
                or (
                    as_epoch(r.get("started_at")) == after_ts
                    and (r.get("id") or "") < after_id
                )
            ]
        return items[:limit]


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
