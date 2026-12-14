"""Discover private plugins under ``BIGAS_PLUGINS_PATH``."""
from __future__ import annotations

import importlib
import logging
import os
import sys
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)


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
    """Insert the plugins directory at the front of ``sys.path``."""
    root = resolve_plugins_path()
    if root is None:
        return None
    root_str = str(root)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    return root


def _active_module_names() -> set[str]:
    from bigas.modules.active import get_active_modules

    return set(get_active_modules())


def register_plugin_eval_use_cases() -> None:
    """Import plugin packages that register eval use cases (after core eval is importable).

    Plugins follow ``BIGAS_MODULES`` the same way core modules do. ``vfa_eval`` is
    skipped when that module is not active.
    """
    root = ensure_plugins_on_sys_path()
    if root is None:
        return
    active = _active_module_names()
    for child in sorted(root.iterdir()):
        if child.name != "vfa_eval" or not (child / "use_cases").is_dir():
            continue
        if child.name not in active:
            continue
        try:
            importlib.import_module("vfa_eval.use_cases.vc_field_assistant")
        except Exception:
            logger.exception("Failed to register vfa_eval use case")


def plugin_eval_pack_directories() -> List[Path]:
    """Extra eval pack folders contributed by active plugin modules."""
    root = resolve_plugins_path()
    if root is None:
        return []
    active = _active_module_names()
    dirs: List[Path] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name not in active:
            continue
        packs = child / "packs"
        if packs.is_dir():
            dirs.append(packs)
    return dirs


def _plugin_submodule_on_disk(
    root: Optional[Path], plugin_name: str, submodule: str
) -> bool:
    """True when the plugin tree contains ``submodule``.py or a package."""
    if root is None:
        return False
    base = root / plugin_name
    if not base.is_dir():
        return False
    parts = [part for part in submodule.split(".") if part]
    if not parts:
        return False
    rel = Path(*parts)
    return (base / rel.with_suffix(".py")).is_file() or (
        base / rel / "__init__.py"
    ).is_file()


def _unexpected_plugin_import_error(
    root: Optional[Path],
    plugin_name: str,
    submodule: str,
    exc: ImportError,
) -> bool:
    """True when an installed plugin failed to import, not when it is absent."""
    if root is None or not (root / plugin_name).is_dir():
        return False
    if _plugin_submodule_on_disk(root, plugin_name, submodule):
        return True
    missing = getattr(exc, "name", None) or ""
    dotted = f"{plugin_name}.{submodule}"
    if missing in {plugin_name, dotted}:
        return False
    return True


def import_plugin_submodule(plugin_name: str, submodule: str):
    """Import ``plugin_name.submodule`` after ``ensure_plugins_on_sys_path``.

    Returns ``None`` when the plugin is not installed. Import failures inside an
    installed plugin are logged instead of being treated as "not installed".
    """
    root = ensure_plugins_on_sys_path()
    dotted = f"{plugin_name}.{submodule}"
    try:
        return importlib.import_module(dotted)
    except ImportError as exc:
        if _unexpected_plugin_import_error(root, plugin_name, submodule, exc):
            logger.exception("Failed to import installed plugin %s", dotted)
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


def log_loaded_plugins() -> None:
    """Emit an INFO log of plugin module names discovered under the plugins root."""
    dirs = list_plugin_manifest_dirs()
    if not dirs:
        logger.info("Loaded plugins: none")
        return
    from bigas.modules.registry import ManifestValidationError, load_manifest

    loaded: List[str] = []
    invalid: List[str] = []
    for directory in dirs:
        try:
            manifest = load_manifest(directory / "module.yaml")
            loaded.append(manifest.name)
        except ManifestValidationError:
            invalid.append(directory.name)
    logger.info(
        "Loaded plugins: %s",
        ", ".join(sorted(loaded)) if loaded else "none",
    )
    if invalid:
        logger.info(
            "Invalid plugin manifests: %s",
            ", ".join(sorted(invalid)),
        )
