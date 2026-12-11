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


class EnvReadTracker(Mapping[str, str]):
    """Mapping proxy that records each key a config loader reads.

    The stamp is the keys and the raw environment values at read time, so a
    cache can reload when one of those values changes and skip parsing when
    they have not.
    """

    def __init__(self, source: Mapping[str, str]) -> None:
        self._source = source
        self.seen: Dict[str, Optional[str]] = {}

    def __getitem__(self, key: str) -> str:
        self._note(key)
        return self._source[key]

    def __iter__(self):
        return iter(self._source)

    def __len__(self) -> int:
        return len(self._source)

    def _note(self, key: str) -> None:
        raw = self._source.get(key)
        self.seen[key] = None if raw is None else str(raw)

    def stamp(self) -> tuple:
        return tuple(self.seen.items())


def env_stamp_matches(source: Mapping[str, str], stamp: tuple) -> bool:
    for key, previous in stamp:
        raw = source.get(key)
        current = None if raw is None else str(raw)
        if current != previous:
            return False
    return True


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


def _mapping_json_value(value: object) -> str:
    """String form of a JSON map value.

    ``null`` is empty (not the Python spelling ``"None"``). Booleans use the
    JSON spellings ``true`` and ``false``.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).strip()


def _split_mapping_item(item: str) -> Optional[tuple[str, str]]:
    """Split on whichever of ``=`` or ``:`` appears first. ``None`` if neither does."""
    eq_at = item.find("=")
    colon_at = item.find(":")
    if eq_at < 0 and colon_at < 0:
        return None
    if colon_at >= 0 and (eq_at < 0 or colon_at < eq_at):
        key, value = item.split(":", 1)
    else:
        key, value = item.split("=", 1)
    return key, value


def parse_mapping_env(
    raw: Optional[str],
    *,
    module: str = "core",
    var_name: str = "",
    default: Optional[Dict[str, str]] = None,
    strict: bool = False,
) -> Dict[str, str]:
    """Parse JSON or comma-separated ``key:value`` / ``key=value`` maps.

    Comma-separated entries split on whichever of ``=`` or ``:`` appears
    first, so a colon entry may contain ``=`` in the value (and the reverse).
    """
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
            v = _mapping_json_value(value)
            if k and v:
                out[k] = v
        if out or not strict:
            return out
        raise ConfigurationError(
            module, f"Invalid mapping{label}: JSON object has no non-empty entries"
        )

    out = {}
    for part in text.split(","):
        item = part.strip()
        if not item:
            continue
        pair = _split_mapping_item(item)
        if pair is None:
            k, v = "", ""
        else:
            k, v = pair[0].strip(), pair[1].strip()
        if not k or not v:
            if strict:
                raise ConfigurationError(
                    module,
                    f"Invalid mapping{label}: expected key:value or key=value, got {item!r}",
                )
            continue
        out[k] = v
    return out