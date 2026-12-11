"""Resolve which modules are active from ``BIGAS_MODULES``."""
from __future__ import annotations

import os
from typing import Dict, List

from bigas.modules.registry import ModuleManifest, load_all_manifests


def active_module_names(
    env: Dict[str, str] | None = None,
    *,
    manifests: Dict[str, ModuleManifest] | None = None,
) -> List[str]:
    """Unset or ``all`` → every known module (backward compatible)."""
    modules = manifests or load_all_manifests()
    source = os.environ if env is None else env
    raw = source.get("BIGAS_MODULES", "")
    text = (raw or "").strip()
    if not text or text.lower() == "all":
        return sorted(modules.keys())
    names = [part.strip() for part in text.split(",") if part.strip()]
    return [n for n in names if n in modules]