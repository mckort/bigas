"""Start/stop the in-process scheduler once per worker."""
from __future__ import annotations

import atexit
import logging
import os
from typing import Optional

from flask import Flask

from bigas.scheduler.config import get_scheduler_mode, running_under_pytest
from bigas.scheduler.runner import SchedulerRunner

logger = logging.getLogger(__name__)

_RUNNER: Optional[SchedulerRunner] = None
_STARTED = False


def start_internal_scheduler(app: Flask) -> None:
    global _RUNNER, _STARTED
    if _STARTED:
        return
    if running_under_pytest():
        return
    mode = get_scheduler_mode()
    if mode != "internal":
        logger.info("BIGAS_SCHEDULER=%s; internal scheduler not started.", mode)
        _STARTED = True
        return
    active = set(app.config.get("BIGAS_ACTIVE_MODULES") or [])
    _RUNNER = SchedulerRunner(active_modules=active)
    _RUNNER.start()
    _STARTED = True
    atexit.register(stop_internal_scheduler)


def stop_internal_scheduler() -> None:
    global _RUNNER
    if _RUNNER is not None:
        _RUNNER.stop()
        _RUNNER = None


def get_scheduler_runner_for_tests() -> Optional[SchedulerRunner]:
    return _RUNNER


def reset_scheduler_lifecycle_for_tests() -> None:
    global _STARTED, _RUNNER
    stop_internal_scheduler()
    _STARTED = False