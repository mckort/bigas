from __future__ import annotations

import pytest

from bigas.core.config_utils import ConfigurationError
from bigas.core.settings import get_core_config, reset_core_config_for_tests
from bigas.modules.config_validation import validate_module_configs
from bigas.modules.finance.settings import get_finance_config, reset_finance_config_for_tests
from bigas.modules.registry import reset_registry_cache_for_tests


@pytest.fixture(autouse=True)
def _fresh_config_caches():
    reset_registry_cache_for_tests()
    reset_core_config_for_tests()
    reset_finance_config_for_tests()
    yield
    reset_core_config_for_tests()
    reset_finance_config_for_tests()


def test_validate_module_configs_missing_required(monkeypatch):
    from types import MappingProxyType
    from unittest.mock import patch

    from bigas.modules.registry import EnvVarDeclaration, ModuleManifest, get_module

    finance = get_module("finance")
    env = dict(finance.env)
    env["required"] = (EnvVarDeclaration(name="BIGAS_FAKE_REQUIRED_XYZ"),)
    patched = ModuleManifest(
        name=finance.name,
        title=finance.title,
        summary=finance.summary,
        requires=finance.requires,
        agents=finance.agents,
        blueprints=finance.blueprints,
        tools=finance.tools,
        env=MappingProxyType(env),
        needs_cloud=finance.needs_cloud,
        needs_public_url=finance.needs_public_url,
        schedules=finance.schedules,
        try_prompt=finance.try_prompt,
    )
    monkeypatch.delenv("BIGAS_FAKE_REQUIRED_XYZ", raising=False)

    with patch(
        "bigas.modules.config_validation.get_module", return_value=patched
    ):
        with pytest.raises(ConfigurationError) as exc:
            validate_module_configs(["finance"])
    message = str(exc.value)
    assert "[finance]" in message
    assert "BIGAS_FAKE_REQUIRED_XYZ" in message


def test_validate_module_configs_invalid_map(monkeypatch):
    monkeypatch.setenv("BIGAS_JIRA_PROJECT_REPO_MAP", "not-a-valid-map")
    with pytest.raises(ConfigurationError) as exc:
        validate_module_configs(["core"])
    assert "[core]" in str(exc.value)
    assert "BIGAS_JIRA_PROJECT_REPO_MAP" in str(exc.value)


def test_finance_config_hides_api_key_in_repr(monkeypatch):
    monkeypatch.setenv("ACCOUNTED_API_KEY", "super-secret-key")
    reset_finance_config_for_tests()
    cfg = get_finance_config()
    text = repr(cfg)
    assert "super-secret-key" not in text
    assert cfg.accounted_api_key == "super-secret-key"


def test_core_config_project_branch_mapping_raw(monkeypatch):
    monkeypatch.setenv("PROJECT_BRANCH_MAPPING", "VFA:staging")
    reset_core_config_for_tests()
    assert get_core_config().project_branch_mapping_raw() == "VFA:staging"
    monkeypatch.delenv("PROJECT_BRANCH_MAPPING", raising=False)
    monkeypatch.setenv("BIGAS_PROJECT_BRANCH_MAPPING", "BIG:main")
    reset_core_config_for_tests()
    assert get_core_config().project_branch_mapping_raw() == "BIG:main"