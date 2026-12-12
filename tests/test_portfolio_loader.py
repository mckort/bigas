"""Portfolio config loader precedence and parsing."""
from __future__ import annotations

import os

import pytest
import yaml

from bigas.portfolio import (
    reload_portfolio_config,
    repo_map,
    usage_gcp_project_to_board,
)


def test_inline_config_overrides_file(monkeypatch, tmp_path):
    file_doc = {"projects": [{"key": "FILE", "repo": "acme/from-file", "branch": "main"}]}
    path = tmp_path / "bigas.portfolio.yaml"
    path.write_text(yaml.safe_dump(file_doc), encoding="utf-8")
    inline_doc = {"projects": [{"key": "INLINE", "repo": "acme/inline", "branch": "main"}]}
    monkeypatch.setenv("BIGAS_PORTFOLIO_FILE", str(path))
    monkeypatch.setenv("BIGAS_PORTFOLIO_CONFIG", yaml.safe_dump(inline_doc))
    reload_portfolio_config()
    assert repo_map().get("INLINE") == "acme/inline"
    assert "FILE" not in repo_map()


def test_file_config_when_no_inline(monkeypatch, tmp_path):
    file_doc = {
        "projects": [{"key": "ACME", "repo": "acme/shop", "branch": "main"}],
        "usage": {"gcp_project_map": {"proj-a": "ACME"}},
    }
    path = tmp_path / "portfolio.yaml"
    path.write_text(yaml.safe_dump(file_doc), encoding="utf-8")
    monkeypatch.delenv("BIGAS_PORTFOLIO_CONFIG", raising=False)
    monkeypatch.setenv("BIGAS_PORTFOLIO_FILE", str(path))
    reload_portfolio_config()
    assert repo_map()["ACME"] == "acme/shop"
    assert usage_gcp_project_to_board()["proj-a"] == "ACME"


def test_missing_file_empty_portfolio(monkeypatch, tmp_path):
    monkeypatch.delenv("BIGAS_PORTFOLIO_CONFIG", raising=False)
    monkeypatch.setenv("BIGAS_PORTFOLIO_FILE", str(tmp_path / "missing.yaml"))
    reload_portfolio_config()
    assert "FILE" not in repo_map() and "INLINE" not in repo_map()