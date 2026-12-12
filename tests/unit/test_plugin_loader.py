"""Plugin discovery and registry integration."""
from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from bigas.modules.registry import ManifestValidationError, load_all_manifests, reset_registry_cache_for_tests
from bigas.plugins.loader import ensure_plugins_on_sys_path, resolve_plugins_path


def test_resolve_plugins_path_missing_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("BIGAS_PLUGINS_PATH", str(tmp_path / "nope"))
    reset_registry_cache_for_tests()
    assert resolve_plugins_path() is None


def test_load_all_manifests_without_plugins_dir(monkeypatch):
    monkeypatch.delenv("BIGAS_PLUGINS_PATH", raising=False)
    monkeypatch.setattr("bigas.plugins.loader.resolve_plugins_path", lambda: None)
    reset_registry_cache_for_tests()
    modules = load_all_manifests()
    assert "core" in modules
    assert "gpw_staging" not in modules


def test_load_all_manifests_with_valid_mock_plugin(monkeypatch, tmp_path):
    plugin_root = tmp_path / "plugins"
    plugin_dir = plugin_root / "sample_plugin"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "__init__.py").write_text("", encoding="utf-8")
    (plugin_dir / "module.yaml").write_text(
        textwrap.dedent(
            """
            name: sample_plugin
            title: Sample
            summary: Test plugin for loader.
            requires:
            - core
            agents: []
            blueprints: []
            tools:
            - sample_tool_only_for_test
            env:
              required: []
              optional: []
              secrets: []
            needs_cloud: false
            needs_public_url: false
            schedules: []
            """
        ).strip(),
        encoding="utf-8",
    )
    monkeypatch.setenv("BIGAS_PLUGINS_PATH", str(plugin_root))
    reset_registry_cache_for_tests()
    modules = load_all_manifests()
    assert "sample_plugin" in modules
    assert modules["sample_plugin"].tools == ("sample_tool_only_for_test",)


def test_invalid_plugin_manifest_does_not_break_core_scan(monkeypatch, tmp_path):
    plugin_root = tmp_path / "plugins"
    bad = plugin_root / "broken_plugin"
    bad.mkdir(parents=True)
    (bad / "__init__.py").write_text("", encoding="utf-8")
    (bad / "module.yaml").write_text("name: wrong_folder\n", encoding="utf-8")
    monkeypatch.setenv("BIGAS_PLUGINS_PATH", str(plugin_root))
    reset_registry_cache_for_tests()
    with pytest.raises(ManifestValidationError):
        load_all_manifests()


def test_ensure_plugins_on_sys_path_idempotent(monkeypatch, tmp_path):
    plugin_root = tmp_path / "plugins"
    plugin_root.mkdir()
    monkeypatch.setenv("BIGAS_PLUGINS_PATH", str(plugin_root))
    reset_registry_cache_for_tests()
    assert ensure_plugins_on_sys_path() == plugin_root.resolve()
    assert ensure_plugins_on_sys_path() == plugin_root.resolve()