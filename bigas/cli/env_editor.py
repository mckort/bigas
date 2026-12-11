"""Safe read/write helpers for ``.env`` (comments preserved, secrets never echoed)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Set, Tuple

from bigas.modules.registry import EnvVarDeclaration, ModuleManifest, _ENV_SECTIONS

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


def parse_csv_modules(raw: str) -> List[str]:
    return [part.strip() for part in (raw or "").split(",") if part.strip()]


def get_bigas_modules_from_text(text: str) -> List[str]:
    for line in text.splitlines():
        key = _parse_key_from_line(line)
        if key == "BIGAS_MODULES":
            stripped = line.strip()
            _, _, value = stripped.partition("=")
            return parse_csv_modules(value)
    return []


def _format_bigas_modules(modules: Iterable[str]) -> str:
    return ",".join(sorted({m.strip() for m in modules if m.strip()}, key=str.lower))


def set_bigas_modules_in_text(text: str, modules: List[str]) -> str:
    """Set or append ``BIGAS_MODULES=`` without touching other lines."""
    formatted = _format_bigas_modules(modules)
    lines = text.splitlines()
    replaced = False
    for i, line in enumerate(lines):
        key = _parse_key_from_line(line)
        if key == "BIGAS_MODULES":
            lines[i] = f"BIGAS_MODULES={formatted}"
            replaced = True
            break
    if not replaced:
        if lines and lines[-1].strip():
            lines.append("")
        if not lines or not any(l.strip() for l in lines):
            lines = ["# Bigas module toggles (python -m bigas modules ...)"]
        lines.append(f"BIGAS_MODULES={formatted}")
    out = "\n".join(lines)
    return out + ("\n" if out else "")


def _placeholder_block(decl: EnvVarDeclaration) -> List[str]:
    lines: List[str] = []
    hint = decl.help or decl.where_to_get
    if hint:
        lines.append(f"# {hint}")
    elif decl.example:
        lines.append(f"# example: {decl.example}")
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
    from dotenv import dotenv_values

    if not path.is_file():
        return {}
    return {k: (v or "") for k, v in dotenv_values(path).items()}