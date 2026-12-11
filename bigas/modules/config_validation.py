"""Validate enabled module manifests and typed settings at startup."""
from __future__ import annotations

import os
from typing import Callable, Iterable, List, Mapping, Optional

from bigas.core.config_utils import ConfigurationError
from bigas.core.settings import CoreConfig, reset_core_config_for_tests
from bigas.modules.finance.settings import FinanceConfig, reset_finance_config_for_tests
from bigas.modules.registry import get_module

_CONFIG_LOADERS: dict[str, Callable[[Mapping[str, str]], object]] = {
    "core": CoreConfig.from_environ,
    "finance": FinanceConfig.from_environ,
}

_DEFAULT_MODULES: tuple[str, ...] = ("core", "finance")


def validate_module_configs(
    module_names: Optional[Iterable[str]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> None:
    """Fail fast when required env vars or typed settings are invalid."""
    source = env if env is not None else os.environ
    names = list(module_names) if module_names is not None else list(_DEFAULT_MODULES)
    errors: List[str] = []

    for name in names:
        manifest = get_module(name)
        for decl in manifest.env.get("required", ()):
            if not str(source.get(decl.name) or "").strip():
                errors.append(
                    f"[{name}] Missing required environment variable {decl.name!r}"
                )

    reset_core_config_for_tests()
    reset_finance_config_for_tests()

    for name in names:
        loader = _CONFIG_LOADERS.get(name)
        if not loader:
            continue
        try:
            loader(source)
        except ConfigurationError as exc:
            errors.append(str(exc))

    if errors:
        raise ConfigurationError("bigas", "; ".join(errors))