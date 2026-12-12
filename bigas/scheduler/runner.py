"""Background loop that fires module manifest schedules."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import AbstractSet, Callable, Optional, Set, Tuple

import requests

from bigas.heartbeats import _cron_matches, cron_next_after
from bigas.scheduler.config import (
    get_scheduler_timezone,
    loopback_port,
    scheduler_tick_seconds,
)
from bigas.scheduler.lock import SchedulerLock, default_scheduler_lock
from bigas.scheduler.schedules import RunnableSchedule, runnable_schedules_for_modules

logger = logging.getLogger(__name__)


def _loopback_url(path: str, port: str) -> str:
    normalized = path if path.startswith("/") else f"/{path}"
    return f"http://127.0.0.1:{port}{normalized}"


def _dispatch_auth_header() -> Tuple[str, str]:
    from bigas.core.settings import get_core_config

    keys_raw = (get_core_config().bigas_access_keys or "").strip()
    for piece in keys_raw.split(","):
        key = piece.strip()
        if key:
            header = (get_core_config().bigas_access_header or "X-Bigas-Access-Key").strip()
            return header, key
    cron_secret = (get_core_config().cron_secret or "").strip()
    if cron_secret:
        return "X-Bigas-Access-Key", cron_secret
    return "X-Bigas-Access-Key", ""


class SchedulerRunner:
    def __init__(
        self,
        *,
        active_modules: AbstractSet[str],
        lock: Optional[SchedulerLock] = None,
        load_schedules: Optional[Callable[[AbstractSet[str]], Tuple[RunnableSchedule, ...]]] = None,
        tick_seconds: Optional[int] = None,
        port: Optional[str] = None,
    ) -> None:
        self._active_modules = set(active_modules)
        self._lock = lock or default_scheduler_lock()
        self._load = load_schedules or self._default_load
        self._tick_seconds = tick_seconds if tick_seconds is not None else scheduler_tick_seconds()
        self._port = port or loopback_port()
        self._tz = get_scheduler_timezone()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._fired: Set[Tuple[str, str]] = set()
        self._fired_guard = threading.Lock()
        self._schedules: Tuple[RunnableSchedule, ...] = ()

    @staticmethod
    def _default_load(active_modules: AbstractSet[str]) -> Tuple[RunnableSchedule, ...]:
        return runnable_schedules_for_modules(active_modules)

    def schedules(self) -> Tuple[RunnableSchedule, ...]:
        if not self._schedules:
            self._schedules = self._load(self._active_modules)
        return self._schedules

    def refresh_schedules(self) -> None:
        self._schedules = self._load(self._active_modules)

    def next_runs(self, *, after: Optional[datetime] = None) -> Dict[str, datetime]:
        ref = after or datetime.now(timezone.utc)
        out: Dict[str, datetime] = {}
        for item in self.schedules():
            try:
                nxt = cron_next_after(item.cron, self._tz, ref)
                out[item.job_id] = nxt
            except ValueError:
                continue
        return out

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        loaded = self.schedules()
        logger.info(
            "Internal scheduler: %s manifest job(s), tick every %ss, timezone %s",
            len(loaded),
            self._tick_seconds,
            self._tz.key,
        )
        for item in loaded:
            try:
                nxt = cron_next_after(
                    item.cron,
                    self._tz,
                    datetime.now(timezone.utc),
                )
                logger.info(
                    "Scheduled %s (%s) cron=%s next=%s",
                    item.job_id,
                    item.path,
                    item.cron,
                    nxt.isoformat(),
                )
            except ValueError:
                logger.warning(
                    "Skipping invalid cron for %s (%s): %r",
                    item.job_id,
                    item.path,
                    item.cron,
                )
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="bigas-scheduler",
            daemon=True,
        )
        self._thread.start()

    def stop(self, *, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=timeout)
            self._thread = None

    def _mark_fired(self, job_id: str, bucket: str) -> bool:
        key = (job_id, bucket)
        with self._fired_guard:
            if key in self._fired:
                return False
            self._fired.add(key)
            return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:
                logger.exception("Internal scheduler tick failed")
            self._stop.wait(self._tick_seconds)

    def _tick(self) -> None:
        now_local = datetime.now(self._tz).replace(second=0, microsecond=0)
        bucket = now_local.strftime("%Y%m%d%H%M")
        for item in self.schedules():
            try:
                if not _cron_matches(item.cron, now_local):
                    continue
            except Exception:
                logger.warning(
                    "Invalid cron %r for job %s (%s)",
                    item.cron,
                    item.job_id,
                    item.path,
                    exc_info=True,
                )
                continue
            if not self._mark_fired(item.job_id, bucket):
                continue
            if not self._lock.acquire(item.job_id, bucket):
                continue
            threading.Thread(
                target=self._dispatch,
                args=(item,),
                name=f"bigas-scheduler-{item.job_id}",
                daemon=True,
            ).start()

    def _dispatch(self, item: RunnableSchedule) -> None:
        header_name, secret = _dispatch_auth_header()
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "bigas-core/1.0 (internal-scheduler)",
        }
        if secret:
            headers[header_name] = secret
        url = _loopback_url(item.path, self._port)
        body = dict(item.body) if item.body else {}
        try:
            resp = requests.post(url, json=body, headers=headers, timeout=(10, 900))
            if resp.status_code >= 400:
                logger.warning(
                    "Scheduled job %s POST %s failed: HTTP %s %s",
                    item.job_id,
                    item.path,
                    resp.status_code,
                    resp.text[:500],
                )
            else:
                logger.info(
                    "Scheduled job %s POST %s completed: HTTP %s",
                    item.job_id,
                    item.path,
                    resp.status_code,
                )
        except requests.RequestException as exc:
            logger.warning(
                "Scheduled job %s POST %s error: %s",
                item.job_id,
                item.path,
                exc,
            )