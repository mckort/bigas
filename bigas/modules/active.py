"""Process-wide cache of resolved active modules."""
from __future__ import annotations

import os
from typing import FrozenSet, Optional

from bigas.modules.resolver import modules_from_env, validate_expected_modules

_ACTIVE: Optional[FrozenSet[str]] = None
_ACTIVE_KEY: Optional[str] = None


def get_active_modules(*, force_refresh: bool = False) -> FrozenSet[str]:
    global _ACTIVE, _ACTIVE_KEY
    key = os.environ.get("BIGAS_MODULES")
    if _ACTIVE is not None and not force_refresh and key == _ACTIVE_KEY:
        return _ACTIVE
    resolved = modules_from_env()
    validate_expected_modules(resolved)
    _ACTIVE = resolved
    _ACTIVE_KEY = key
    return _ACTIVE


def reset_active_modules_for_tests() -> None:
    global _ACTIVE, _ACTIVE_KEY
    _ACTIVE = None
    _ACTIVE_KEY = None
