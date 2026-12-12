"""Plugin discovery and registry integration."""
from __future__ import annotations

import logging
import sys
import textwrap

import pytest

from bigas.modules.active import reset_active_modules_for_tests
from bigas.modules.registry import ManifestValidationError, load_all_manifests, reset_registry_cache_for_tests
from bigas.plugins.loader import (
    ensure_plugins_on_sys_path,
    import_plugin_submodule,
    plugin_eval_pack_directories,
    register_plugin_eval_use_cases,
    resolve_plugins_path,
)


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


def _plugin_manifest(name: str, *, requires: str = "core") -> str:
    return textwrap.dedent(
        f"""
        name: {name}
        title: {name}
        summary: Test plugin.
        requires:
        - {requires}
        agents: []
        blueprints: []
        tools: []
        env:
          required: []
          optional: []
          secrets: []
        needs_cloud: false
        needs_public_url: false
        schedules: []
        """
    ).strip()


def test_import_plugin_submodule_missing_is_silent(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("BIGAS_PLUGINS_PATH", str(tmp_path / "missing"))
    with caplog.at_level(logging.ERROR, logger="bigas.plugins.loader"):
        assert import_plugin_submodule("gpw_staging", "pipeline") is None
    assert caplog.records == []


def test_import_plugin_submodule_logs_broken_install(monkeypatch, tmp_path, caplog):
    plugin_root = tmp_path / "plugins"
    plugin = plugin_root / "broken_plug"
    plugin.mkdir(parents=True)
    (plugin / "__init__.py").write_text("", encoding="utf-8")
    (plugin / "pipeline.py").write_text(
        "import definitely_missing_bigas_plugin_dep\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("BIGAS_PLUGINS_PATH", str(plugin_root))
    for name in (
        "broken_plug",
        "broken_plug.pipeline",
        "definitely_missing_bigas_plugin_dep",
    ):
        sys.modules.pop(name, None)
    try:
        with caplog.at_level(logging.ERROR, logger="bigas.plugins.loader"):
            assert import_plugin_submodule("broken_plug", "pipeline") is None
        assert any("broken_plug.pipeline" in rec.message for rec in caplog.records)
    finally:
        for name in (
            "broken_plug",
            "broken_plug.pipeline",
            "definitely_missing_bigas_plugin_dep",
        ):
            sys.modules.pop(name, None)


def test_import_plugin_submodule_absent_file_is_silent(monkeypatch, tmp_path, caplog):
    plugin_root = tmp_path / "plugins"
    plugin = plugin_root / "optional_plug"
    plugin.mkdir(parents=True)
    (plugin / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("BIGAS_PLUGINS_PATH", str(plugin_root))
    for name in ("optional_plug", "optional_plug.pipeline"):
        sys.modules.pop(name, None)
    try:
        with caplog.at_level(logging.ERROR, logger="bigas.plugins.loader"):
            assert import_plugin_submodule("optional_plug", "pipeline") is None
        assert caplog.records == []
    finally:
        sys.modules.pop("optional_plug", None)
        sys.modules.pop("optional_plug.pipeline", None)


def test_import_plugin_submodule_logs_broken_package_init(monkeypatch, tmp_path, caplog):
    plugin_root = tmp_path / "plugins"
    plugin = plugin_root / "broken_init"
    plugin.mkdir(parents=True)
    (plugin / "__init__.py").write_text(
        "import definitely_missing_bigas_plugin_init\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("BIGAS_PLUGINS_PATH", str(plugin_root))
    for name in (
        "broken_init",
        "broken_init.pipeline",
        "definitely_missing_bigas_plugin_init",
    ):
        sys.modules.pop(name, None)
    try:
        with caplog.at_level(logging.ERROR, logger="bigas.plugins.loader"):
            assert import_plugin_submodule("broken_init", "pipeline") is None
        assert any("broken_init.pipeline" in rec.message for rec in caplog.records)
    finally:
        for name in (
            "broken_init",
            "broken_init.pipeline",
            "definitely_missing_bigas_plugin_init",
        ):
            sys.modules.pop(name, None)


def test_plugin_eval_respects_bigas_modules(monkeypatch, tmp_path):
    plugin_root = tmp_path / "plugins"
    vfa = plugin_root / "vfa_eval"
    packs = vfa / "packs"
    (vfa / "use_cases").mkdir(parents=True)
    packs.mkdir()
    (vfa / "__init__.py").write_text("", encoding="utf-8")
    (vfa / "module.yaml").write_text(_plugin_manifest("vfa_eval", requires="eval"), encoding="utf-8")
    monkeypatch.setenv("BIGAS_PLUGINS_PATH", str(plugin_root))
    imported: list[str] = []

    def _record(name: str):
        imported.append(name)
        return object()

    monkeypatch.setattr("bigas.plugins.loader.importlib.import_module", _record)
    try:
        monkeypatch.setenv("BIGAS_MODULES", "core")
        reset_active_modules_for_tests()
        reset_registry_cache_for_tests()
        register_plugin_eval_use_cases()
        assert imported == []
        assert plugin_eval_pack_directories() == []

        monkeypatch.delenv("BIGAS_MODULES")
        reset_active_modules_for_tests()
        reset_registry_cache_for_tests()
        register_plugin_eval_use_cases()
        assert imported == ["vfa_eval.use_cases.vc_field_assistant"]
        assert packs.resolve() in plugin_eval_pack_directories()
    finally:
        reset_active_modules_for_tests()
        reset_registry_cache_for_tests()


def test_gpw_pipeline_does_not_cache_import_miss(monkeypatch):
    import bigas.plugins.gpw as gpw

    calls = {"n": 0}

    def _miss(name, submodule):
        calls["n"] += 1
        return None

    monkeypatch.setattr(gpw, "import_plugin_submodule", _miss)
    previous = gpw._PIPELINE
    gpw._PIPELINE = None
    try:
        assert gpw.plugin_loaded() is False
        assert gpw.plugin_loaded() is False
        assert calls["n"] == 2
    finally:
        gpw._PIPELINE = previous


def test_gpw_pipeline_caches_successful_import(monkeypatch):
    import bigas.plugins.gpw as gpw

    sentinel = object()
    calls = {"n": 0}

    def _hit(name, submodule):
        calls["n"] += 1
        return sentinel

    monkeypatch.setattr(gpw, "import_plugin_submodule", _hit)
    previous = gpw._PIPELINE
    gpw._PIPELINE = None
    try:
        assert gpw._pipeline() is sentinel
        assert gpw._pipeline() is sentinel
        assert calls["n"] == 1
    finally:
        gpw._PIPELINE = previous
