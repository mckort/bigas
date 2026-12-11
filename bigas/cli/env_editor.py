"""Safe read/write helpers for ``.env`` (comments preserved, secrets never echoed)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Dict, List, Set, Tuple

from dotenv import dotenv_values

from bigas.cli.active_modules import format_bigas_modules_for_env, modules_from_raw
from bigas.modules.registry import EnvVarDeclaration, ModuleManifest, _ENV_SECTIONS, load_all_manifests

_EXPORT_PREFIX = re.compile(r"^export\s+", re.IGNORECASE)


def _parse_key_from_line(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    left = stripped.split("=", 1)[0].strip()
    left = _EXPORT_PREFIX.sub("", left).strip()
    return left or None


def env_keys_in_text(text: str) -> Set[str]:
    """Names that already appear as assignment lines (commented lines do not count)."""
    keys: Set[str] = set()
    for line in text.splitlines():
        key = _parse_key_from_line(line)
        if key:
            keys.add(key)
    return keys


def read_env_text(path: Path) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8")


def write_env_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if text and not text.endswith("\n"):
        text += "\n"
    path.write_text(text, encoding="utf-8")


def bigas_modules_assignment_in_text(text: str) -> Tuple[bool, str | None]:
    """Whether ``BIGAS_MODULES`` appears in ``text``, and its parsed value (dotenv rules)."""
    if not text.strip():
        return False, None
    vals = dotenv_values(stream=StringIO(text))
    if "BIGAS_MODULES" not in vals:
        return False, None
    return True, vals.get("BIGAS_MODULES") or ""


def get_bigas_modules_from_text(text: str) -> List[str]:
    """Effective active modules implied by ``BIGAS_MODULES`` lines in ``text`` only."""
    present, raw = bigas_modules_assignment_in_text(text)
    manifests = load_all_manifests()
    if not present:
        return []
    return modules_from_raw(raw, key_present=True, manifests=manifests)


def set_bigas_modules_in_text(text: str, modules: List[str]) -> str:
    """Set a single ``BIGAS_MODULES=`` line (drops duplicate assignments)."""
    formatted = format_bigas_modules_for_env(modules)
    lines = [
        line for line in text.splitlines() if _parse_key_from_line(line) != "BIGAS_MODULES"
    ]
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and lines[-1].strip():
        lines.append("")
    if not lines or not any(line.strip() for line in lines):
        lines = ["# Bigas module toggles (python -m bigas modules ...)"]
    lines.append(f"BIGAS_MODULES={formatted}")
    out = "\n".join(lines)
    return out + ("\n" if out else "")


def _commented_lines(prefix: str, text: str) -> List[str]:
    """Prefix every line so a multiline manifest string stays inside comments."""
    return [f"{prefix}{line}" for line in text.splitlines()]


def _placeholder_block(decl: EnvVarDeclaration) -> List[str]:
    lines: List[str] = []
    hint = decl.help or decl.where_to_get
    if hint:
        lines.extend(_commented_lines("# ", hint))
    elif decl.example:
        lines.extend(_commented_lines("# example: ", decl.example))
    lines.append(f"{decl.name}=")
    return lines


@dataclass(frozen=True)
class PlaceholderResult:
    already_present: Tuple[str, ...]
    added: Tuple[str, ...]


def ensure_module_placeholders(
    text: str, manifest: ModuleManifest
) -> Tuple[str, PlaceholderResult]:
    """Append comment-annotated empty keys for vars not already in the file."""
    present = env_keys_in_text(text)
    already: List[str] = []
    to_add: List[EnvVarDeclaration] = []
    for section in _ENV_SECTIONS:
        for decl in manifest.env.get(section, []):
            if decl.name in present:
                already.append(decl.name)
            else:
                to_add.append(decl)

    if not to_add:
        return text, PlaceholderResult(tuple(sorted(already)), ())

    lines = text.splitlines()
    if lines and lines[-1].strip():
        lines.append("")
    lines.append(f"# Module {manifest.name} ({manifest.title})")
    for decl in to_add:
        lines.extend(_placeholder_block(decl))

    out = "\n".join(lines) + "\n"
    return out, PlaceholderResult(
        tuple(sorted(already)), tuple(d.name for d in to_add)
    )


def env_values_from_path(path: Path) -> Dict[str, str]:
    if not path.is_file():
        return {}
    return {k: (v or "") for k, v in dotenv_values(path).items()}