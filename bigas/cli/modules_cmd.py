"""``python -m bigas modules list|enable|disable``."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from bigas.cli.active_modules import active_module_names
from bigas.cli.env_editor import (
    ensure_module_placeholders,
    env_values_from_path,
    get_bigas_modules_from_text,
    read_env_text,
    set_bigas_modules_in_text,
    write_env_text,
)
from bigas.modules.registry import get_module, load_all_manifests


def _merged_env(env_path: Path) -> dict:
    file_vals = env_values_from_path(env_path)
    return {**file_vals, **{k: v for k, v in os.environ.items() if k not in file_vals}}


def _load_env_into_process(path: Path) -> None:
    if path.is_file():
        from dotenv import load_dotenv

        load_dotenv(path, override=True)


def _current_module_list(env_path: Path) -> list[str]:
    text = read_env_text(env_path)
    from_file = get_bigas_modules_from_text(text)
    if from_file:
        return from_file
    merged = _merged_env(env_path)
    raw = (merged.get("BIGAS_MODULES") or "").strip()
    if raw and raw.lower() != "all":
        return [p.strip() for p in raw.split(",") if p.strip()]
    return sorted(load_all_manifests().keys())


def run_modules_list(*, env_path: Path, as_json: bool) -> int:
    _load_env_into_process(env_path)
    active_set = set(active_module_names(_merged_env(env_path)))

    rows = []
    for name in sorted(load_all_manifests().keys()):
        manifest = get_module(name)
        rows.append(
            {
                "name": name,
                "title": manifest.title,
                "active": name in active_set,
            }
        )

    if as_json:
        print(json.dumps({"modules": rows}, indent=2))
    else:
        for row in rows:
            flag = "on" if row["active"] else "off"
            print(f"  {row['name']}: {flag} — {row['title']}")
    return 0


def run_modules_enable(*, env_path: Path, name: str, dry_run: bool = False) -> int:
    name = name.strip()
    try:
        manifest = get_module(name)
    except KeyError:
        print(f"Unknown module {name!r}.", file=sys.stderr)
        return 2

    text = read_env_text(env_path)
    current = _current_module_list(env_path)
    if name not in current:
        current = sorted(set(current) | {name})
        text = set_bigas_modules_in_text(text, current)

    text, placeholders = ensure_module_placeholders(text, manifest)

    if not dry_run:
        write_env_text(env_path, text)

    already = len(placeholders.already_present)
    added = list(placeholders.added)
    parts = [f"Module {name!r} enabled."]
    if already:
        parts.append(f"{already} variable(s) already in .env")
    if added:
        parts.append(f"{len(added)} added: {', '.join(added)}")
    parts.append("Paste required values into .env (values are never printed here).")
    print(" ".join(parts))
    return 0


def run_modules_disable(*, env_path: Path, name: str, dry_run: bool = False) -> int:
    name = name.strip()
    if name not in load_all_manifests():
        print(f"Unknown module {name!r}.", file=sys.stderr)
        return 2

    text = read_env_text(env_path)
    current = _current_module_list(env_path)

    if name not in current:
        print(f"Module {name!r} is not active.")
        return 0

    current = [m for m in current if m != name]
    text = set_bigas_modules_in_text(text, current)
    if not dry_run:
        write_env_text(env_path, text)
    print(f"Module {name!r} disabled. Existing .env values were left unchanged.")
    return 0