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


@pytest.mark.parametrize("raw", [",", ",,", " , , "])
def test_comma_only_modules_raise(raw):
    with pytest.raises(ValueError, match="lists no modules"):
        resolver.modules_from_env(modules_raw=raw, features_raw=None)


def test_bigas_features_logs_deprecation_but_keeps_all_modules(caplog):
    caplog.set_level(logging.WARNING)
    names = resolver.modules_from_env(modules_raw=None, features_raw="none")
    assert names == frozenset(resolver._all_module_names())
    assert any("BIGAS_FEATURES is deprecated" in r.message for r in caplog.records)


def test_bigas_modules_explicit_detection():
    assert not resolver.bigas_modules_explicit(modules_raw=None)
    assert not resolver.bigas_modules_explicit(modules_raw="")
    assert resolver.bigas_modules_explicit(modules_raw="core")


def test_instance_checks_invalid_modules_is_fail(monkeypatch):
    from bigas.setup_check import instance_checks

    monkeypatch.setenv("BIGAS_MODULES", "not-a-module")
    checks = {c.id: c for c in instance_checks()}
    feature = checks["features"]
    assert feature.status == "fail"
    assert "BIGAS_MODULES" in feature.message
    assert "not-a-module" in feature.message
    assert feature.fix


def test_instance_checks_comma_only_modules_is_fail(monkeypatch):
    from bigas.setup_check import instance_checks

    monkeypatch.setenv("BIGAS_MODULES", ",")
    checks = {c.id: c for c in instance_checks()}
    assert checks["features"].status == "fail"
    assert "lists no modules" in checks["features"].message


def test_instance_checks_whitespace_modules_reports_unset(monkeypatch):
    from bigas.setup_check import instance_checks

    monkeypatch.setenv("BIGAS_MODULES", "   ")
    checks = {c.id: c for c in instance_checks()}
    feature = checks["features"]
    assert feature.status == "info"
    assert "BIGAS_MODULES=all (unset)" in feature.message


def test_get_active_modules_refreshes_when_env_changes(monkeypatch):
    monkeypatch.setenv("BIGAS_MODULES", "core")
    assert active.get_active_modules() == frozenset({"core"})
    monkeypatch.setenv("BIGAS_MODULES", "core,finance")
    assert active.get_active_modules() == frozenset({"core", "finance"})
    monkeypatch.delenv("BIGAS_MODULES")
    assert active.get_active_modules() == frozenset(resolver._all_module_names())


def test_instance_checks_force_refreshes_stale_module_cache(monkeypatch):
    from bigas.setup_check import instance_checks

    monkeypatch.setenv("BIGAS_MODULES", "core,finance")
    active.get_active_modules()
    active._ACTIVE = frozenset({"core"})
    checks = {c.id: c for c in instance_checks()}
    assert "Active modules: core, finance" in checks["features"].message
