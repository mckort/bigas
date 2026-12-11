"""Resolve which modules are active from ``BIGAS_MODULES``."""
from __future__ import annotations

import os
from typing import Dict, List

from bigas.modules.registry import ModuleManifest, load_all_manifests


def modules_from_raw(
    raw: str | None,
    *,
    key_present: bool,
    manifests: Dict[str, ModuleManifest],
) -> List[str]:
    """Parse ``BIGAS_MODULES`` value.

    - Key absent from env → every known module (backward compatible default).
    - Empty value ``BIGAS_MODULES=`` → no modules.
    - ``all`` / ``none`` → obvious semantics; comma lists are normalized.
    """
    all_names = sorted(manifests.keys())
    if not key_present:
        return all_names

    text = (raw or "").strip()
    if not text:
        return []

    lower = text.lower()
    if lower == "all":
        return all_names
    if lower == "none":
        return []

    names: List[str] = []
    for part in text.split(","):
        part = part.strip().strip('"').strip("'")
        if not part:
            continue
        part_lower = part.lower()
        if part_lower == "all":
            return all_names
        if part_lower == "none":
            return []
        if part in manifests:
            names.append(part)
    return sorted(set(names), key=str.lower)


def active_module_names(
    env: Dict[str, str] | None = None,
    *,
    manifests: Dict[str, ModuleManifest] | None = None,
) -> List[str]:
    modules = load_all_manifests() if manifests is None else manifests
    source = os.environ if env is None else env
    key_present = "BIGAS_MODULES" in source
    raw = source.get("BIGAS_MODULES") if key_present else None
    return modules_from_raw(raw, key_present=key_present, manifests=modules)


def format_bigas_modules_for_env(
    names: List[str], manifests: Dict[str, ModuleManifest] | None = None
) -> str:
    """Serialize a module list for ``.env`` (``none`` / ``all`` / CSV)."""
    modules = load_all_manifests() if manifests is None else manifests
    all_names = sorted(modules.keys())
    cleaned = sorted({n.strip() for n in names if n.strip() in modules}, key=str.lower)
    if not cleaned:
        return "none"
    if set(cleaned) == set(all_names):
        return "all"
    return ",".join(cleaned)