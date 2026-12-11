"""Unit tests for BIGAS_MODULES resolution."""
from __future__ import annotations

import logging

import pytest

from bigas.modules import active, resolver
from bigas.modules.registry import reset_registry_cache_for_tests


@pytest.fixture(autouse=True)
def _reset_module_cache():
    reset_registry_cache_for_tests()
    active.reset_active_modules_for_tests()
    yield
    reset_registry_cache_for_tests()
    active.reset_active_modules_for_tests()


def test_unset_modules_enables_every_manifest_module():
    names = resolver.modules_from_env(modules_raw=None, features_raw=None)
    assert names == frozenset(resolver._all_module_names())


def test_bigas_modules_core_finance_includes_core():
    names = resolver.modules_from_env(modules_raw="core,finance", features_raw=None)
    assert names == frozenset({"core", "finance"})


def test_bigas_modules_finance_resolves_requires_core():
    names = resolver.modules_from_env(modules_raw="finance", features_raw=None)
    assert names == frozenset({"core", "finance"})


def test_bigas_modules_core_keyword():
    names = resolver.modules_from_env(modules_raw="core", features_raw=None)
    assert names == frozenset({"core"})


def test_unknown_module_raises():
    with pytest.raises(ValueError, match="Unknown"):
        resolver.modules_from_env(modules_raw="not-a-module", features_raw=None)


def test_bigas_features_logs_deprecation_but_keeps_all_modules(caplog):
    caplog.set_level(logging.WARNING)
    names = resolver.modules_from_env(modules_raw=None, features_raw="none")
    assert names == frozenset(resolver._all_module_names())
    assert any("BIGAS_FEATURES is deprecated" in r.message for r in caplog.records)


def test_bigas_modules_explicit_detection():
    assert not resolver.bigas_modules_explicit(modules_raw=None)
    assert not resolver.bigas_modules_explicit(modules_raw="")
    assert resolver.bigas_modules_explicit(modules_raw="core")