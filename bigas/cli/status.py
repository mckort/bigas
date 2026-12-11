"""``python -m bigas setup status`` — machine-readable install state."""
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

from bigas.cli.active_modules import active_module_names
from bigas.cli.env_editor import env_values_from_path
from bigas.modules.registry import ModuleManifest, load_all_manifests
from bigas.setup_check import _PLACEHOLDER_MARKERS

LLM_KEYS = ("OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY")


def _env_configured(name: str, env: Dict[str, str]) -> bool:
    value = (env.get(name) or "").strip()
    if not value:
        return False
    lower = value.lower()
    return not any(marker in lower for marker in _PLACEHOLDER_MARKERS)


# Keys those resolvers read from ``os.environ``. Callers of ``build_status``
# pass an env file; the CLI also loads that file, but direct callers do not.
_AUTH_ENV_KEYS = (
    "CHAT_AUTH_MODE",
    "FIREBASE_PROJECT_ID",
    "GOOGLE_PROJECT_ID",
    "FIREBASE_SERVICE_ACCOUNT_JSON",
    "K_SERVICE",
    "BIGAS_ENV",
)
_STORAGE_ENV_KEYS = (
    "BIGAS_STORAGE_MODE",
    "CHAT_STORAGE_MODE",
    "FIREBASE_PROJECT_ID",
    "GOOGLE_PROJECT_ID",
    "GOOGLE_CLOUD_PROJECT",
    "GCLOUD_PROJECT",
    "GCP_PROJECT",
)


@contextmanager
def _overlay_environ(env: Dict[str, str], keys: Tuple[str, ...]) -> Iterator[None]:
    """Apply ``env`` for ``keys``, then restore the process environment."""
    saved: Dict[str, str | None] = {}
    try:
        for key in keys:
            saved[key] = os.environ.get(key)
            if key in env:
                os.environ[key] = env[key]
            else:
                os.environ.pop(key, None)
        yield
    finally:
        for key, old in saved.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


def _auth_backend_label(env: Dict[str, str]) -> str:
    from bigas.chat.auth import chat_auth_mode

    with _overlay_environ(env, _AUTH_ENV_KEYS):
        mode = (chat_auth_mode() or "").strip().lower()
    if mode == "firebase":
        return "firebase"
    if mode == "dev":
        return "dev_token"
    return mode or "auto"


def _storage_backend_label(env: Dict[str, str]) -> str:
    from bigas.storage_mode import resolved_storage_backend

    with _overlay_environ(env, _STORAGE_ENV_KEYS):
        return resolved_storage_backend()


def _public_url(env: Dict[str, str]) -> str:
    url = (env.get("BIGAS_PUBLIC_URL") or "").strip()
    if url:
        return url.rstrip("/")
    host = (env.get("HOST") or "localhost").strip()
    port = (env.get("PORT") or "8080").strip()
    return f"http://{host}:{port}".rstrip("/")


def _module_env_status(
    manifest: ModuleManifest, env: Dict[str, str]
) -> Dict[str, Any]:
    configured: List[str] = []
    missing_required: List[str] = []
    missing_optional: List[str] = []

    for decl in manifest.env.get("required", []):
        if _env_configured(decl.name, env):
            configured.append(decl.name)
        else:
            missing_required.append(decl.name)

    for section in ("optional", "secrets"):
        for decl in manifest.env.get(section, []):
            if _env_configured(decl.name, env):
                configured.append(decl.name)
            else:
                missing_optional.append(decl.name)

    if missing_required:
        status = "missing_required"
    elif missing_optional:
        status = "partial"
    else:
        status = "ok"

    return {
        "configured": sorted(set(configured)),
        "missing_required": sorted(missing_required),
        "missing_optional": sorted(missing_optional),
        "status": status,
    }


def _next_step(payload: Dict[str, Any], env: Dict[str, str]) -> str:
    if not any(_env_configured(k, env) for k in LLM_KEYS):
        return "Set GEMINI_API_KEY, OPENAI_API_KEY, or ANTHROPIC_API_KEY in .env"

    for name, mod in payload.get("modules", {}).items():
        missing = mod.get("missing_required") or []
        if missing:
            return f"Set {missing[0]} for module {name}"

    storage = payload.get("storage_backend") or ""
    auth = payload.get("auth_backend") or ""
    if storage == "memory" or auth == "dev_token":
        return (
            "For a persistent server: set CHAT_STORAGE_MODE=firestore and "
            "CHAT_AUTH_MODE=firebase, then run python -m bigas doctor"
        )

    url = payload.get("public_url") or ""
    if (
        not url
        or "localhost" in url
        or "127.0.0.1" in url
        or "0.0.0.0" in url
    ):
        return (
            "Deploy and set BIGAS_PUBLIC_URL, then run python scripts/connect_repo.py "
            "for each product repo"
        )

    return "Run python -m bigas doctor to verify the installation"


def _merged_env(env_path: Path) -> Dict[str, str]:
    env_file_values = env_values_from_path(env_path)
    return {
        **env_file_values,
        **{k: v for k, v in os.environ.items() if k not in env_file_values},
    }


def build_status(env_path: Path) -> Dict[str, Any]:
    merged = _merged_env(env_path)

    manifests = load_all_manifests()
    active = active_module_names(merged, manifests=manifests)

    modules_payload: Dict[str, Any] = {}
    for name in active:
        modules_payload[name] = _module_env_status(manifests[name], merged)

    payload: Dict[str, Any] = {
        "active_modules": active,
        "modules": modules_payload,
        "storage_backend": _storage_backend_label(merged),
        "auth_backend": _auth_backend_label(merged),
        "public_url": _public_url(merged),
    }
    payload["next_step"] = _next_step(payload, merged)
    return payload


def run_status(*, env_path: Path, as_json: bool) -> int:
    payload = build_status(env_path)
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        print("Bigas setup status")
        print(f"  Active modules: {', '.join(payload['active_modules']) or '(none)'}")
        print(f"  Storage: {payload['storage_backend']}")
        print(f"  Auth: {payload['auth_backend']}")
        print(f"  Public URL: {payload['public_url']}")
        print(f"  Next: {payload['next_step']}")
    missing_any = any(
        m.get("missing_required") for m in payload["modules"].values()
    )
    merged = _merged_env(env_path)
    if missing_any or not any(_env_configured(k, merged) for k in LLM_KEYS):
        return 1
    return 0