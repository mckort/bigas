"""Cursor GET retries so autofix finalize survives transient timeouts."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from bigas.resources.cto.autofix.cursor_client import (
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
    mock_sleep.assert_called_once()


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
