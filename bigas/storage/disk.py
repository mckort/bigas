"""Local disk file store under BIGAS_DATA_DIR/files."""
from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional

from bigas.storage.base import FileStore


class DiskFileStore(FileStore):
    def __init__(self, root: Path) -> None:
        self._root = Path(root).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def _resolve(self, path: str) -> Path:
        rel = (path or "").strip().lstrip("/").replace("\\", "/")
        if not rel or ".." in rel.split("/"):
            raise ValueError(f"invalid file path {path!r}")
        target = (self._root / rel).resolve()
        if os.path.commonpath([str(self._root), str(target)]) != str(self._root):
            raise ValueError(f"file path escapes storage root: {path!r}")
        return target

    def read(self, path: str) -> Optional[bytes]:
        target = self._resolve(path)
        if not target.is_file():
            return None
        return target.read_bytes()

    def write(self, path: str, data: bytes) -> None:
        target = self._resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def delete(self, path: str) -> bool:
        target = self._resolve(path)
        if not target.exists():
            return False
        target.unlink()
        return True

    def exists(self, path: str) -> bool:
        target = self._resolve(path)
        return target.is_file()

    def list(self, prefix: str = "") -> List[str]:
        norm = (prefix or "").strip().lstrip("/").replace("\\", "/")
        if norm:
            if ".." in norm.split("/"):
                raise ValueError(f"invalid file prefix {prefix!r}")
            probe = (self._root / norm).resolve()
            if os.path.commonpath([str(self._root), str(probe)]) != str(self._root):
                raise ValueError(f"file prefix escapes storage root: {prefix!r}")
        out: List[str] = []
        if norm:
            for child in self._root.rglob("*"):
                if not child.is_file():
                    continue
                rel = child.relative_to(self._root).as_posix()
                if rel.startswith(norm):
                    out.append(rel)
        else:
            for child in self._root.rglob("*"):
                if child.is_file():
                    out.append(child.relative_to(self._root).as_posix())
        return sorted(out)