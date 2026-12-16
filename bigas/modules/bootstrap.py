"""Register module blueprints and assemble MCP manifests."""
from __future__ import annotations

import importlib
import logging
from typing import AbstractSet, Callable, Dict, List

from flask import Blueprint, Flask

from bigas.modules.registry import (
    EXPECTED_MODULE_NAMES,
    get_tool_module_map,
    load_all_manifests,
)

logger = logging.getLogger(__name__)

_CHAT_CORE = frozenset(
    {
        "bigas.resources.chat.endpoints:chat_bp",
        "bigas.resources.tickets.endpoints:tickets_bp",
    }
)
_OUTBOUND = "bigas.resources.email.outbound_endpoints:outbound_email_bp"
_CTO_BLUEPRINT = "bigas.resources.cto.endpoints:cto_bp"


def import_blueprint(ref: str) -> Blueprint:
    module_path, symbol = ref.split(":", 1)
    mod = importlib.import_module(module_path)
    return getattr(mod, symbol)


def _chat_enabled() -> bool:
    from bigas.core.settings import get_core_config

    return get_core_config().chat_is_enabled()


def _outbound_enabled() -> bool:
    from bigas.core.settings import get_core_config

    return get_core_config().outbound_email_enabled()


def blueprint_refs_for_modules(active: AbstractSet[str]) -> List[str]:
    manifests = load_all_manifests()
    refs: List[str] = []
    seen: set[str] = set()
    for name in sorted(active):
        manifest = manifests[name]
        for ref in manifest.blueprints:
            if ref in seen:
                continue
            if ref in _CHAT_CORE and not _chat_enabled():
                continue
            if ref == _OUTBOUND and not _outbound_enabled():
                continue
            seen.add(ref)
            refs.append(ref)
    if "finance" in active and "development" not in active and _CTO_BLUEPRINT not in seen:
        refs.append(_CTO_BLUEPRINT)
    return refs


def register_module_blueprints(app: Flask, active: AbstractSet[str]) -> None:
    for ref in blueprint_refs_for_modules(active):
        app.register_blueprint(import_blueprint(ref))
        logger.info("Registered blueprint %s", ref)
    if "core" in active and not _chat_enabled():
        logger.info("CHAT_ENABLED is off; chat and ticket blueprints were skipped.")
    if "outreach" in active and not _outbound_enabled():
        logger.info(
            "ENABLE_OUTBOUND_EMAIL is not set; outreach outbound blueprint was skipped."
        )


def _manifest_loaders(
    active: AbstractSet[str],
) -> List[Callable[[], Dict]]:
    loaders: List[Callable[[], Dict]] = []
    if "marketing" in active:
        from bigas.resources.marketing.endpoints import get_manifest as marketing_manifest

        loaders.append(marketing_manifest)
    if "product" in active:
        from bigas.resources.product.endpoints import get_manifest as product_manifest

        loaders.append(product_manifest)
    if "development" in active or "finance" in active:
        from bigas.resources.cto.endpoints import get_manifest as cto_manifest

        loaders.append(cto_manifest)
    if "development" in active:
        from bigas.resources.devops.endpoints import get_manifest as devops_manifest

        loaders.append(devops_manifest)
        from bigas.resources.cloudflare.endpoints import get_manifest as cloudflare_manifest

        loaders.append(cloudflare_manifest)
    if "core" in active and _chat_enabled():
        from bigas.resources.chat.endpoints import get_manifest as chat_manifest

        loaders.append(chat_manifest)
    if "outreach" in active and _outbound_enabled():
        from bigas.resources.email.outbound_endpoints import get_manifest as outbound_manifest

        loaders.append(outbound_manifest)
    manifests = load_all_manifests()
    for mod_name, manifest in manifests.items():
        if mod_name not in active or mod_name in EXPECTED_MODULE_NAMES:
            continue
        for ref in manifest.blueprints:
            module_path = ref.split(":", 1)[0]
            try:
                mod = importlib.import_module(module_path)
            except Exception:
                logger.exception(
                    "Failed to import plugin blueprint module %s", module_path
                )
                continue
            getter = getattr(mod, "get_manifest", None)
            if callable(getter) and getter not in loaders:
                loaders.append(getter)
    return loaders


def filter_tools_for_modules(tools: List[Dict], active: AbstractSet[str]) -> List[Dict]:
    tool_map = {
        (name or "").strip().lower(): owner
        for name, owner in get_tool_module_map().items()
    }
    filtered: List[Dict] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        name = (tool.get("name") or "").strip().lower()
        owner = tool_map.get(name)
        if owner is None or owner in active:
            filtered.append(tool)
    return filtered


def build_combined_manifest(active: AbstractSet[str]) -> Dict:
    all_tools: List[Dict] = []
    for loader in _manifest_loaders(active):
        try:
            manifest = loader() or {}
        except Exception:
            logger.exception("Failed to build manifest from %s", loader)
            continue
        tools = manifest.get("tools") or []
        if isinstance(tools, list):
            all_tools.extend(tools)
    # BIGAS_FEATURES only hides optional areas in the UI and chat.
    # The external MCP manifest follows the active module set.
    all_tools = filter_tools_for_modules(all_tools, active)
    return {
        "name": "Bigas Modular AI Agent",
        "version": "1.1",
        "description": (
            "A multi-resource AI agent for marketing, product, CTO, and DevOps operations."
        ),
        "tools": all_tools,
    }


def agents_for_modules(active: AbstractSet[str]) -> frozenset[str]:
    manifests = load_all_manifests()
    ids: set[str] = set()
    for name, manifest in manifests.items():
        if name in active:
            ids.update(manifest.agents)
    return frozenset(ids)