"""Shared pytest defaults for the Bigas test suite."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _local_dev_access_env(monkeypatch):
    """Keep create_app() on open mode unless a test overrides access settings.

    BIGAS_ENV=local is not enough on its own: resolve_access_mode() still
    returns restricted when K_SERVICE or BIGAS_ACCESS_MODE is set in the
    environment that launched pytest.
    """
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("BIGAS_ACCESS_MODE", raising=False)
    monkeypatch.setenv("BIGAS_ENV", "local")