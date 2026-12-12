"""Scheduler mode and timezone from environment."""
from __future__ import annotations

import os
from typing import Mapping
from zoneinfo import ZoneInfo

_VALID_MODES = frozenset({"internal", "external", "off"})
_DEFAULT_TIMEZONE = "Europe/Stockholm"


def get_scheduler_mode(env: Mapping[str, str] | None = None) -> str:
    """
    Resolve BIGAS_SCHEDULER.

    Explicit values: internal | external | off.
    Default: external when K_SERVICE is set (Cloud Run), else internal.
    """
    source = env if env is not None else os.environ
    raw = (source.get("BIGAS_SCHEDULER") or "").strip().lower()
    if raw:
        if raw not in _VALID_MODES:
            raise ValueError(
                f"BIGAS_SCHEDULER must be one of {sorted(_VALID_MODES)}, got {raw!r}"
            )
        return raw
    if (source.get("K_SERVICE") or "").strip():
        return "external"
    return "internal"


def get_scheduler_timezone(env: Mapping[str, str] | None = None) -> ZoneInfo:
    source = env if env is not None else os.environ
    name = (source.get("BIGAS_SCHEDULER_TIMEZONE") or "").strip() or _DEFAULT_TIMEZONE
    return ZoneInfo(name)


def loopback_port(env: Mapping[str, str] | None = None) -> str:
    source = env if env is not None else os.environ
    return (source.get("PORT") or "8080").strip() or "8080"


def scheduler_data_dir(env: Mapping[str, str] | None = None) -> str:
    source = env if env is not None else os.environ
    return (source.get("BIGAS_DATA_DIR") or "./data").strip() or "./data"


def scheduler_tick_seconds(env: Mapping[str, str] | None = None) -> int:
    source = env if env is not None else os.environ
    raw = (source.get("BIGAS_SCHEDULER_TICK_SECONDS") or "30").strip()
    try:
        value = int(raw)
    except ValueError:
        value = 30
    return max(10, min(value, 300))


def running_under_pytest(env: Mapping[str, str] | None = None) -> bool:
    source = env if env is not None else os.environ
    return bool((source.get("PYTEST_CURRENT_TEST") or "").strip())