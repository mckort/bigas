"""Optional GPW staging plugin facade for core callers."""
from __future__ import annotations

from typing import Any, Dict, Optional

from bigas.plugins.loader import import_plugin_submodule

_PIPELINE = None


def _pipeline():
    global _PIPELINE
    if _PIPELINE is not None:
        return _PIPELINE
    loaded = import_plugin_submodule("gpw_staging", "pipeline")
    # A miss can be an early import, before the plugin tree is available.
    # Do not cache None or later calls stay disabled for the process.
    if loaded is not None:
        _PIPELINE = loaded
    return loaded


def staging_envs() -> Dict[str, Any]:
    from bigas.resources.devops.staging_catalog import staging_envs as catalog_staging_envs

    return catalog_staging_envs()


def is_gpw_command(text: str) -> bool:
    mod = _pipeline()
    return mod.is_gpw_command(text) if mod else False


def list_gpw_command_shortcuts() -> list:
    mod = _pipeline()
    return mod.list_gpw_command_shortcuts() if mod else []


def staging_stack_answers(env: Any) -> bool:
    mod = _pipeline()
    return mod.staging_stack_answers(env) if mod else False


def post_staging_status(message: str) -> None:
    mod = _pipeline()
    if mod:
        mod.post_staging_status(message)


def poll_gpw(thread_id: str, project_key: Optional[str] = None) -> Dict[str, Any]:
    mod = _pipeline()
    return mod.poll_gpw(thread_id, project_key=project_key) if mod else {}


def pending_gpw_action(thread_id: Optional[str]) -> Optional[Dict[str, Any]]:
    mod = _pipeline()
    return mod.pending_gpw_action(thread_id) if mod else None


def run_gpw_pipeline(*, thread_id: Optional[str], user_message: str) -> Dict[str, Any]:
    mod = _pipeline()
    if not mod:
        return {
            "status": "complete",
            "summary": "GPW staging is not available (install the gpw_staging plugin).",
        }
    return mod.run_gpw_pipeline(thread_id=thread_id, user_message=user_message)


def plugin_loaded() -> bool:
    return _pipeline() is not None
