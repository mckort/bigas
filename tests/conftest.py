"""Shared pytest defaults for the Bigas test suite."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _local_dev_access_env(monkeypatch):
    """Keep create_app() on open mode unless a test overrides access settings."""
    monkeypatch.setenv("BIGAS_ENV", "local")