from __future__ import annotations

import pytest

from bigas.core.config_utils import ConfigurationError, parse_bool_env, parse_mapping_env


def test_parse_mapping_env_empty():
    assert parse_mapping_env(None) == {}
    assert parse_mapping_env("") == {}
    assert parse_mapping_env("   ", default={"A": "b"}) == {"A": "b"}


def test_parse_mapping_env_json():
    assert parse_mapping_env('{"BIG": "mckort/bigas"}') == {"BIG": "mckort/bigas"}


def test_parse_mapping_env_colon_pairs():
    raw = "BIG:mckort/bigas,PROJ:org/repo"
    assert parse_mapping_env(raw) == {
        "BIG": "mckort/bigas",
        "PROJ": "org/repo",
    }


def test_parse_mapping_env_equals_pairs():
    raw = "BIG=mckort/bigas,PROJ=org/repo"
    assert parse_mapping_env(raw) == {
        "BIG": "mckort/bigas",
        "PROJ": "org/repo",
    }


def test_parse_mapping_env_strict_rejects_garbage():
    with pytest.raises(ConfigurationError, match="Invalid mapping"):
        parse_mapping_env("invalid-no-delimiter", strict=True, var_name="TEST_MAP")


def test_parse_mapping_env_splits_on_earlier_delimiter():
    assert parse_mapping_env("SITE:https://example.com?a=1") == {
        "SITE": "https://example.com?a=1",
    }
    assert parse_mapping_env("BIG=http://example.com:8080") == {
        "BIG": "http://example.com:8080",
    }
    assert parse_mapping_env(
        "SITE:https://example.com?a=1,BIG=http://example.com:8080"
    ) == {
        "SITE": "https://example.com?a=1",
        "BIG": "http://example.com:8080",
    }


def test_parse_mapping_env_json_null_and_bool():
    assert parse_mapping_env('{"BIG": "repo", "EMPTY": null}') == {"BIG": "repo"}
    assert parse_mapping_env('{"ON": true, "OFF": false}') == {
        "ON": "true",
        "OFF": "false",
    }
    with pytest.raises(ConfigurationError, match="no non-empty entries"):
        parse_mapping_env('{"EMPTY": null}', strict=True)


def test_parse_mapping_env_strict_rejects_trailing_empty_pair():
    assert parse_mapping_env("BIG:mckort/bigas", strict=True) == {
        "BIG": "mckort/bigas",
    }
    with pytest.raises(ConfigurationError, match="BAD:"):
        parse_mapping_env(
            "BIG:mckort/bigas,BAD:", strict=True, var_name="TEST_MAP"
        )
    with pytest.raises(ConfigurationError, match="invalid-no-delimiter"):
        parse_mapping_env(
            "BIG:mckort/bigas,invalid-no-delimiter",
            strict=True,
            var_name="TEST_MAP",
        )
    assert parse_mapping_env("BIG:mckort/bigas,BAD:") == {"BIG": "mckort/bigas"}


def test_parse_bool_env_truthy_falsy():
    assert parse_bool_env("1") is True
    assert parse_bool_env("true") is True
    assert parse_bool_env("yes") is True
    assert parse_bool_env("on") is True
    assert parse_bool_env("0") is False
    assert parse_bool_env("false") is False
    assert parse_bool_env("no") is False
    assert parse_bool_env("off") is False
    assert parse_bool_env(None, default=True) is True