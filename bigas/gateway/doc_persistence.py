"""Gateway storage backends: in-process dicts or unified document store."""
from __future__ import annotations

import copy
import threading
import time
from typing import Dict, List, Optional, Union

from bigas.storage.base import DocumentStore

COL_AGENTS = "gateway_agents"
COL_TOKENS = "gateway_tokens"
COL_APPROVALS = "gateway_approvals"
COL_COUNTERS = "gateway_counters"
COL_SETTINGS = "gateway_settings"
COL_AGENT_RUNS = "gateway_agent_runs"
COL_AUDIT = "gateway_audit"

SETTINGS_DOC_ID = "global"


def _counter_doc_id(key: str) -> str:
    return key.replace("/", "_")


class DictGatewayStorage:
    """In-process gateway indices (tests and direct MemoryGatewayStore())."""

    def __init__(self) -> None:
        self._agents: Dict[str, dict] = {}
        self._tokens: Dict[str, dict] = {}
        self._approvals: Dict[str, dict] = {}
        self._counters: Dict[str, int] = {}
        self._audit: Dict[str, dict] = {}
        self._receipts: Dict[str, dict] = {}
        self._settings: dict = {}

    def agent_put(self, agent: dict) -> None:
        self._agents[agent["id"]] = copy.deepcopy(agent)

    def agent_get(self, agent_id: str) -> Optional[dict]:
        row = self._agents.get(agent_id)
        return copy.deepcopy(row) if row else None

    def agent_values(self) -> List[dict]:
        return [copy.deepcopy(a) for a in self._agents.values()]

    def agent_delete(self, agent_id: str) -> None:
        self._agents.pop(agent_id, None)
        stale = [aid for aid, row in self._audit.items() if row.get("agent_id") == agent_id]
        for aid in stale:
            self._audit.pop(aid, None)

    def token_put(self, token_hash: str, agent_id: str) -> None:
        self._tokens[token_hash] = {"agent_id": agent_id, "created_at": time.time()}

    def token_get_agent_id(self, token_hash: str) -> Optional[str]:
        row = self._tokens.get(token_hash)
        if not row:
            return None
        return row.get("agent_id")

    def token_delete(self, token_hash: str) -> None:
        self._tokens.pop(token_hash, None)

    def approval_put(self, approval: dict) -> None:
        self._approvals[approval["id"]] = copy.deepcopy(approval)

    def approval_get(self, approval_id: str) -> Optional[dict]:
        row = self._approvals.get(approval_id)
        return copy.deepcopy(row) if row else None

    def approval_values(self) -> List[dict]:
        return [copy.deepcopy(a) for a in self._approvals.values()]

    def counter_incr(self, key: str, amount: int = 1) -> int:
        doc_id = _counter_doc_id(key)
        self._counters[doc_id] = self._counters.get(doc_id, 0) + amount
        return self._counters[doc_id]

    def counter_get(self, key: str) -> int:
        return int(self._counters.get(_counter_doc_id(key), 0))

    def audit_put(self, agent_id: str, audit_id: str, row: dict) -> None:
        stored = copy.deepcopy(row)
        stored["id"] = audit_id
        stored["agent_id"] = agent_id
        self._audit[audit_id] = stored

    def audit_get(self, audit_id: str) -> Optional[dict]:
        row = self._audit.get(audit_id)
        return copy.deepcopy(row) if row else None

    def audit_patch(self, audit_id: str, patch: dict) -> bool:
        row = self._audit.get(audit_id)
        if not row:
            return False
        row.update(copy.deepcopy(patch))
        return True

    def audit_delete(self, audit_id: str) -> None:
        self._audit.pop(audit_id, None)

    def audit_values(self, *, agent_id: Optional[str] = None) -> List[dict]:
        rows = list(self._audit.values())
        if agent_id is not None:
            rows = [r for r in rows if r.get("agent_id") == agent_id]
        return [copy.deepcopy(r) for r in rows]

    def settings_get(self) -> dict:
        return dict(self._settings)

    def settings_put(self, settings: dict) -> None:
        self._settings = dict(settings)

    def receipt_put(self, receipt: dict) -> None:
        self._receipts[receipt["id"]] = copy.deepcopy(receipt)

    def receipt_get(self, run_id: str) -> Optional[dict]:
        row = self._receipts.get(run_id)
        return copy.deepcopy(row) if row else None

    def receipt_values(self) -> List[dict]:
        return [copy.deepcopy(r) for r in self._receipts.values()]

    def receipt_prune(self, keep_ids: List[str]) -> None:
        keep = set(keep_ids)
        self._receipts = {k: v for k, v in self._receipts.items() if k in keep}


class DocumentGatewayStorage:
    def __init__(self, documents: DocumentStore) -> None:
        self._doc = documents
        self._lock = threading.RLock()

    def agent_put(self, agent: dict) -> None:
        with self._lock:
            self._doc.put(COL_AGENTS, agent["id"], copy.deepcopy(agent))

    def agent_get(self, agent_id: str) -> Optional[dict]:
        with self._lock:
            row = self._doc.get(COL_AGENTS, agent_id)
            return copy.deepcopy(row) if row else None

    def agent_values(self) -> List[dict]:
        with self._lock:
            return [copy.deepcopy(r) for r in self._doc.query(COL_AGENTS)]

    def agent_delete(self, agent_id: str) -> None:
        with self._lock:
            for doc_id, data in self._doc.iter_collection(COL_AUDIT):
                if (data or {}).get("agent_id") == agent_id:
                    self._doc.delete(COL_AUDIT, doc_id)
            self._doc.delete(COL_AGENTS, agent_id)

    def token_put(self, token_hash: str, agent_id: str) -> None:
        with self._lock:
            self._doc.put(
                COL_TOKENS,
                token_hash,
                {"agent_id": agent_id, "created_at": time.time()},
            )

    def token_get_agent_id(self, token_hash: str) -> Optional[str]:
        with self._lock:
            row = self._doc.get(COL_TOKENS, token_hash)
            if not row:
                return None
            return row.get("agent_id")

    def token_delete(self, token_hash: str) -> None:
        with self._lock:
            self._doc.delete(COL_TOKENS, token_hash)

    def approval_put(self, approval: dict) -> None:
        with self._lock:
            self._doc.put(COL_APPROVALS, approval["id"], copy.deepcopy(approval))

    def approval_get(self, approval_id: str) -> Optional[dict]:
        with self._lock:
            row = self._doc.get(COL_APPROVALS, approval_id)
            return copy.deepcopy(row) if row else None

    def approval_values(self) -> List[dict]:
        with self._lock:
            return [copy.deepcopy(r) for r in self._doc.query(COL_APPROVALS)]

    def counter_incr(self, key: str, amount: int = 1) -> int:
        doc_id = _counter_doc_id(key)
        with self._lock:
            row = self._doc.get(COL_COUNTERS, doc_id) or {}
            new_count = int(row.get("count") or 0) + amount
            self._doc.put(COL_COUNTERS, doc_id, {"count": new_count})
            return new_count

    def counter_get(self, key: str) -> int:
        with self._lock:
            row = self._doc.get(COL_COUNTERS, _counter_doc_id(key)) or {}
            return int(row.get("count") or 0)

    def audit_put(self, agent_id: str, audit_id: str, row: dict) -> None:
        with self._lock:
            stored = copy.deepcopy(row)
            stored["id"] = audit_id
            stored["agent_id"] = agent_id
            self._doc.put(COL_AUDIT, audit_id, stored)

    def audit_get(self, audit_id: str) -> Optional[dict]:
        with self._lock:
            row = self._doc.get(COL_AUDIT, audit_id)
            return copy.deepcopy(row) if row else None

    def audit_patch(self, audit_id: str, patch: dict) -> bool:
        with self._lock:
            row = self._doc.get(COL_AUDIT, audit_id)
            if not row:
                return False
            updated = copy.deepcopy(row)
            updated.update(copy.deepcopy(patch))
            self._doc.put(COL_AUDIT, audit_id, updated)
            return True

    def audit_delete(self, audit_id: str) -> None:
        with self._lock:
            self._doc.delete(COL_AUDIT, audit_id)

    def audit_values(self, *, agent_id: Optional[str] = None) -> List[dict]:
        with self._lock:
            if agent_id is None:
                return [copy.deepcopy(data) for _, data in self._doc.iter_collection(COL_AUDIT)]
            return [
                copy.deepcopy(r)
                for r in self._doc.query(COL_AUDIT, filters=[("agent_id", "==", agent_id)])
            ]

    def settings_get(self) -> dict:
        with self._lock:
            row = self._doc.get(COL_SETTINGS, SETTINGS_DOC_ID)
            return dict(row) if row else {}

    def settings_put(self, settings: dict) -> None:
        with self._lock:
            self._doc.put(COL_SETTINGS, SETTINGS_DOC_ID, dict(settings))

    def receipt_put(self, receipt: dict) -> None:
        with self._lock:
            self._doc.put(COL_AGENT_RUNS, receipt["id"], copy.deepcopy(receipt))

    def receipt_get(self, run_id: str) -> Optional[dict]:
        with self._lock:
            row = self._doc.get(COL_AGENT_RUNS, run_id)
            return copy.deepcopy(row) if row else None

    def receipt_values(self) -> List[dict]:
        with self._lock:
            return [copy.deepcopy(data) for _, data in self._doc.iter_collection(COL_AGENT_RUNS)]

    def receipt_prune(self, keep_ids: List[str]) -> None:
        keep = set(keep_ids)
        with self._lock:
            for doc_id, _ in self._doc.iter_collection(COL_AGENT_RUNS):
                if doc_id not in keep:
                    self._doc.delete(COL_AGENT_RUNS, doc_id)


GatewayStorage = Union[DictGatewayStorage, DocumentGatewayStorage]