"""Environment parsing and configuration errors."""
from __future__ import annotations

import json
from typing import Dict, Mapping, Optional


class ConfigurationError(ValueError):
    """Invalid or missing configuration for a Bigas module."""

    def __init__(self, module: str, detail: str) -> None:
        self.module = module
        self.detail = detail
        super().__init__(f"[{module}] {detail}")


class MissingConfigError(ConfigurationError):
    def __init__(self, module: str, var_name: str) -> None:
        super().__init__(
            module, f"Missing required environment variable {var_name!r}"
        )


def require_env(
    env: Mapping[str, str], module: str, var_name: str
) -> str:
    value = str(env.get(var_name) or "").strip()
    if not value:
        raise MissingConfigError(module, var_name)
    return value


def env_text(env: Mapping[str, str], name: str, default: str = "") -> str:
    raw = env.get(name)
    if raw is None:
        return default
    return str(raw)


def parse_bool_env(
    raw: Optional[str], *, default: bool = False
) -> bool:
    if raw is None or not str(raw).strip():
        return default
    token = str(raw).strip().lower()
    if token in ("1", "true", "yes", "on"):
        return True
    if token in ("0", "false", "no", "off"):
        return False
    raise ConfigurationError("core", f"Invalid boolean value {raw!r}")


def parse_int_env(
    raw: Optional[str], *, default: int, module: str = "core", var_name: str = ""
) -> int:
    if raw is None or not str(raw).strip():
        return default
    try:
        return int(str(raw).strip())
    except ValueError as exc:
        label = f" for {var_name!r}" if var_name else ""
        raise ConfigurationError(
            module, f"Invalid integer value {raw!r}{label}"
        ) from exc


def parse_list_env(raw: Optional[str]) -> list[str]:
    if not (raw or "").strip():
        return []
    return [part.strip() for part in str(raw).split(",") if part.strip()]


def parse_mapping_env(
    raw: Optional[str],
    *,
    module: str = "core",
    var_name: str = "",
    default: Optional[Dict[str, str]] = None,
    strict: bool = False,
) -> Dict[str, str]:
    """Parse JSON or comma-separated ``key:value`` / ``key=value`` maps."""
    text = (raw or "").strip()
    if not text:
        return dict(default or {})

    label = f" {var_name!r}" if var_name else ""

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, dict):
        out: Dict[str, str] = {}
        for key, value in parsed.items():
            k = str(key).strip()
            v = str(value).strip()
            if k and v:
                out[k] = v
        if out or not strict:
            return out
        raise ConfigurationError(
            module, f"Invalid mapping{label}: JSON object has no non-empty entries"
        )

    out = {}
    saw_part = False
    for part in text.split(","):
        item = part.strip()
        if not item:
            continue
        saw_part = True
        if "=" in item:
            key, value = item.split("=", 1)
        elif ":" in item:
            key, value = item.split(":", 1)
        else:
            if strict:
                raise ConfigurationError(
                    module,
                    f"Invalid mapping{label}: expected key:value or key=value, got {item!r}",
                )
            continue
        k = key.strip()
        v = value.strip()
        if k and v:
            out[k] = v

    if strict and saw_part and not out:
        raise ConfigurationError(
            module, f"Invalid mapping{label}: could not parse {text!r}"
        )
    return out