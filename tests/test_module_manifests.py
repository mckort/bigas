"""Static checks for ``bigas/modules/*/module.yaml`` manifests."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from bigas.gateway.tiers import NEVER, TOOL_TIERS
from bigas.modules.registry import (
    EXPECTED_MODULE_NAMES,
    ManifestValidationError,
    get_all_env_declarations,
    get_tool_module_map,
    load_all_manifests,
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
        "PORT",
        "PYTHONPATH",
        "ENVIRONMENT",
        "VITE_FIREBASE_AUTH_DOMAIN",
    }
)


@pytest.fixture(autouse=True)
def _fresh_registry_cache():
    reset_registry_cache_for_tests()
    yield
    reset_registry_cache_for_tests()


def test_all_manifests_load_and_validate():
    modules = load_all_manifests()
    assert set(modules.keys()) == EXPECTED_MODULE_NAMES
    for name in EXPECTED_MODULE_NAMES:
        manifest = modules[name]
        assert manifest.name == name
        assert manifest.title
        assert manifest.summary
        assert isinstance(manifest.try_prompt, str)


def test_tool_assignment_unique_and_complete():
    modules = load_all_manifests()
    tool_map = get_tool_module_map()
    expected = {name for name, tier in TOOL_TIERS.items() if tier != NEVER}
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
        parts = py_path.parts
        bigas_idx = parts.index("bigas") if "bigas" in parts else -1
        skip_modules = (
            bigas_idx >= 0
            and bigas_idx + 1 < len(parts)
            and parts[bigas_idx + 1] == "modules"
        )
        if skip_modules:
            continue
        text = py_path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(py_path))
        visitor = EnvVisitor()
        visitor.visit(tree)
        found |= visitor.names
    return found


def test_env_declarations_cover_codebase():
    declared = set(get_all_env_declarations().keys()) | PLATFORM_ENV_VARS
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
