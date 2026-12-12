"""Static checks for ``bigas/modules/*/module.yaml`` manifests."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from bigas.gateway.tiers import NEVER, TOOL_TIERS
from bigas.modules.registry import (
    EXPECTED_MODULE_NAMES,
    MODULES_DIR,
    ManifestValidationError,
    _cli,
    get_module,
    iter_manifest_env_names,
    load_all_manifests,
    manifest_from_dict,
    reset_registry_cache_for_tests,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BIGAS_ROOT = REPO_ROOT / "bigas"

# Host, runtime, and generic cloud detection — not owned by a product module.
PLATFORM_ENV_VARS = frozenset(
    {
        "ENV_FILE",
        "FLASK_ENV",
        "GAE_ENV",
        "GAE_SERVICE",
        "GAE_VERSION",
        "GCLOUD_PROJECT",
        "GCP_PROJECT",
        "GOOGLE_CLOUD_PROJECT",
        "K_SERVICE",
        "HOST",
        "PORT",
        "PYTHONPATH",
        "ENVIRONMENT",
        "VITE_FIREBASE_AUTH_DOMAIN",
        "CLOUD_RUN_REGION",
        "CLOUD_RUN_SERVICE",
    }
)


@pytest.fixture(autouse=True)
def _fresh_registry_cache():
    reset_registry_cache_for_tests()
    yield
    reset_registry_cache_for_tests()


def test_all_manifests_load_and_validate():
    modules = load_all_manifests(MODULES_DIR)
    assert set(modules.keys()) == EXPECTED_MODULE_NAMES
    for name in EXPECTED_MODULE_NAMES:
        manifest = modules[name]
        assert manifest.name == name
        assert manifest.title
        assert manifest.summary
        assert isinstance(manifest.try_prompt, str)


def test_tool_assignment_unique_and_complete():
    # Core manifests only. An installed private plugin must not change this check.
    modules = load_all_manifests(MODULES_DIR)
    tool_map: dict[str, str] = {}
    for mod_name, manifest in modules.items():
        for tool in manifest.tools:
            assert tool not in tool_map
            tool_map[tool] = mod_name
    from bigas.gateway.tiers import TOOLS_IN_PRIVATE_PLUGINS

    expected = {
        name
        for name, tier in TOOL_TIERS.items()
        if tier != NEVER and name not in TOOLS_IN_PRIVATE_PLUGINS
    }
    assert set(tool_map.keys()) == expected
    assert len(tool_map) == len(expected)

    for mod_name, manifest in modules.items():
        for tool in manifest.tools:
            assert tool_map[tool] == mod_name


def _env_names_from_ast() -> set[str]:
    class EnvVisitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.names: set[str] = set()

        def visit_Call(self, node: ast.Call) -> None:
            if isinstance(node.func, ast.Attribute):
                if isinstance(node.func.value, ast.Attribute):
                    if (
                        node.func.value.attr == "environ"
                        and isinstance(node.func.value.value, ast.Name)
                        and node.func.value.value.id == "os"
                        and node.func.attr == "get"
                        and node.args
                        and isinstance(node.args[0], ast.Constant)
                        and isinstance(node.args[0].value, str)
                    ):
                        self.names.add(node.args[0].value)
                if (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "os"
                    and node.func.attr == "getenv"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    self.names.add(node.args[0].value)
            self.generic_visit(node)

        def visit_Subscript(self, node: ast.Subscript) -> None:
            if (
                isinstance(node.value, ast.Attribute)
                and node.value.attr == "environ"
                and isinstance(node.value.value, ast.Name)
                and node.value.value.id == "os"
                and isinstance(node.slice, ast.Constant)
                and isinstance(node.slice.value, str)
            ):
                self.names.add(node.slice.value)
            self.generic_visit(node)

    found: set[str] = set()
    for py_path in BIGAS_ROOT.rglob("*.py"):
        rel_parts = py_path.relative_to(BIGAS_ROOT).parts
        if rel_parts and rel_parts[0] == "modules":
            continue
        text = py_path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(py_path))
        visitor = EnvVisitor()
        visitor.visit(tree)
        found |= visitor.names
    return found


def test_env_declarations_cover_codebase():
    core_modules = load_all_manifests(MODULES_DIR)
    declared = set(iter_manifest_env_names(core_modules.values())) | PLATFORM_ENV_VARS
    referenced = _env_names_from_ast()
    missing = sorted(referenced - declared)
    hint = "add to a module manifest or PLATFORM_ENV_VARS"
    assert not missing, f"Undeclared env vars ({hint}): {missing}"


def test_registry_rejects_duplicate_tools(tmp_path: Path):
    mod_a = tmp_path / "a"
    mod_b = tmp_path / "b"
    mod_a.mkdir()
    mod_b.mkdir()
    body = """
name: {name}
title: T
summary: S
requires: []
agents: []
blueprints: []
tools:
  - shared_tool
env:
  required: []
  optional: []
  secrets: []
needs_cloud: false
needs_public_url: false
schedules: []
try: ""
"""
    (mod_a / "module.yaml").write_text(body.format(name="a"), encoding="utf-8")
    (mod_b / "module.yaml").write_text(body.format(name="b"), encoding="utf-8")
    with pytest.raises(ManifestValidationError):
        load_all_manifests(tmp_path)


def _min_manifest(**overrides):
    data = {
        "name": "demo",
        "title": "Demo",
        "summary": "Summary",
    }
    data.update(overrides)
    return data


def test_schedules_must_be_a_list():
    with pytest.raises(
        ManifestValidationError, match="schedules must be a list"
    ):
        manifest_from_dict(_min_manifest(schedules=123))


def test_env_text_fields_keep_falsy_values():
    manifest = manifest_from_dict(
        _min_manifest(
            env={
                "optional": [
                    {
                        "name": "COUNT",
                        "example": 0,
                        "help": False,
                        "where_to_get": 0,
                    }
                ]
            }
        )
    )
    decl = manifest.env["optional"][0]
    assert decl.example == "0"
    assert decl.help == "False"
    assert decl.where_to_get == "0"

    blank = manifest_from_dict(
        _min_manifest(env={"optional": [{"name": "EMPTY"}]})
    )
    empty = blank.env["optional"][0]
    assert empty.example == ""
    assert empty.help == ""
    assert empty.where_to_get == ""


def test_cached_manifest_collections_are_immutable():
    manifest = get_module("core")
    assert get_module("core") is manifest
    with pytest.raises(TypeError):
        manifest.tools[0] = "mutated"
    with pytest.raises(TypeError):
        manifest.env["optional"] = ()
    body = manifest.schedules[0].body
    assert body is not None
    with pytest.raises(TypeError):
        body["mutated"] = True


def test_cli_validate_uses_load_all_manifests(monkeypatch, capsys):
    def _unexpected():
        raise AssertionError("get_tool_module_map is redundant with load")

    monkeypatch.setattr(
        "bigas.modules.registry.get_tool_module_map", _unexpected
    )
    assert _cli(["--validate"]) == 0
    captured = capsys.readouterr()
    assert "core:" in captured.out
