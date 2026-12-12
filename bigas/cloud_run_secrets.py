"""Cloud Run secret mounting helpers (Fas 3: --set-secrets, not plain env)."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Set

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS = _REPO_ROOT / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import gen_env  # noqa: E402

CLOUD_RUN_SERVICE = "mcp-marketing"
CLOUD_RUN_REGION = "europe-north1"


def secret_env_names() -> List[str]:
    return gen_env.secret_manager_secret_names()


def plain_secret_env_violations(
    container_env: Sequence[Mapping[str, Any]] | None,
    secret_names: Iterable[str] | None = None,
) -> List[str]:
    """Names that are configured as plain ``value`` instead of Secret Manager refs."""
    if secret_names is None:
        secret_names = secret_env_names()
    allowed = set(secret_names)
    bad: List[str] = []
    for item in container_env or ():
        name = (item.get("name") or "").strip()
        if name not in allowed:
            continue
        if item.get("valueFrom"):
            continue
        if "value" in item:
            bad.append(name)
    return sorted(bad)


def container_env_from_service_describe(payload: Mapping[str, Any]) -> List[Dict[str, Any]]:
    try:
        containers = payload["spec"]["template"]["spec"]["containers"]
        container = containers[0]
        if not isinstance(container, Mapping):
            return []
        env_list = container.get("env") or []
    except (KeyError, IndexError, TypeError, AttributeError):
        return []
    return list(env_list)


def build_set_secrets_pairs(
    env: Mapping[str, str],
    secret_names: Iterable[str] | None = None,
) -> List[str]:
    """Return ``NAME=NAME:latest`` entries for secrets with non-empty values in *env*."""
    if secret_names is None:
        secret_names = secret_env_names()
    names = secret_names
    pairs: List[str] = []
    for name in names:
        val = (env.get(name) or "").strip()
        if val:
            pairs.append(f"{name}={name}:latest")
    return pairs


def filter_plain_env_yaml_line_keys(
    lines: Iterable[str],
    secret_names: Set[str] | None = None,
) -> List[str]:
    """Drop YAML ``KEY: ...`` lines whose keys are Cloud Run secrets."""
    if secret_names is None:
        secret_names = set(secret_env_names())
    secrets = secret_names
    kept: List[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            kept.append(line)
            continue
        key = stripped.split(":", 1)[0].strip()
        if key in secrets:
            continue
        kept.append(line)
    return kept