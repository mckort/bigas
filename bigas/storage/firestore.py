"""Firestore document store adapter."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator, List, Optional, Sequence, Tuple

from bigas.storage.base import DocumentStore, Filter


class FirestoreDocumentStore(DocumentStore):
    def __init__(self, project_id: str) -> None:
        from google.cloud import firestore

        self._firestore = firestore
        self._db = firestore.Client(project=project_id or None)

    def get(self, collection: str, doc_id: str) -> Optional[dict]:
        snap = self._db.collection(collection).document(doc_id).get()
        return snap.to_dict() if snap.exists else None

    def put(self, collection: str, doc_id: str, data: dict) -> None:
        self._db.collection(collection).document(doc_id).set(data)

    def delete(self, collection: str, doc_id: str) -> bool:
        ref = self._db.collection(collection).document(doc_id)
        snap = ref.get()
        if not snap.exists:
            return False
        ref.delete()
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
        query = self._db.collection(collection)
        for field, op, value in filters or []:
            query = query.where(field, op, value)
        if order_by:
            direction = (
                self._firestore.Query.DESCENDING if order_desc else self._firestore.Query.ASCENDING
            )
            query = query.order_by(order_by, direction=direction)
        if limit is not None:
            query = query.limit(int(limit))
        return [snap.to_dict() for snap in query.stream() if snap.exists]

    def list_collections(self) -> List[str]:
        return [c.id for c in self._db.collections()]

    def iter_collection(self, collection: str) -> Iterator[Tuple[str, dict]]:
        for snap in self._db.collection(collection).stream():
            if snap.exists:
                yield snap.id, snap.to_dict() or {}

    def iter_migration_documents(self) -> Iterator[Tuple[str, str, dict]]:
        """Yield documents for storage_sync, including gateway_audit subcollections."""
        for coll in self.list_collections():
            if coll == "gateway_audit":
                continue
            for doc_id, data in self.iter_collection(coll):
                yield coll, doc_id, data
        query = self._db.collection_group("gateway_audit")
        for snap in query.stream():
            if not snap.exists:
                continue
            data = dict(snap.to_dict() or {})
            parent = snap.reference.parent
            agent_parent = parent.parent if parent is not None else None
            agent_id = agent_parent.id if agent_parent is not None else ""
            if agent_id and not data.get("agent_id"):
                data["agent_id"] = agent_id
            yield "gateway_audit", snap.id, data

    def put_migration_document(self, collection: str, doc_id: str, data: dict) -> None:
        if collection == "gateway_audit":
            agent_id = str(data.get("agent_id") or "").strip()
            if not agent_id:
                raise ValueError("gateway_audit document requires agent_id for Firestore import")
            self._db.collection("gateway_agents").document(agent_id).collection(
                "gateway_audit"
            ).document(doc_id).set(data)
            return
        self.put(collection, doc_id, data)

    def migration_document_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for collection, _doc_id, _data in self.iter_migration_documents():
            counts[collection] = counts.get(collection, 0) + 1
        return counts

    @contextmanager
    def transaction(self) -> Iterator[None]:
        # Domain stores use Firestore transactions per operation today.
        yield