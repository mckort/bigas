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
        # GCS folder placeholders are 0-byte objects whose names end with "/".
        # pathlib strips that slash, so writing one would create a file that
        # blocks every later object under the same prefix.
        if not rel or rel.endswith("/") or ".." in rel.split("/"):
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

    def write(self, path: str, data: bytes, content_type: Optional[str] = None) -> None:
        del content_type  # disk blobs keep type on the attachment record, not the file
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
        walk_root = self._root
        if norm:
            if ".." in norm.split("/"):
                raise ValueError(f"invalid file prefix {prefix!r}")
            probe = (self._root / norm).resolve()
            if os.path.commonpath([str(self._root), str(probe)]) != str(self._root):
                raise ValueError(f"file prefix escapes storage root: {prefix!r}")
            scoped = self._prefix_walk_dir(norm)
            if scoped is None:
                return []
            walk_root = scoped
        if not walk_root.is_dir():
            return []
        out: List[str] = []
        for child in walk_root.rglob("*"):
            if not child.is_file():
                continue
            rel = child.relative_to(self._root).as_posix()
            if norm and not rel.startswith(norm):
                continue
            out.append(rel)
        return sorted(out)

    def _prefix_walk_dir(self, norm: str) -> Optional[Path]:
        """Deepest directory that can contain matches for a string prefix.

        A prefix without a slash can match several top-level names
        (``att`` matches ``attachments`` and ``attachments-old``), so the walk
        stays at the storage root. A slash means every match lives under the
        parent directory.
        """
        if norm.endswith("/"):
            rel_dir = norm.rstrip("/")
        elif "/" in norm:
            rel_dir = norm.rsplit("/", 1)[0]
        else:
            rel_dir = ""
        if not rel_dir:
            return self._root
        directory = (self._root / rel_dir).resolve()
        if not directory.is_dir():
            return None
        return directory