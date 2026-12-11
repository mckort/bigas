"""X media upload client: STATUS polling, processing errors, timeouts."""
from __future__ import annotations

from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest

from bigas.providers.notifications.x import (
    MEDIA_METADATA_URL,
    MEDIA_UPLOAD_URL,
    XAccountCredentials,
    XMediaClient,
    XProvider,
    XProviderError,
    _REQUEST_TIMEOUT,
)


def _creds() -> XAccountCredentials:
    return XAccountCredentials("demo", "k", "s", "t", "ts")


def _provider() -> XProvider:
    return XProvider(credentials={"demo": _creds()})


def _response(payload):
    resp = MagicMock()
    resp.json.return_value = payload
    resp.text = ""
    resp.raise_for_status.return_value = None
    return resp


def _media_client(session) -> XMediaClient:
    with patch("bigas.providers.notifications.x._oauth_session", return_value=session):
        return XMediaClient(_creds())


def _chunked_posts(finalize_body):
    return [
        _response({"media_id_string": "42"}),
        _response({}),
        _response(finalize_body),
    ]


def _assert_timeouts(calls) -> None:
    assert calls
    for call in calls:
        assert call.kwargs["timeout"] == _REQUEST_TIMEOUT


def test_status_poll_uses_get_and_waits_until_succeeded():
    session = MagicMock()
    session.post.side_effect = _chunked_posts(
        {"processing_info": {"state": "pending", "check_after_secs": 1}}
    )
    session.get.side_effect = [
        _response({"processing_info": {"state": "in_progress", "check_after_secs": 1}}),
        _response({"processing_info": {"state": "succeeded"}}),
    ]
    client = _media_client(session)
    with patch("bigas.providers.notifications.x.time.sleep") as sleep:
        media = client.media_upload(
            filename="anim.gif",
            file=BytesIO(b"GIF89a"),
            media_category="tweet_gif",
            chunked=True,
        )
    assert media.media_id_string == "42"
    assert sleep.call_count == 2
    assert session.get.call_count == 2
    for call in session.get.call_args_list:
        assert call.args == (MEDIA_UPLOAD_URL,)
        assert call.kwargs["params"] == {"command": "STATUS", "media_id": "42"}
        assert call.kwargs["timeout"] == _REQUEST_TIMEOUT
    for call in session.post.call_args_list:
        data = call.kwargs.get("data") or {}
        assert data.get("command") != "STATUS"
    _assert_timeouts(session.post.call_args_list)
    commands = [call.kwargs["data"]["command"] for call in session.post.call_args_list]
    assert commands == ["INIT", "APPEND", "FINALIZE"]


def test_finalize_failed_state_raises_without_polling():
    session = MagicMock()
    session.post.side_effect = _chunked_posts(
        {
            "processing_info": {
                "state": "failed",
                "error": {"message": "bad format"},
            }
        }
    )
    client = _media_client(session)
    with pytest.raises(XProviderError, match="bad format"):
        client.media_upload(
            filename="anim.gif",
            file=BytesIO(b"GIF89a"),
            media_category="tweet_gif",
            chunked=True,
        )
    session.get.assert_not_called()


def test_processing_failure_accepts_non_dict_error():
    session = MagicMock()
    session.post.side_effect = _chunked_posts(
        {"processing_info": {"state": "pending", "check_after_secs": 1}}
    )
    session.get.return_value = _response(
        {"processing_info": {"state": "failed", "error": "unsupported"}}
    )
    client = _media_client(session)
    with patch("bigas.providers.notifications.x.time.sleep"):
        with pytest.raises(XProviderError, match="unsupported"):
            client.media_upload(
                filename="anim.gif",
                file=BytesIO(b"GIF89a"),
                media_category="tweet_gif",
                chunked=True,
            )


def test_processing_poll_timeout_raises():
    session = MagicMock()
    session.post.side_effect = _chunked_posts(
        {"processing_info": {"state": "in_progress", "check_after_secs": 1}}
    )
    session.get.return_value = _response(
        {"processing_info": {"state": "pending", "check_after_secs": 1}}
    )
    client = _media_client(session)
    with patch("bigas.providers.notifications.x.time.sleep") as sleep:
        with pytest.raises(XProviderError, match="timed out"):
            client.media_upload(
                filename="anim.gif",
                file=BytesIO(b"GIF89a"),
                media_category="tweet_gif",
                chunked=True,
            )
    assert session.get.call_count == 60
    assert sleep.call_count == 60


def test_gif_without_gif_filename_sends_gif_media_type():
    session = MagicMock()
    session.post.side_effect = [
        *_chunked_posts({"media_id_string": "42"}),
        _response({}),
    ]
    with patch("bigas.providers.notifications.x._oauth_session", return_value=session):
        media_id = _provider().upload_media(
            "demo",
            b"GIF89a",
            filename="",
            content_type="image/gif",
            alt_text="spinning logo",
        )
    assert media_id == "42"
    init = session.post.call_args_list[0].kwargs["data"]
    assert init["command"] == "INIT"
    assert init["media_type"] == "image/gif"
    assert init["media_category"] == "tweet_gif"
    meta = session.post.call_args_list[-1]
    assert meta.args == (MEDIA_METADATA_URL,)
    assert meta.kwargs["json"]["alt_text"]["text"] == "spinning logo"
    _assert_timeouts(session.post.call_args_list)
    session.close.assert_called_once()


def test_extensionless_gif_content_type_sends_gif_media_type():
    session = MagicMock()
    session.post.side_effect = _chunked_posts({"media_id_string": "42"})
    with patch("bigas.providers.notifications.x._oauth_session", return_value=session):
        media_id = _provider().upload_media(
            "demo",
            b"GIF89a",
            filename="upload",
            content_type="image/gif; charset=binary",
        )
    assert media_id == "42"
    init = session.post.call_args_list[0].kwargs["data"]
    assert init["media_type"] == "image/gif"
    assert init["media_category"] == "tweet_gif"
    session.close.assert_called_once()


def test_simple_upload_and_tweet_use_timeout_and_close_session():
    session = MagicMock()
    session.post.side_effect = [
        _response({"media_id_string": "pic"}),
        _response({}),
    ]
    with patch("bigas.providers.notifications.x._oauth_session", return_value=session):
        media_id = _provider().upload_media(
            "demo",
            b"\x89PNG",
            filename="a.png",
            content_type="image/png",
            alt_text="a photo",
        )
    assert media_id == "pic"
    _assert_timeouts(session.post.call_args_list)
    assert session.post.call_args_list[0].args == (MEDIA_UPLOAD_URL,)
    assert session.post.call_args_list[1].args == (MEDIA_METADATA_URL,)
    session.close.assert_called_once()

    tweet_session = MagicMock()
    tweet_session.post.return_value = _response({"data": {"id": "99"}})
    with patch("bigas.providers.notifications.x._oauth_session", return_value=tweet_session):
        ids = _provider().post_thread("demo", ["hello"])
    assert ids == ["99"]
    assert tweet_session.post.call_args.kwargs["timeout"] == _REQUEST_TIMEOUT
    tweet_session.close.assert_called_once()


def test_owned_session_closes_when_processing_fails():
    session = MagicMock()
    session.post.side_effect = _chunked_posts(
        {"processing_info": {"state": "failed", "error": {"message": "nope"}}}
    )
    with patch("bigas.providers.notifications.x._oauth_session", return_value=session):
        with pytest.raises(XProviderError, match="nope"):
            _provider().upload_media(
                "demo",
                b"GIF89a",
                filename="anim.gif",
                content_type="image/gif",
            )
    session.close.assert_called_once()
