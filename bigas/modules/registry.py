"""Load and validate per-module ``module.yaml`` manifests."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

import yaml

MODULES_DIR = Path(__file__).resolve().parent
EXPECTED_MODULE_NAMES = frozenset(
    {
        "core",
        "development",
        "product",
        "marketing",
        "finance",
        "social",
        "outreach",
        "eval",
        "gateway",
    }
)

_ENV_SECTIONS = ("required", "optional", "secrets")


@dataclass(frozen=True)
class EnvVarDeclaration:
    name: str
    example: str = ""
    help: str = ""
    where_to_get: str = ""


@dataclass(frozen=True)
class ScheduleDeclaration:
    path: str
    cron: str
    body: Optional[Mapping[str, Any]] = None


_EMPTY_ENV: Mapping[str, Tuple[EnvVarDeclaration, ...]] = MappingProxyType({})


@dataclass(frozen=True)
class ModuleManifest:
    name: str
    title: str
    summary: str
    requires: Tuple[str, ...] = ()
    agents: Tuple[str, ...] = ()
    blueprints: Tuple[str, ...] = ()
    tools: Tuple[str, ...] = ()
    env: Mapping[str, Tuple[EnvVarDeclaration, ...]] = _EMPTY_ENV
    needs_cloud: bool = False
    needs_public_url: bool = False
    schedules: Tuple[ScheduleDeclaration, ...] = ()
    try_prompt: str = ""


class ManifestValidationError(ValueError):
    pass


def _require_mapping(data: Any, context: str) -> Mapping[str, Any]:
    if not isinstance(data, dict):
        got = type(data).__name__
        raise ManifestValidationError(
            f"{context}: expected a mapping, got {got}"
        )
    return data


def _optional_text(data: Mapping[str, Any], key: str) -> str:
    value = data.get(key)
    if value is None:
        return ""
    return str(value)


def _parse_env_var(raw: Any, context: str) -> EnvVarDeclaration:
    data = _require_mapping(raw, context)
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ManifestValidationError(
            f"{context}: env var requires non-empty name"
        )
    return EnvVarDeclaration(
        name=name.strip(),
        example=_optional_text(data, "example"),
        help=_optional_text(data, "help"),
        where_to_get=_optional_text(data, "where_to_get"),
    )


def _parse_env_block(raw: Any) -> Dict[str, List[EnvVarDeclaration]]:
    if raw is None:
        return {key: [] for key in _ENV_SECTIONS}
    block = _require_mapping(raw, "env")
    out: Dict[str, List[EnvVarDeclaration]] = {}
    for section in _ENV_SECTIONS:
        entries = block.get(section, [])
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            raise ManifestValidationError(f"env.{section} must be a list")
        out[section] = [
            _parse_env_var(item, f"env.{section}[{idx}]")
            for idx, item in enumerate(entries)
        ]
    extra = set(block.keys()) - set(_ENV_SECTIONS)
    if extra:
        raise ManifestValidationError(f"env: unknown keys {sorted(extra)}")
    return out


def _parse_schedule(raw: Any, context: str) -> ScheduleDeclaration:
    data = _require_mapping(raw, context)
    path = data.get("path")
    cron = data.get("cron")
    if not isinstance(path, str) or not path.strip():
        raise ManifestValidationError(f"{context}: schedule requires path")
    if not isinstance(cron, str) or not cron.strip():
        raise ManifestValidationError(f"{context}: schedule requires cron")
    body = data.get("body")
    if body is not None and not isinstance(body, dict):
        raise ManifestValidationError(
            f"{context}: schedule body must be a mapping"
        )
    frozen_body = None if body is None else MappingProxyType(dict(body))
    return ScheduleDeclaration(
        path=path.strip(), cron=cron.strip(), body=frozen_body
    )


def _parse_string_list(raw: Any, field_name: str) -> List[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ManifestValidationError(f"{field_name} must be a list")
    out: List[str] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, str) or not item.strip():
            raise ManifestValidationError(
                f"{field_name}[{idx}] must be a non-empty string"
            )
        out.append(item.strip())
    return out


def _parse_bool(raw: Any, field_name: str, default: bool = False) -> bool:
    if raw is None:
        return default
    if not isinstance(raw, bool):
        raise ManifestValidationError(f"{field_name} must be a boolean")
    return raw


def manifest_from_dict(
    data: Mapping[str, Any], *, source: str = ""
) -> ModuleManifest:
    prefix = f"{source}: " if source else ""
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ManifestValidationError(f"{prefix}name is required")
    name = name.strip()
    title = data.get("title")
    summary = data.get("summary")
    if not isinstance(title, str) or not title.strip():
        raise ManifestValidationError(f"{prefix}title is required")
    if not isinstance(summary, str) or not summary.strip():
        raise ManifestValidationError(f"{prefix}summary is required")

    try_prompt = data.get("try", "")
    if try_prompt is None:
        try_prompt = ""
    if not isinstance(try_prompt, str):
        raise ManifestValidationError(f"{prefix}try must be a string")

    raw_schedules = data.get("schedules")
    if raw_schedules is None:
        raw_schedules = []
    if not isinstance(raw_schedules, list):
        raise ManifestValidationError(f"{prefix}schedules must be a list")

    parsed_env = _parse_env_block(data.get("env"))
    return ModuleManifest(
        name=name,
        title=title.strip(),
        summary=summary.strip(),
        requires=tuple(_parse_string_list(data.get("requires"), "requires")),
        agents=tuple(_parse_string_list(data.get("agents"), "agents")),
        blueprints=tuple(
            _parse_string_list(data.get("blueprints"), "blueprints")
        ),
        tools=tuple(_parse_string_list(data.get("tools"), "tools")),
        env=MappingProxyType(
            {section: tuple(decls) for section, decls in parsed_env.items()}
        ),
        needs_cloud=_parse_bool(data.get("needs_cloud"), "needs_cloud"),
        needs_public_url=_parse_bool(
            data.get("needs_public_url"), "needs_public_url"
        ),
        schedules=tuple(
            _parse_schedule(item, f"schedules[{idx}]")
            for idx, item in enumerate(raw_schedules)
        ),
        try_prompt=try_prompt,
    )


def load_manifest(path: Path | str) -> ModuleManifest:
    p = Path(path)
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    if raw is None:
        raise ManifestValidationError(f"{p}: empty manifest")
    manifest = manifest_from_dict(_require_mapping(raw, str(p)), source=str(p))
    folder_name = p.parent.name
    if manifest.name != folder_name:
        raise ManifestValidationError(
            f"{p}: manifest name {manifest.name!r} "
            f"does not match folder {folder_name!r}"
        )
    return manifest


def _validate_tool_uniqueness(modules: Dict[str, ModuleManifest]) -> None:
    owners: Dict[str, str] = {}
    for mod_name, manifest in modules.items():
        for tool in manifest.tools:
            if tool in owners:
                raise ManifestValidationError(
                    f"tool {tool!r} in both {owners[tool]!r} and {mod_name!r}"
                )
            owners[tool] = mod_name


def _validate_dependency_graph(modules: Dict[str, ModuleManifest]) -> None:
    for name, manifest in modules.items():
        for dep in manifest.requires:
            if dep not in modules:
                raise ManifestValidationError(
                    f"module {name!r} requires unknown module {dep!r}"
                )

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> None:
        if node in visited:
            return
        if node in visiting:
            raise ManifestValidationError(
                f"cyclic module dependency involving {node!r}"
            )
        visiting.add(node)
        for dep in modules[node].requires:
            visit(dep)
        visiting.remove(node)
        visited.add(node)

    for mod in modules:
        visit(mod)


def _load_manifests_from_directory(
    root: Path,
    *,
    modules: Dict[str, ModuleManifest],
) -> None:
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith("_"):
            continue
        manifest_path = child / "module.yaml"
        if not manifest_path.is_file():
            continue
        manifest = load_manifest(manifest_path)
        if manifest.name in modules:
            raise ManifestValidationError(
                f"duplicate module name {manifest.name!r}"
            )
        modules[manifest.name] = manifest


def load_all_manifests(
    directory: Path | None = None,
) -> Dict[str, ModuleManifest]:
    root = directory or MODULES_DIR
    modules: Dict[str, ModuleManifest] = {}
    _load_manifests_from_directory(root, modules=modules)
    if directory is None:
        from bigas.plugins.loader import ensure_plugins_on_sys_path

        plugin_root = ensure_plugins_on_sys_path()
        if plugin_root is not None:
            _load_manifests_from_directory(plugin_root, modules=modules)
    _validate_dependency_graph(modules)
    _validate_tool_uniqueness(modules)
    return modules


_CACHE: Optional[Dict[str, ModuleManifest]] = None


def _cached_modules() -> Dict[str, ModuleManifest]:
    global _CACHE
    if _CACHE is None:
        _CACHE = load_all_manifests()
    return _CACHE


def get_module(name: str) -> ModuleManifest:
    modules = _cached_modules()
    key = (name or "").strip()
    if key not in modules:
        raise KeyError(key)
    return modules[key]


def get_tool_module_map() -> Dict[str, str]:
    out: Dict[str, str] = {}
    for mod_name, manifest in _cached_modules().items():
        for tool in manifest.tools:
            if tool in out:
                raise ManifestValidationError(
                    f"tool {tool!r} in both {out[tool]!r} and {mod_name!r}"
                )
            out[tool] = mod_name
    return out


def _plain_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _plain_json(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_plain_json(item) for item in value]
    return value


def _schedule_material(cron: str, body: Optional[Mapping[str, Any]]) -> str:
    cron_s = " ".join((cron or "").split())
    body_s = ""
    if body:
        body_s = json.dumps(
            _plain_json(body),
            separators=(",", ":"),
            default=str,
        )
        if body_s == "{}":
            body_s = ""
    if not cron_s and not body_s:
        return ""
    return f"{cron_s}\n{body_s}"


def _base_schedule_job_id(module_name: str, path: str) -> str:
    from bigas.heartbeats import job_for_path

    known = job_for_path(path)
    if known is not None:
        return known.id
    safe = path.strip("/").replace("/", "-") or "root"
    return f"{module_name}-{safe}"


def schedule_job_id(
    module_name: str,
    path: str,
    cron: str = "",
    body: Optional[Mapping[str, Any]] = None,
) -> str:
    """Stable id for one manifest row.

    With no cron or body, this is the heartbeat id (or ``module-path``).
    Passing cron or body folds them into the id so two rows on the same path
    do not share ``next_runs`` or the single-run lock.
    """
    base = _base_schedule_job_id(module_name, path)
    material = _schedule_material(cron, body)
    if not material:
        return base
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()[:8]
    return f"{base}-{digest}"


def assign_schedule_job_ids(
    entries: Iterable[Tuple[str, ScheduleDeclaration]],
) -> Tuple[str, ...]:
    """One id per row. A path declared once keeps its historical bare id."""
    rows = list(entries)
    bases = [
        _base_schedule_job_id(module_name, decl.path) for module_name, decl in rows
    ]
    counts = Counter(bases)
    seen: Dict[str, int] = {}
    out: List[str] = []
    for (module_name, decl), base in zip(rows, bases):
        if counts[base] == 1:
            job_id = base
        else:
            job_id = schedule_job_id(module_name, decl.path, decl.cron, decl.body)
        if job_id in seen:
            seen[job_id] += 1
            job_id = f"{job_id}-{seen[job_id]}"
        else:
            seen[job_id] = 1
        out.append(job_id)
    return tuple(out)


def get_schedule_declarations(
    active_modules: Iterable[str],
) -> Tuple[Tuple[str, ScheduleDeclaration], ...]:
    """Schedules from enabled module manifests as ``(module_name, declaration)``."""
    manifests = _cached_modules()
    active = {m.strip() for m in active_modules if (m or "").strip()}
    out: List[Tuple[str, ScheduleDeclaration]] = []
    for name in sorted(active):
        manifest = manifests.get(name)
        if manifest is None:
            continue
        for decl in manifest.schedules:
            out.append((name, decl))
    return tuple(out)


def get_all_env_declarations() -> Dict[str, EnvVarDeclaration]:
    merged: Dict[str, EnvVarDeclaration] = {}
    for manifest in _cached_modules().values():
        for section in _ENV_SECTIONS:
            for decl in manifest.env.get(section, []):
                merged.setdefault(decl.name, decl)
    return merged


def iter_manifest_env_names(
    modules: Optional[Iterable[ModuleManifest]] = None,
) -> List[str]:
    names: List[str] = []
    source = modules if modules is not None else _cached_modules().values()
    for manifest in source:
        for section in _ENV_SECTIONS:
            for decl in manifest.env.get(section, []):
                names.append(decl.name)
    return names


def reset_registry_cache_for_tests() -> None:
    global _CACHE
    _CACHE = None


def _cli(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="List or validate Bigas module manifests"
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Validate manifests and exit with status 1 on failure",
    )
    parser.parse_args(argv)
    try:
        # Core manifests only. Plugins: python -m bigas.plugins
        modules = load_all_manifests(MODULES_DIR)
    except ManifestValidationError as exc:
        print(exc, file=sys.stderr)
        return 1
    missing = EXPECTED_MODULE_NAMES - set(modules.keys())
    extra = set(modules.keys()) - EXPECTED_MODULE_NAMES
    if missing or extra:
        print(
            "unexpected modules: missing="
            f"{sorted(missing)} extra={sorted(extra)}",
            file=sys.stderr,
        )
        return 1
    for name in sorted(modules):
        m = modules[name]
        env_count = sum(len(m.env.get(s, [])) for s in _ENV_SECTIONS)
        print(
            f"{name}: tools={len(m.tools)} "
            f"blueprints={len(m.blueprints)} env={env_count}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
