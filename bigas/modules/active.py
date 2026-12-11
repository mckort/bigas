"""Process-wide cache of resolved active modules."""
from __future__ import annotations

from typing import FrozenSet, Optional

from bigas.modules.resolver import modules_from_env, validate_expected_modules

_ACTIVE: Optional[FrozenSet[str]] = None


def get_active_modules(*, force_refresh: bool = False) -> FrozenSet[str]:
    global _ACTIVE
    if _ACTIVE is None or force_refresh:
        resolved = modules_from_env()
        validate_expected_modules(resolved)
        _ACTIVE = resolved
    return _ACTIVE


def reset_active_modules_for_tests() -> None:
    global _ACTIVE
    _ACTIVE = None