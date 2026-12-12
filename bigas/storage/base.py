"""Document and file storage interfaces."""
from __future__ import annotations

import contextlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Iterator, List, Optional, Sequence, Tuple

# Filter: (json_field_path, operator, value). Operators: ==, !=, <, <=, >, >=, in
Filter = Tuple[str, str, Any]


class DocumentStore(ABC):
    @abstractmethod
    def get(self, collection: str, doc_id: str) -> Optional[dict]:
        ...

    @abstractmethod
    def put(self, collection: str, doc_id: str, data: dict) -> None:
        ...

    @abstractmethod
    def delete(self, collection: str, doc_id: str) -> bool:
        ...

    @abstractmethod
    def query(
        self,
        collection: str,
        *,
        filters: Optional[Sequence[Filter]] = None,
        order_by: Optional[str] = None,
        order_desc: bool = False,
        limit: Optional[int] = None,
    ) -> List[dict]:
        ...

    @abstractmethod
    def list_collections(self) -> List[str]:
        ...

    @abstractmethod
    def iter_collection(self, collection: str) -> Iterator[Tuple[str, dict]]:
        ...

    @contextlib.contextmanager
    def transaction(self) -> Iterator[None]:
        """Atomic read/write scope; default is a no-op."""
        yield


class FileStore(ABC):
    @abstractmethod
    def read(self, path: str) -> Optional[bytes]:
        ...

    @abstractmethod
    def write(self, path: str, data: bytes, content_type: Optional[str] = None) -> None:
        ...

    @abstractmethod
    def delete(self, path: str) -> bool:
        ...

    @abstractmethod
    def exists(self, path: str) -> bool:
        ...

    @abstractmethod
    def list(self, prefix: str = "") -> List[str]:
        ...


@dataclass(frozen=True)
class StorageBackend:
    documents: DocumentStore
    files: FileStore
    backend_name: str