"""Storage-backed single-run locks for scheduled jobs."""
from __future__ import annotations

import fcntl
import json
import os
import re
import threading
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

_SAFE = re.compile(r"[^a-zA-Z0-9._-]+")


def _sanitize_segment(value: str) -> str:
    cleaned = _SAFE.sub("_", (value or "").strip())
    return cleaned[:200] or "job"


class SchedulerLock(ABC):
    @abstractmethod
    def acquire(self, job_id: str, bucket: str, *, ttl_seconds: int = 1800) -> bool:
        """Return True if this instance owns the run for ``bucket``."""

    def release(self, job_id: str, bucket: str) -> None:
        """Optional early release; default no-op (TTL expires the lease)."""


class FileSchedulerLock(SchedulerLock):
    def __init__(self, root: str | Path) -> None:
        self._root = Path(root).expanduser()
        self._root.mkdir(parents=True, exist_ok=True)
        self._thread_guard = threading.Lock()

    def _path(self, job_id: str, bucket: str) -> Path:
        name = f"{_sanitize_segment(job_id)}_{_sanitize_segment(bucket)}.lock"
        return self._root / name

    def _read_meta(self, path: Path) -> Optional[Dict[str, Any]]:
        try:
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except (OSError, json.JSONDecodeError):
            return None

    def _is_expired(self, path: Path, now: datetime) -> bool:
        meta = self._read_meta(path)
        if not meta:
            return True
        exp_raw = meta.get("expires_at")
        if not exp_raw:
            return True
        try:
            expires = datetime.fromisoformat(str(exp_raw).replace("Z", "+00:00"))
        except ValueError:
            return True
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        return now >= expires.astimezone(timezone.utc)

    def _try_create(self, path: Path, payload: Dict[str, Any]) -> bool:
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        try:
            fd = os.open(path, flags, 0o600)
        except FileExistsError:
            return False
        try:
            os.write(fd, json.dumps(payload).encode("utf-8"))
        finally:
            os.close(fd)
        try:
            with path.open("r+") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        return True

    def acquire(self, job_id: str, bucket: str, *, ttl_seconds: int = 1800) -> bool:
        path = self._path(job_id, bucket)
        now = datetime.now(timezone.utc)
        expires = now + timedelta(seconds=ttl_seconds)
        payload = {
            "job_id": job_id,
            "bucket": bucket,
            "locked_at": now.isoformat().replace("+00:00", "Z"),
            "expires_at": expires.isoformat().replace("+00:00", "Z"),
            "pid": os.getpid(),
        }
        with self._thread_guard:
            if self._try_create(path, payload):
                return True
            if self._is_expired(path, now):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    return False
                return self._try_create(path, payload)
            return False

    def release(self, job_id: str, bucket: str) -> None:
        path = self._path(job_id, bucket)
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def default_scheduler_lock() -> SchedulerLock:
    from bigas.scheduler.config import scheduler_data_dir

    root = Path(scheduler_data_dir()) / "locks"
    return FileSchedulerLock(root)