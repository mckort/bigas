"""Resolve which Bigas modules are active from ``BIGAS_MODULES`` / ``BIGAS_FEATURES``."""
from __future__ import annotations

import logging
import os
from typing import AbstractSet, FrozenSet, Iterable, Optional, Set

from bigas.modules.registry import EXPECTED_MODULE_NAMES, load_all_manifests

logger = logging.getLogger(__name__)

_LEGACY_FEATURE_ALIASES = {
    "marketing": "marketing",
    "objectives": "product",
    "outreach": "outreach",
}


def _all_module_names() -> FrozenSet[str]:
    return frozenset(load_all_manifests().keys())


def _expand_requires(seeds: Iterable[str]) -> Set[str]:
    manifests = load_all_manifests()
    active: Set[str] = set()
    stack = [s.strip() for s in seeds if s and s.strip()]
    while stack:
        name = stack.pop()
        if name not in manifests:
            raise ValueError(f"Unknown Bigas module: {name!r}")
        if name in active:
            continue
        active.add(name)
        for dep in manifests[name].requires:
            if dep not in active:
                stack.append(dep)
    return active


def _parse_seed_tokens(raw: str) -> list[str]:
    text = (raw or "").strip().lower()
    if not text or text == "all":
        return sorted(_all_module_names())
    if text == "core":
        return ["core"]
    names = _all_module_names()
    tokens: list[str] = []
    for part in text.split(","):
        key = part.strip()
        if not key:
            continue
        if key in names:
            tokens.append(key)
            continue
        if key in _LEGACY_FEATURE_ALIASES:
            tokens.append(_LEGACY_FEATURE_ALIASES[key])
            continue
        raise ValueError(f"Unknown Bigas module or feature: {key!r}")
    if not tokens:
        raise ValueError(
            "BIGAS_MODULES lists no modules. "
            "Name at least one module, or unset BIGAS_MODULES."
        )
    return tokens


def modules_from_env(
    *,
    modules_raw: Optional[str] = None,
    features_raw: Optional[str] = None,
) -> FrozenSet[str]:
    """Return the transitive closure of enabled modules."""
    if modules_raw is None:
        modules_raw = os.environ.get("BIGAS_MODULES")
    if features_raw is None:
        features_raw = os.environ.get("BIGAS_FEATURES")

    modules_text = (modules_raw or "").strip()
    features_text = (features_raw or "").strip()

    if modules_text:
        seeds = _parse_seed_tokens(modules_text)
        return frozenset(_expand_requires(seeds))

    if features_text:
        logger.warning(
            "BIGAS_FEATURES is deprecated; use BIGAS_MODULES to disable routes and tools. "
            "With BIGAS_MODULES unset, optional areas still follow BIGAS_FEATURES in the UI."
        )

    return _all_module_names()


def bigas_modules_explicit(
    *,
    modules_raw: Optional[str] = None,
) -> bool:
    """True when ``BIGAS_MODULES`` is set to a non-empty value."""
    if modules_raw is None:
        modules_raw = os.environ.get("BIGAS_MODULES")
    return bool((modules_raw or "").strip())


def active_module_list(active: AbstractSet[str]) -> str:
    return ", ".join(sorted(active))


def validate_expected_modules(active: AbstractSet[str]) -> None:
    extra = set(active) - EXPECTED_MODULE_NAMES
    if extra:
        logger.warning("Active modules include unknown names: %s", sorted(extra))