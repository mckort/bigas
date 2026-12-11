"""Cursor GET retries so autofix finalize survives transient timeouts."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from bigas.resources.cto.autofix.cursor_client import (
    _CURSOR_GET_RETRIES,
    _CURSOR_GET_RETRY_SLEEP_SECONDS,
    _CURSOR_GET_TIMEOUT_SECONDS,
    CursorCloudAgentClient,
    CursorCloudAgentError,
)


def _client() -> CursorCloudAgentClient:
    return CursorCloudAgentClient(api_key="ck_test")


@patch("bigas.resources.cto.autofix.cursor_client.time.sleep")
@patch("bigas.resources.cto.autofix.cursor_client.requests.get")
def test_get_json_retries_read_timeout_then_succeeds(mock_get, mock_sleep):
    ok = MagicMock()
    ok.status_code = 200
    ok.text = '{"id":"bc-1"}'
    ok.json.return_value = {"id": "bc-1"}
    mock_get.side_effect = [
        requests.exceptions.ReadTimeout("read timed out"),
        ok,
    ]

    data = _client().get_agent("bc-1")
    assert data["id"] == "bc-1"
    assert mock_get.call_count == 2
    assert mock_get.call_args.kwargs["timeout"] == _CURSOR_GET_TIMEOUT_SECONDS
    mock_sleep.assert_called_once()


def test_get_json_retry_budget_fits_under_finalize_http_timeout():
    # get_run_status fetches the agent and the run. Both worst cases must
    # finish inside the Actions finalize HTTP timeout (300s).
    per_call = (
        _CURSOR_GET_TIMEOUT_SECONDS * _CURSOR_GET_RETRIES
        + _CURSOR_GET_RETRY_SLEEP_SECONDS * (_CURSOR_GET_RETRIES - 1)
    )
    assert per_call * 2 < 300


@patch("bigas.resources.cto.autofix.cursor_client.time.sleep")
@patch("bigas.resources.cto.autofix.cursor_client.requests.get")
def test_get_json_retries_5xx_then_raises(mock_get, mock_sleep):
    bad = MagicMock()
    bad.status_code = 502
    bad.text = "bad gateway"
    mock_get.return_value = bad

    with pytest.raises(CursorCloudAgentError, match="502"):
        _client().get_agent("bc-1")
    assert mock_get.call_count == 3
    assert mock_sleep.call_count == 2


@patch("bigas.resources.cto.autofix.cursor_client.time.sleep")
@patch("bigas.resources.cto.autofix.cursor_client.requests.get")
def test_get_json_does_not_retry_auth_errors(mock_get, mock_sleep):
    bad = MagicMock()
    bad.status_code = 401
    bad.text = "unauthorized"
    mock_get.return_value = bad

    with pytest.raises(CursorCloudAgentError, match="auth error"):
        _client().get_agent("bc-1")
    assert mock_get.call_count == 1
    mock_sleep.assert_not_called()
