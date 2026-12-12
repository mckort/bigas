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


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write on scheduler lock")
        view = view[written:]


def _unlock_close(fd: int) -> None:
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    os.close(fd)


class SchedulerLock(ABC):
    @abstractmethod
    def acquire(self, job_id: str, bucket: str, *, ttl_seconds: int = 1800) -> bool:
        """Return True if this instance owns the run for ``bucket``."""

    def release(self, job_id: str, bucket: str) -> None:
        """Optional early release; default no-op (TTL expires the lease)."""

    def prune(self) -> int:
        """Delete expired leases. Default no-op."""
        return 0


class FileSchedulerLock(SchedulerLock):
    def __init__(self, root: str | Path) -> None:
        self._root = Path(root).expanduser()
        self._root.mkdir(parents=True, exist_ok=True)
        self._thread_guard = threading.Lock()

    def _path(self, job_id: str, bucket: str) -> Path:
        name = f"{_sanitize_segment(job_id)}_{_sanitize_segment(bucket)}.lock"
        return self._root / name

    def _payload(
        self,
        job_id: str,
        bucket: str,
        now: datetime,
        ttl_seconds: int,
    ) -> Dict[str, Any]:
        expires = now + timedelta(seconds=ttl_seconds)
        return {
            "job_id": job_id,
            "bucket": bucket,
            "locked_at": now.isoformat().replace("+00:00", "Z"),
            "expires_at": expires.isoformat().replace("+00:00", "Z"),
            "pid": os.getpid(),
        }

    def _read_fd(self, fd: int) -> Optional[Dict[str, Any]]:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            chunks: list[bytes] = []
            while True:
                piece = os.read(fd, 65536)
                if not piece:
                    break
                chunks.append(piece)
            raw = b"".join(chunks)
            if not raw.strip():
                return None
            data = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _meta_expired(self, meta: Optional[Dict[str, Any]], now: datetime) -> bool:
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

    def _fd_expired(self, fd: int, now: datetime) -> bool:
        return self._meta_expired(self._read_fd(fd), now)

    def _write_exclusive(self, tmp: Path, data: bytes) -> bool:
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        try:
            fd = os.open(tmp, flags, 0o600)
        except FileExistsError:
            try:
                tmp.unlink()
            except OSError:
                return False
            try:
                fd = os.open(tmp, flags, 0o600)
            except OSError:
                return False
        try:
            _write_all(fd, data)
            os.fsync(fd)
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass
            return False
        finally:
            os.close(fd)
        return True

    def _try_create(self, path: Path, payload: Dict[str, Any]) -> bool:
        """Publish a complete lock file. The name appears only after the write."""
        data = json.dumps(payload).encode("utf-8")
        tmp = path.with_name(
            f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        if not self._write_exclusive(tmp, data):
            return False
        linked = False
        try:
            os.link(tmp, path)
            linked = True
        except OSError:
            linked = False
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        return linked

    def _rewrite(self, fd: int, payload: Dict[str, Any]) -> None:
        data = json.dumps(payload).encode("utf-8")
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        _write_all(fd, data)
        os.fsync(fd)

    def _reclaim_expired(
        self,
        path: Path,
        payload: Dict[str, Any],
        now: datetime,
    ) -> bool:
        """Take an expired lease without unlinking a live inode.

        The flock is held across the read-and-rewrite decision. Losing
        LOCK_NB means another process is deciding; that is not ownership.
        """
        try:
            fd = os.open(path, os.O_RDWR)
        except FileNotFoundError:
            return False
        except OSError:
            return False
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return False
            if os.fstat(fd).st_nlink == 0:
                return False
            if not self._fd_expired(fd, now):
                return False
            self._rewrite(fd, payload)
            if os.fstat(fd).st_nlink == 0:
                return False
            return True
        finally:
            _unlock_close(fd)

    def acquire(self, job_id: str, bucket: str, *, ttl_seconds: int = 1800) -> bool:
        path = self._path(job_id, bucket)
        now = datetime.now(timezone.utc)
        payload = self._payload(job_id, bucket, now, ttl_seconds)
        with self._thread_guard:
            if self._try_create(path, payload):
                return True
            if self._reclaim_expired(path, payload, now):
                return True
            if not path.exists():
                return self._try_create(path, payload)
            return False

    def release(self, job_id: str, bucket: str) -> None:
        path = self._path(job_id, bucket)
        with self._thread_guard:
            self._unlink_locked(path)

    def _unlink_locked(self, path: Path) -> bool:
        try:
            fd = os.open(path, os.O_RDWR)
        except FileNotFoundError:
            return False
        except OSError:
            return False
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except OSError:
                return False
            try:
                path.unlink()
            except OSError:
                return False
            return True
        finally:
            _unlock_close(fd)

    def prune(self, *, now: Optional[datetime] = None) -> int:
        current = now or datetime.now(timezone.utc)
        removed = 0
        with self._thread_guard:
            for path in list(self._root.glob("*.lock")):
                if self._unlink_if_expired(path, current):
                    removed += 1
        return removed

    def _unlink_if_expired(self, path: Path, now: datetime) -> bool:
        try:
            fd = os.open(path, os.O_RDWR)
        except FileNotFoundError:
            return False
        except OSError:
            return False
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return False
            if os.fstat(fd).st_nlink == 0:
                return False
            if not self._fd_expired(fd, now):
                return False
            try:
                path.unlink()
            except OSError:
                return False
            return True
        finally:
            _unlock_close(fd)


def default_scheduler_lock() -> SchedulerLock:
    from bigas.scheduler.config import scheduler_data_dir

    root = Path(scheduler_data_dir()) / "locks"
    return FileSchedulerLock(root)
