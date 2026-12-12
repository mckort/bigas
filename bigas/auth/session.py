"""Server-side sessions with signed cookie tokens."""
from __future__ import annotations

import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

from flask import Request, has_request_context, jsonify, request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from bigas.auth.credentials import get_credential, normalize_email
from bigas.storage import get_storage

COLLECTION = "auth_sessions"
SESSION_COOKIE = "bigas_session"
SESSION_MAX_AGE = timedelta(days=14)
LAST_ACTIVE_MIN_INTERVAL = timedelta(minutes=5)
SIGNER_SALT = "bigas-session"


def session_secret() -> str:
    return (os.environ.get("BIGAS_SESSION_SECRET") or "").strip()


def _serializer() -> URLSafeTimedSerializer:
    secret = session_secret()
    if not secret:
        raise RuntimeError("BIGAS_SESSION_SECRET is not configured")
    return URLSafeTimedSerializer(secret, salt=SIGNER_SALT)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def _parse_iso(text: str) -> Optional[datetime]:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _request_is_https() -> bool:
    if not has_request_context():
        return False
    if request.is_secure:
        return True
    forwarded = request.headers.get("X-Forwarded-Proto") or ""
    proto = forwarded.split(",")[0].strip().lower()
    return proto == "https"


def cookie_secure() -> bool:
    """Secure flag for the session cookie.

    Cloud Run and any non-local ``BIGAS_ENV`` always set it. A VPS behind
    HTTPS often leaves ``BIGAS_ENV`` empty, so an HTTPS request (or
    ``X-Forwarded-Proto: https``) sets it too.
    """
    if os.environ.get("K_SERVICE"):
        return True
    env = (os.environ.get("BIGAS_ENV") or "").strip().lower()
    if env not in ("", "local", "test"):
        return True
    return _request_is_https()


def sign_session_id(session_id: str) -> str:
    return _serializer().dumps({"sid": session_id})


def unsign_session_token(token: str) -> Optional[str]:
    if not token:
        return None
    try:
        payload = _serializer().loads(token, max_age=int(SESSION_MAX_AGE.total_seconds()))
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(payload, dict):
        return None
    sid = (payload.get("sid") or "").strip()
    return sid or None


def create_session(
    *,
    email: str,
    user_agent: str = "",
    ip: str = "",
) -> Tuple[str, Dict[str, Any]]:
    session_id = uuid.uuid4().hex
    cred = get_credential(email) or {}
    now = _now()
    expires = now + SESSION_MAX_AGE
    csrf_token = secrets.token_urlsafe(32)
    record = {
        "session_id": session_id,
        "email": normalize_email(email),
        "created_at": _iso(now),
        "expires_at": _iso(expires),
        "last_active_at": _iso(now),
        "csrf_token": csrf_token,
        "password_version": int(cred.get("password_version") or 0),
        "user_agent": (user_agent or "")[:500],
        "ip": (ip or "")[:128],
    }
    get_storage().documents.put(COLLECTION, session_id, record)
    return sign_session_id(session_id), record


def get_session(session_id: str) -> Optional[Dict[str, Any]]:
    if not session_id:
        return None
    data = get_storage().documents.get(COLLECTION, session_id)
    return data if isinstance(data, dict) else None


def delete_session(session_id: str) -> None:
    if session_id:
        get_storage().documents.delete(COLLECTION, session_id)


def prune_expired_sessions(*, now: Optional[datetime] = None) -> int:
    """Delete session rows whose ``expires_at`` is missing or in the past."""
    now = now or _now()
    store = get_storage().documents
    stale: list[str] = []
    for doc_id, doc in store.iter_collection(COLLECTION):
        expires = _parse_iso(str((doc or {}).get("expires_at") or ""))
        if expires is None or expires <= now:
            stale.append(doc_id)
    deleted = 0
    for doc_id in stale:
        if store.delete(COLLECTION, doc_id):
            deleted += 1
    return deleted


def session_user(record: Dict[str, Any]) -> Dict[str, Any]:
    email = normalize_email(record.get("email") or "")
    return {"uid": email, "email": email}


def validate_session_record(record: Dict[str, Any]) -> bool:
    expires = _parse_iso(str(record.get("expires_at") or ""))
    if not expires or expires <= _now():
        return False
    email = normalize_email(record.get("email") or "")
    cred = get_credential(email)
    if not cred or not cred.get("password_hash"):
        return False
    session_version = int(record.get("password_version") or 0)
    cred_version = int(cred.get("password_version") or 0)
    return session_version == cred_version


def resolve_session_token(token: str) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    session_id = unsign_session_token(token)
    if not session_id:
        return None, None
    record = get_session(session_id)
    if not record or not validate_session_record(record):
        if session_id:
            delete_session(session_id)
        return None, None
    last_active = _parse_iso(str(record.get("last_active_at") or ""))
    now = _now()
    if last_active is None or now - last_active > LAST_ACTIVE_MIN_INTERVAL:
        record = dict(record)
        record["last_active_at"] = _iso(now)
        get_storage().documents.put(COLLECTION, session_id, record)
    return session_user(record), record


def _token_from_request(req: Request) -> str:
    auth_header = req.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        bearer = auth_header[7:].strip()
        if bearer:
            return bearer
    return (req.cookies.get(SESSION_COOKIE) or "").strip()


def resolve_session_from_request(
    req: Optional[Request] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[Tuple[Any, int]]]:
    req = req or request
    token = _token_from_request(req)
    if not token:
        return None, None, (jsonify({"error": "Missing authorization token"}), 401)
    user, record = resolve_session_token(token)
    if not user:
        return None, None, (jsonify({"error": "Invalid or expired token"}), 401)
    return user, record, None


def set_session_cookie(response, signed_token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        signed_token,
        max_age=int(SESSION_MAX_AGE.total_seconds()),
        httponly=True,
        secure=cookie_secure(),
        samesite="Lax",
        path="/",
    )


def clear_session_cookie(response) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        "",
        max_age=0,
        httponly=True,
        secure=cookie_secure(),
        samesite="Lax",
        path="/",
    )


def verify_csrf(record: Optional[Dict[str, Any]], header: str) -> bool:
    if not record:
        return False
    expected = (record.get("csrf_token") or "").strip()
    provided = (header or "").strip()
    if not expected or not provided:
        return False
    return secrets.compare_digest(expected, provided)