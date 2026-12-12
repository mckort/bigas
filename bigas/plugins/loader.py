"""Discover private plugins under ``BIGAS_PLUGINS_PATH``."""
from __future__ import annotations

import importlib
import logging
import os
import sys
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)

_PLUGINS_BOOTSTRAPPED = False


def resolve_plugins_path() -> Optional[Path]:
    """Return the plugins root directory, or ``None`` when plugins are absent."""
    raw = (os.environ.get("BIGAS_PLUGINS_PATH") or "").strip()
    if raw:
        path = Path(raw).expanduser().resolve()
        return path if path.is_dir() else None
    default = Path(__file__).resolve().parents[2] / "plugins"
    if default.is_dir():
        return default.resolve()
    return None


def ensure_plugins_on_sys_path() -> Optional[Path]:
    """Insert the plugins directory on ``sys.path`` and import plugin packages once."""
    global _PLUGINS_BOOTSTRAPPED
    root = resolve_plugins_path()
    if root is None:
        return None
    root_str = str(root)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    _PLUGINS_BOOTSTRAPPED = True
    return root


def register_plugin_eval_use_cases() -> None:
    """Import plugin packages that register eval use cases (after core eval is importable)."""
    root = ensure_plugins_on_sys_path()
    if root is None:
        return
    for child in sorted(root.iterdir()):
        if child.name == "vfa_eval" and (child / "use_cases").is_dir():
            try:
                importlib.import_module("vfa_eval.use_cases.vc_field_assistant")
            except Exception:
                logger.exception("Failed to register vfa_eval use case")


def plugin_eval_pack_directories() -> List[Path]:
    """Extra eval pack folders contributed by loaded plugins."""
    root = resolve_plugins_path()
    if root is None:
        return []
    dirs: List[Path] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        packs = child / "packs"
        if packs.is_dir():
            dirs.append(packs)
    return dirs


def import_plugin_submodule(plugin_name: str, submodule: str):
    """Import ``plugin_name.submodule`` after ``ensure_plugins_on_sys_path``."""
    ensure_plugins_on_sys_path()
    dotted = f"{plugin_name}.{submodule}"
    try:
        return importlib.import_module(dotted)
    except ImportError:
        return None


def list_plugin_manifest_dirs() -> List[Path]:
    root = ensure_plugins_on_sys_path()
    if root is None:
        return []
    out: List[Path] = []
    for child in sorted(root.iterdir()):
        if child.is_dir() and (child / "module.yaml").is_file():
            out.append(child)
    return out