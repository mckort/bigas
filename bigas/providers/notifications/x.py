"""X (Twitter) notification / posting provider.

Credentials are loaded from env (Secret Manager in production). Multi-account
support uses X_ACCOUNTS plus per-account or shared OAuth 1.0a keys.
"""
from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import time
from dataclasses import dataclass
from io import BytesIO
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Sequence

from bigas.providers.notifications.base import NotificationChannel

logger = logging.getLogger(__name__)

TWEET_MAX_CHARS = 280
MAX_MEDIA_PER_TWEET = 4
MEDIA_UPLOAD_URL = "https://upload.twitter.com/1.1/media/upload.json"
MEDIA_METADATA_URL = "https://upload.twitter.com/1.1/media/metadata/create.json"
CREATE_TWEET_URL = "https://api.x.com/2/tweets"
MEDIA_CHUNK_BYTES = 4 * 1024 * 1024
# (connect, read). requests defaults to no timeout and would hang the worker.
_REQUEST_TIMEOUT = (10, 30)


class XProviderError(RuntimeError):
    pass


class XProviderPartialPostError(XProviderError):
    """Raised when one or more tweets in a thread posted before a later tweet failed."""

    def __init__(self, message: str, *, posted_ids: List[str]) -> None:
        super().__init__(message)
        self.posted_ids = list(posted_ids)


@dataclass(frozen=True)
class XAccountCredentials:
    account: str
    api_key: str
    api_secret: str
    access_token: str
    access_secret: str


def _oauth_session(creds: XAccountCredentials):
    try:
        from requests_oauthlib import OAuth1Session
    except ImportError as e:
        raise XProviderError(
            "requests-oauthlib is required to post to X. Install it via requirements.txt."
        ) from e
    return OAuth1Session(
        client_key=creds.api_key,
        client_secret=creds.api_secret,
        resource_owner_key=creds.access_token,
        resource_owner_secret=creds.access_secret,
    )


def _raise_for_response(resp: Any, *, context: str) -> None:
    try:
        resp.raise_for_status()
    except Exception as e:
        detail = ""
        try:
            detail = (resp.text or "")[:500]
        except Exception:
            pass
        msg = context if not detail else f"{context}: {detail}"
        raise XProviderError(msg) from e


class XTweetClient:
    """X API v2 tweet creation via OAuth 1.0a user context."""

    def __init__(self, creds: XAccountCredentials) -> None:
        self._session = _oauth_session(creds)

    def close(self) -> None:
        session = getattr(self, "_session", None)
        self._session = None
        if session is not None:
            session.close()

    def create_tweet(self, **kwargs: Any) -> Any:
        body: Dict[str, Any] = {"text": kwargs["text"]}
        reply_to = kwargs.get("in_reply_to_tweet_id")
        if reply_to:
            body["reply"] = {"in_reply_to_tweet_id": str(reply_to)}
        media_ids = kwargs.get("media_ids")
        if media_ids:
            body["media"] = {"media_ids": [str(mid) for mid in media_ids]}
        resp = self._session.post(CREATE_TWEET_URL, json=body, timeout=_REQUEST_TIMEOUT)
        _raise_for_response(resp, context="X API create_tweet failed")
        payload = resp.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        return SimpleNamespace(data=data if isinstance(data, dict) else payload)


class XMediaClient:
    """X API v1.1 media upload (simple and chunked) plus alt-text metadata."""

    def __init__(self, creds: XAccountCredentials) -> None:
        self._session = _oauth_session(creds)

    def close(self) -> None:
        session = getattr(self, "_session", None)
        self._session = None
        if session is not None:
            session.close()

    def media_upload(self, **kwargs: Any) -> Any:
        filename = (kwargs.get("filename") or "media").strip() or "media"
        file_obj = kwargs.get("file")
        media_category = (kwargs.get("media_category") or "").strip()
        chunked = bool(kwargs.get("chunked"))
        if file_obj is None:
            raise XProviderError("X media upload requires file bytes")
        payload = file_obj.read() if hasattr(file_obj, "read") else bytes(file_obj or b"")
        if not payload:
            raise XProviderError("X media upload received empty file")
        if chunked:
            media_id = self._chunked_upload(payload, filename, media_category)
        else:
            media_id = self._simple_upload(payload, filename, media_category)
        return SimpleNamespace(media_id_string=media_id)

    def create_media_metadata(self, media_id: str, alt_text: str) -> None:
        body = {"media_id": str(media_id), "alt_text": {"text": str(alt_text)}}
        resp = self._session.post(MEDIA_METADATA_URL, json=body, timeout=_REQUEST_TIMEOUT)
        _raise_for_response(resp, context="X media metadata failed")

    def _guess_media_type(self, filename: str) -> str:
        mime, _ = mimetypes.guess_type(filename)
        return (mime or "application/octet-stream").split(";", 1)[0].strip().lower()

    def _simple_upload(self, data: bytes, filename: str, media_category: str) -> str:
        files = {"media": (filename, BytesIO(data))}
        form: Dict[str, str] = {}
        if media_category:
            form["media_category"] = media_category
        resp = self._session.post(
            MEDIA_UPLOAD_URL,
            data=form or None,
            files=files,
            timeout=_REQUEST_TIMEOUT,
        )
        _raise_for_response(resp, context="X media upload failed")
        return _media_id_from_json(resp.json())

    def _chunked_upload(self, data: bytes, filename: str, media_category: str) -> str:
        media_type = self._guess_media_type(filename)
        # guess_type("image.jpg") is image/jpeg. X rejects that with tweet_gif.
        if media_category == "tweet_gif":
            media_type = "image/gif"
        init_data: Dict[str, str] = {
            "command": "INIT",
            "total_bytes": str(len(data)),
            "media_type": media_type,
        }
        if media_category:
            init_data["media_category"] = media_category
        resp = self._session.post(MEDIA_UPLOAD_URL, data=init_data, timeout=_REQUEST_TIMEOUT)
        _raise_for_response(resp, context="X chunked media INIT failed")
        media_id = _media_id_from_json(resp.json())
        segment_index = 0
        offset = 0
        while offset < len(data):
            chunk = data[offset : offset + MEDIA_CHUNK_BYTES]
            files = {"media": (filename, BytesIO(chunk))}
            append_data = {
                "command": "APPEND",
                "media_id": media_id,
                "segment_index": str(segment_index),
            }
            resp = self._session.post(
                MEDIA_UPLOAD_URL,
                data=append_data,
                files=files,
                timeout=_REQUEST_TIMEOUT,
            )
            _raise_for_response(resp, context="X chunked media APPEND failed")
            segment_index += 1
            offset += len(chunk)
        finalize_data = {"command": "FINALIZE", "media_id": media_id}
        resp = self._session.post(
            MEDIA_UPLOAD_URL,
            data=finalize_data,
            timeout=_REQUEST_TIMEOUT,
        )
        _raise_for_response(resp, context="X chunked media FINALIZE failed")
        finalized = resp.json()
        processing = finalized.get("processing_info") if isinstance(finalized, dict) else None
        if isinstance(processing, dict):
            self._wait_for_processing(media_id, processing)
        return media_id

    def _raise_if_processing_failed(self, processing: Dict[str, Any]) -> None:
        state = str(processing.get("state") or "").lower()
        if state != "failed":
            return
        err = processing.get("error") or {}
        if isinstance(err, dict):
            detail = err.get("message") or err
        else:
            detail = err
        raise XProviderError(f"X media processing failed: {detail}")

    def _wait_for_processing(self, media_id: str, processing: Dict[str, Any]) -> None:
        self._raise_if_processing_failed(processing)
        state = str(processing.get("state") or "").lower()
        checks = 0
        while state in {"pending", "in_progress"} and checks < 60:
            wait_secs = int(processing.get("check_after_secs") or 1)
            time.sleep(max(wait_secs, 1))
            # STATUS is a GET; INIT, APPEND, and FINALIZE stay POST.
            resp = self._session.get(
                MEDIA_UPLOAD_URL,
                params={"command": "STATUS", "media_id": media_id},
                timeout=_REQUEST_TIMEOUT,
            )
            _raise_for_response(resp, context="X media processing STATUS failed")
            body = resp.json()
            processing = body.get("processing_info") if isinstance(body, dict) else {}
            if not isinstance(processing, dict):
                return
            self._raise_if_processing_failed(processing)
            state = str(processing.get("state") or "").lower()
            checks += 1
        if state != "succeeded":
            raise XProviderError(
                f"X media processing timed out (state={state or 'unknown'})"
            )


def _media_id_from_json(payload: Any) -> str:
    if not isinstance(payload, dict):
        raise XProviderError("X media upload returned unexpected response")
    media_id = _media_id_from_response(payload)
    if not media_id:
        raise XProviderError("X media upload returned no media id")
    return media_id


def parse_account_names(raw: Optional[str] = None) -> List[str]:
    value = (raw if raw is not None else os.environ.get("X_ACCOUNTS") or "").strip()
    if not value:
        return []
    names: List[str] = []
    seen = set()
    for part in re.split(r"[\s,;]+", value):
        name = part.strip().lstrip("@")
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        names.append(name)
    return names


def account_env_suffix(account: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", (account or "").strip().lstrip("@"))
    return cleaned.strip("_").upper()


def _suffixes_for_account(account: str) -> List[str]:
    """Env-name suffixes to try for an X handle.

    Secrets for @vcfieldassistan were first created as VCFIELDASSISAN (missing T).
    Keep that alias so existing Secret Manager names still load.
    """
    name = (account or "").strip().lstrip("@")
    primary = account_env_suffix(name)
    suffixes = [primary]
    if name.lower() == "vcfieldassistan" and "VCFIELDASSISAN" not in suffixes:
        suffixes.append("VCFIELDASSISAN")
    return suffixes


def _env_with_suffixes(prefix: str, suffixes: List[str]) -> str:
    for suffix in suffixes:
        value = _env(f"{prefix}_{suffix}")
        if value:
            return value
    return ""


def clamp_tweet(text: str, *, limit: int = TWEET_MAX_CHARS) -> str:
    value = (text or "").strip()
    if len(value) <= limit:
        return value
    if limit <= 1:
        return value[:limit]
    return value[: limit - 1].rstrip() + "…"


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _credentials_from_json() -> Dict[str, XAccountCredentials]:
    raw = _env("X_CREDENTIALS_JSON")
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as e:
        raise XProviderError(f"X_CREDENTIALS_JSON is not valid JSON: {e}") from e
    if not isinstance(payload, dict):
        raise XProviderError("X_CREDENTIALS_JSON must be an object of account → credentials")
    out: Dict[str, XAccountCredentials] = {}
    for account, creds in payload.items():
        name = str(account or "").strip().lstrip("@")
        if not name or not isinstance(creds, dict):
            continue
        item = XAccountCredentials(
            account=name,
            api_key=str(creds.get("api_key") or creds.get("consumer_key") or "").strip(),
            api_secret=str(creds.get("api_secret") or creds.get("consumer_secret") or "").strip(),
            access_token=str(creds.get("access_token") or "").strip(),
            access_secret=str(
                creds.get("access_secret")
                or creds.get("access_token_secret")
                or ""
            ).strip(),
        )
        if all((item.api_key, item.api_secret, item.access_token, item.access_secret)):
            out[name.lower()] = item
    return out


def _credentials_for_account(
    account: str,
    *,
    json_creds: Optional[Dict[str, XAccountCredentials]] = None,
    allow_shared_user_tokens: bool = True,
) -> Optional[XAccountCredentials]:
    name = (account or "").strip().lstrip("@")
    if not name:
        return None
    blob = json_creds if json_creds is not None else _credentials_from_json()
    from_json = blob.get(name.lower())
    if from_json:
        return from_json

    suffixes = _suffixes_for_account(name)
    api_key = _env_with_suffixes("X_API_KEY", suffixes) or _env("X_API_KEY")
    api_secret = _env_with_suffixes("X_API_SECRET", suffixes) or _env("X_API_SECRET")
    access_token = _env_with_suffixes("X_ACCESS_TOKEN", suffixes)
    access_secret = (
        _env_with_suffixes("X_ACCESS_SECRET", suffixes)
        or _env_with_suffixes("X_ACCESS_TOKEN_SECRET", suffixes)
    )
    if allow_shared_user_tokens:
        access_token = access_token or _env("X_ACCESS_TOKEN")
        access_secret = (
            access_secret
            or _env("X_ACCESS_SECRET")
            or _env("X_ACCESS_TOKEN_SECRET")
        )
    if not all((api_key, api_secret, access_token, access_secret)):
        missing = [
            label
            for label, value in (
                ("api_key", api_key),
                ("api_secret", api_secret),
                ("access_token", access_token),
                ("access_secret", access_secret),
            )
            if not value
        ]
        logger.warning(
            "Incomplete X credentials for account %s (missing %s)",
            name,
            ", ".join(missing) or "unknown",
        )
        return None
    return XAccountCredentials(
        account=name,
        api_key=api_key,
        api_secret=api_secret,
        access_token=access_token,
        access_secret=access_secret,
    )


def load_account_credentials(
    accounts: Optional[List[str]] = None,
) -> Dict[str, XAccountCredentials]:
    json_creds = _credentials_from_json()
    names = list(accounts) if accounts is not None else parse_account_names()
    if not names:
        names = [c.account for c in json_creds.values()]
    if not names and _credentials_for_account("default", json_creds=json_creds):
        names = ["default"]

    loaded: Dict[str, XAccountCredentials] = {}
    allow_shared = len(names) <= 1
    for name in names:
        creds = _credentials_for_account(
            name,
            json_creds=json_creds,
            allow_shared_user_tokens=allow_shared,
        )
        if creds:
            loaded[name.lower()] = creds
    logger.info(
        "Loaded X credentials for: %s (from X_ACCOUNTS=%s)",
        ", ".join(loaded.keys()) or "(none)",
        ",".join(parse_account_names()) or "(empty)",
    )
    return loaded


class XProvider(NotificationChannel):
    name = "x"
    display_name = "X (Twitter)"

    def __init__(
        self,
        *,
        credentials: Optional[Dict[str, XAccountCredentials]] = None,
        client_factory: Optional[Callable[[XAccountCredentials], Any]] = None,
        media_api_factory: Optional[Callable[[XAccountCredentials], Any]] = None,
    ) -> None:
        self._credentials = credentials if credentials is not None else load_account_credentials()
        self._client_factory = client_factory
        self._media_api_factory = media_api_factory

    @classmethod
    def is_configured(cls) -> bool:
        try:
            return bool(load_account_credentials())
        except XProviderError:
            logger.warning("X provider credentials are invalid", exc_info=True)
            return False

    def configured_accounts(self) -> List[str]:
        return [c.account for c in self._credentials.values()]

    def send(self, message: str, channel_hint: Optional[str] = None) -> bool:
        text = clamp_tweet(message)
        if not text:
            return False
        account = (channel_hint or "").strip().lstrip("@")
        if not account:
            accounts = self.configured_accounts()
            if not accounts:
                return False
            account = accounts[0]
        try:
            self.post_thread(account, [text])
            return True
        except Exception:
            logger.error("Failed to post to X account %s", account, exc_info=True)
            return False

    def upload_media(
        self,
        account_name: str,
        data: bytes,
        *,
        filename: str,
        content_type: str = "",
        alt_text: str = "",
    ) -> str:
        """Upload image bytes via the v1.1 media endpoint; returns media_id."""
        payload = data or b""
        if not payload:
            raise XProviderError("No image bytes to upload")
        creds = self._credentials.get((account_name or "").strip().lstrip("@").lower())
        if creds is None:
            raise XProviderError(f"No X credentials configured for account '{account_name}'")
        api = self._media_api(creds)
        try:
            name = (filename or "image.jpg").strip() or "image.jpg"
            mime = (content_type or "").split(";", 1)[0].strip().lower()
            category = (
                "tweet_gif"
                if mime == "image/gif" or name.lower().endswith(".gif")
                else "tweet_image"
            )
            # Animated GIFs must use chunked INIT/APPEND/FINALIZE. media_category
            # is ignored unless chunked=True, and photos stay on the simple upload.
            upload_kwargs: Dict[str, Any] = {
                "filename": name,
                "file": BytesIO(payload),
                "media_category": category,
            }
            if category == "tweet_gif":
                upload_kwargs["chunked"] = True
            try:
                media = api.media_upload(**upload_kwargs)
            except Exception as e:
                raise XProviderError(f"X media upload failed: {e}") from e
            media_id = _media_id_from_response(media)
            if not media_id:
                raise XProviderError("X media upload returned no media id")
            description = (alt_text or "").strip()[:1000]
            if description:
                try:
                    api.create_media_metadata(media_id, description)
                except Exception as e:
                    raise XProviderError(f"X media alt text failed: {e}") from e
            return media_id
        finally:
            if self._media_api_factory is None:
                api.close()

    def post_thread(
        self,
        account_name: str,
        tweets: List[str],
        *,
        media_ids: Optional[Sequence[str]] = None,
    ) -> List[str]:
        texts = [clamp_tweet(t) for t in tweets if clamp_tweet(t)]
        if not texts:
            raise XProviderError("No tweet text to post")
        creds = self._credentials.get((account_name or "").strip().lstrip("@").lower())
        if creds is None:
            raise XProviderError(f"No X credentials configured for account '{account_name}'")
        client = self._client(creds)
        try:
            first_media = [
                str(mid).strip()
                for mid in (media_ids or [])
                if str(mid).strip()
            ][:MAX_MEDIA_PER_TWEET]
            posted_ids: List[str] = []
            reply_to: Optional[str] = None
            for index, text in enumerate(texts):
                kwargs: Dict[str, Any] = {"text": text}
                if reply_to:
                    kwargs["in_reply_to_tweet_id"] = reply_to
                if index == 0 and first_media:
                    kwargs["media_ids"] = first_media
                try:
                    response = client.create_tweet(**kwargs)
                    tweet_id = _tweet_id_from_response(response)
                    if not tweet_id:
                        raise XProviderError("X API create_tweet returned no tweet id")
                except XProviderError as e:
                    if posted_ids:
                        raise XProviderPartialPostError(str(e), posted_ids=list(posted_ids)) from e
                    raise
                except Exception as e:
                    if posted_ids:
                        raise XProviderPartialPostError(str(e), posted_ids=list(posted_ids)) from e
                    raise XProviderError(str(e)) from e
                posted_ids.append(tweet_id)
                reply_to = tweet_id
            return posted_ids
        finally:
            if self._client_factory is None:
                client.close()

    def _client(self, creds: XAccountCredentials) -> Any:
        if self._client_factory:
            return self._client_factory(creds)
        return XTweetClient(creds)

    def _media_api(self, creds: XAccountCredentials) -> Any:
        if self._media_api_factory:
            return self._media_api_factory(creds)
        return XMediaClient(creds)


def _tweet_id_from_response(response: Any) -> str:
    data = getattr(response, "data", None)
    if isinstance(data, dict):
        return str(data.get("id") or "").strip()
    if isinstance(data, list) and data:
        first = data[0]
        if isinstance(first, dict):
            return str(first.get("id") or "").strip()
    if isinstance(response, dict):
        inner = response.get("data") or {}
        if isinstance(inner, dict):
            return str(inner.get("id") or "").strip()
    return ""


def _media_id_from_response(media: Any) -> str:
    for attr in ("media_id_string", "media_id"):
        value = getattr(media, attr, None)
        if value is not None and str(value).strip():
            return str(value).strip()
    if isinstance(media, dict):
        for key in ("media_id_string", "media_id"):
            value = media.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()
    return ""