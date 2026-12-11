"""Unit tests for safe .env editing (BIGAS_MODULES and module placeholders)."""
from __future__ import annotations

from pathlib import Path

import pytest

from bigas.cli.active_modules import (
    active_module_names,
    format_bigas_modules_for_env,
)
from bigas.cli.env_editor import (
    _placeholder_block,
    ensure_module_placeholders,
    env_keys_in_text,
    env_values_from_path,
    get_bigas_modules_from_text,
    read_env_text,
    set_bigas_modules_in_text,
    write_env_text,
)
from bigas.modules.registry import EnvVarDeclaration, get_module, reset_registry_cache_for_tests


@pytest.fixture(autouse=True)
def _fresh_registry():
    reset_registry_cache_for_tests()
    yield
    reset_registry_cache_for_tests()


def test_set_bigas_modules_updates_existing_line():
    text = "FOO=1\nBIGAS_MODULES=core\nBAR=2\n"
    out = set_bigas_modules_in_text(text, ["core", "gateway"])
    assert "BIGAS_MODULES=core,gateway" in out.replace(" ", "")
    assert "FOO=1" in out
    assert get_bigas_modules_from_text(out) == ["core", "gateway"]


def test_set_bigas_modules_appends_when_missing():
    out = set_bigas_modules_in_text("", ["product"])
    assert "BIGAS_MODULES=product" in out


def test_enable_placeholders_skip_existing_keys(tmp_path: Path):
    env = tmp_path / ".env"
    secret = "TOP_SECRET_VALUE"
    env.write_text(f"BIGAS_MODULES=core\nGEMINI_API_KEY={secret}\n", encoding="utf-8")
    text = read_env_text(env)
    manifest = get_module("core")
    out, result = ensure_module_placeholders(text, manifest)
    assert "GEMINI_API_KEY" in result.already_present
    assert "GEMINI_API_KEY" not in result.added
    assert out.count("GEMINI_API_KEY=") == 1


def test_enable_placeholders_add_missing_with_comments(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text("BIGAS_MODULES=gateway\n", encoding="utf-8")
    manifest = get_module("gateway")
    out, result = ensure_module_placeholders(read_env_text(env), manifest)
    assert "BIGAS_AGENT_GATEWAY=" in out
    assert "BIGAS_AGENT_GATEWAY" in result.added
    assert env_keys_in_text(out)


def test_bigas_modules_all_expands_for_disable(tmp_path: Path):
    from bigas.cli.active_modules import active_module_names
    from bigas.cli.modules_cmd import run_modules_disable

    env = tmp_path / ".env"
    env.write_text('BIGAS_MODULES="all"\n', encoding="utf-8")
    assert "gateway" in active_module_names({"BIGAS_MODULES": "all"})
    rc = run_modules_disable(env_path=env, name="gateway")
    assert rc == 0
    text = env.read_text(encoding="utf-8")
    active = get_bigas_modules_from_text(text)
    assert "gateway" not in active
    assert "core" in active


def test_get_bigas_modules_strips_quotes_and_comments():
    assert get_bigas_modules_from_text('BIGAS_MODULES="core,gateway" # note\n') == [
        "core",
        "gateway",
    ]


def test_set_bigas_modules_drops_duplicate_assignments():
    text = "BIGAS_MODULES=core\nFOO=1\nBIGAS_MODULES=gateway\n"
    out = set_bigas_modules_in_text(text, ["product"])
    assert out.count("BIGAS_MODULES=") == 1
    assert "BIGAS_MODULES=product" in out
    assert "BIGAS_MODULES=gateway" not in out
    assert "FOO=1" in out
    assert get_bigas_modules_from_text(out) == ["product"]


def test_enable_when_all_does_not_collapse_to_one_module(tmp_path: Path):
    from bigas.cli.modules_cmd import run_modules_enable

    env = tmp_path / ".env"
    env.write_text("BIGAS_MODULES=all\n", encoding="utf-8")
    assert run_modules_enable(env_path=env, name="gateway") == 0
    text = env.read_text(encoding="utf-8")
    assert "all,gateway" not in text
    active = get_bigas_modules_from_text(text)
    assert "gateway" in active
    assert "core" in active
    assert len(active) > 2


def test_empty_bigas_modules_enable_adds_only_that_module(tmp_path: Path):
    from bigas.cli.modules_cmd import run_modules_enable

    env = tmp_path / ".env"
    env.write_text("BIGAS_MODULES=\n", encoding="utf-8")
    assert run_modules_enable(env_path=env, name="gateway") == 0
    assert get_bigas_modules_from_text(env.read_text(encoding="utf-8")) == ["gateway"]


def test_bigas_modules_none_when_last_disabled(tmp_path: Path):
    from bigas.cli.active_modules import active_module_names
    from bigas.cli.modules_cmd import run_modules_disable

    env = tmp_path / ".env"
    env.write_text("BIGAS_MODULES=core\n", encoding="utf-8")
    run_modules_disable(env_path=env, name="core")
    assert active_module_names(env_values_from_path(env)) == []
    assert "BIGAS_MODULES=none" in env.read_text(encoding="utf-8")


def test_placeholder_block_comments_multiline_hint_and_example():
    help_lines = _placeholder_block(
        EnvVarDeclaration(name="EXAMPLE_KEY", help="first line\nsecond line")
    )
    assert help_lines == ["# first line", "# second line", "EXAMPLE_KEY="]
    where_lines = _placeholder_block(
        EnvVarDeclaration(name="EXAMPLE_KEY", where_to_get="line a\nline b")
    )
    assert where_lines == ["# line a", "# line b", "EXAMPLE_KEY="]
    example_lines = _placeholder_block(
        EnvVarDeclaration(name="EXAMPLE_KEY", example="one\ntwo")
    )
    assert example_lines == ["# example: one", "# example: two", "EXAMPLE_KEY="]
    rendered = "\n".join(help_lines + where_lines + example_lines)
    for line in rendered.splitlines():
        assert line.startswith("#") or line.endswith("=")


def test_explicit_empty_manifests_are_not_reloaded(monkeypatch):
    def boom():
        raise AssertionError("load_all_manifests should not run")

    monkeypatch.setattr("bigas.cli.active_modules.load_all_manifests", boom)
    assert active_module_names({}, manifests={}) == []
    assert format_bigas_modules_for_env(["core", "gateway"], manifests={}) == "none"


def test_disable_preserves_secret_values(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text(
        "BIGAS_MODULES=core,gateway\nBIGAS_AGENT_GATEWAY=on\n",
        encoding="utf-8",
    )
    text = set_bigas_modules_in_text(read_env_text(env), ["core"])
    write_env_text(env, text)
    saved = env.read_text(encoding="utf-8")
    assert "BIGAS_AGENT_GATEWAY=on" in saved
    assert get_bigas_modules_from_text(saved) == ["core"]