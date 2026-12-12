"""Firebase JWT verification, local password sessions, and dev-mode auth for the chat API."""
from __future__ import annotations

import hmac
import logging
import os
from functools import wraps
from typing import Any, Callable, Dict, Optional, Tuple

from flask import g, jsonify, request

logger = logging.getLogger(__name__)

_firebase_initialized = False

_LOCAL_CSRF_EXEMPT = {
    "/api/auth/login",
    "/api/auth/logout",
}


def _init_firebase() -> bool:
    global _firebase_initialized
    if _firebase_initialized:
        return True

    project_id = (os.environ.get("FIREBASE_PROJECT_ID") or os.environ.get("GOOGLE_PROJECT_ID") or "").strip()
    if not project_id:
        return False

    try:
        import firebase_admin
        from firebase_admin import credentials

        if not firebase_admin._apps:
            cred_json = (os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON") or "").strip()
            if cred_json:
                import json

                cred = credentials.Certificate(json.loads(cred_json))
                firebase_admin.initialize_app(cred, {"projectId": project_id})
            else:
                firebase_admin.initialize_app(options={"projectId": project_id})
        _firebase_initialized = True
        return True
    except Exception:
        return False


def _is_local_runtime() -> bool:
    if os.environ.get("K_SERVICE"):
        return False
    env = (os.environ.get("BIGAS_ENV") or "").strip().lower()
    return env in ("", "local", "test")


def chat_auth_mode() -> str:
    mode = (os.environ.get("CHAT_AUTH_MODE") or "").strip().lower()
    if mode in ("dev", "firebase", "local"):
        return mode
    if _init_firebase():
        return "firebase"
    if _is_local_runtime():
        logger.warning(
            "Firebase auth is not configured; falling back to dev auth mode for local runtime."
        )
        return "dev"
    logger.error(
        "Firebase auth initialization failed in a non-local environment; refusing dev auth fallback."
    )
    return "firebase"


def _warn_if_local_passwords_missing() -> None:
    from bigas.auth.credentials import any_admin_has_password
    from bigas.auth.session import session_secret

    admins = chat_admin_emails()
    if not admins:
        return
    if any_admin_has_password(admins):
        return
    logger.warning(
        "CHAT_AUTH_MODE=local but no owner passwords are set yet. "
        "Run: python -m bigas auth set-password <email> for each address in CHAT_ADMIN_EMAILS."
    )


def validate_chat_auth_config() -> None:
    mode = chat_auth_mode()
    if mode == "firebase":
        if not chat_admin_emails():
            raise RuntimeError(
                "CHAT_ADMIN_EMAILS must be set with at least one admin email when running "
                "in Firebase auth mode."
            )
        return
    if mode != "local":
        return
    from bigas.auth.session import session_secret

    if not session_secret():
        raise RuntimeError(
            "BIGAS_SESSION_SECRET must be set when CHAT_AUTH_MODE=local. "
            "Generate one with: python -c \"import secrets; print(secrets.token_urlsafe(32))\""
        )
    if not chat_admin_emails():
        raise RuntimeError(
            "CHAT_ADMIN_EMAILS must list at least one owner email when CHAT_AUTH_MODE=local."
        )
    _warn_if_local_passwords_missing()


def reset_chat_auth_state_for_tests() -> None:
    global _firebase_initialized
    _firebase_initialized = False


def verify_firebase_token(token: str) -> Optional[Dict[str, Any]]:
    if not _init_firebase():
        return None
    try:
        from firebase_admin import auth

        decoded = auth.verify_id_token(token)
        return {
            "uid": decoded.get("uid") or decoded.get("sub"),
            "email": decoded.get("email") or "",
        }
    except Exception:
        return None


def verify_dev_token(token: str) -> Optional[Dict[str, Any]]:
    expected = (os.environ.get("CHAT_DEV_TOKEN") or "").strip()
    if not expected or not token:
        return None
    provided = token.strip().encode("utf-8")
    if not hmac.compare_digest(provided, expected.encode("utf-8")):
        return None
    return {"uid": "dev-user", "email": "dev@bigas.local"}


def _authenticate_local() -> Tuple[Optional[Dict[str, Any]], Optional[Any]]:
    from bigas.auth.session import SESSION_COOKIE, resolve_session_from_request, verify_csrf

    auth_header = request.headers.get("Authorization", "")
    has_bearer = auth_header.startswith("Bearer ") and bool(auth_header[7:].strip())
    user, session, err = resolve_session_from_request()
    if err:
        return None, err
    g.local_auth_session = session
    cookie_present = bool((request.cookies.get(SESSION_COOKIE) or "").strip())
    if (
        cookie_present
        and not has_bearer
        and request.method not in ("GET", "HEAD", "OPTIONS")
        and request.path.rstrip("/") not in _LOCAL_CSRF_EXEMPT
        and not verify_csrf(session, request.headers.get("X-CSRF-Token", ""))
    ):
        return None, (jsonify({"error": "CSRF token missing or invalid"}), 403)
    return user, None


def authenticate_request() -> Tuple[Optional[Dict[str, Any]], Optional[Any]]:
    mode = chat_auth_mode()
    if mode == "local":
        user, err = _authenticate_local()
    else:
        auth_header = request.headers.get("Authorization", "")
        token = (
            auth_header.replace("Bearer ", "", 1).strip()
            if auth_header.startswith("Bearer ")
            else ""
        )
        if not token:
            return None, (jsonify({"error": "Missing authorization token"}), 401)
        user = verify_firebase_token(token) if mode == "firebase" else verify_dev_token(token)
        err = None
        if not user:
            err = (jsonify({"error": "Invalid or expired token"}), 401)

    if err:
        return None, err
    if not is_chat_allowed(user):
        return None, (
            jsonify({"error": "This account is not allowed to use Bigas chat."}),
            403,
        )
    return user, None


def _parse_email_list(raw: str) -> set[str]:
    return {email.strip().lower() for email in (raw or "").split(",") if email.strip()}


def chat_allowed_emails() -> set[str]:
    """Emails permitted to use chat. Empty set means no allowlist (open)."""
    raw = (os.environ.get("CHAT_ALLOWED_EMAILS") or "").strip()
    if raw == "*":
        return set()
    explicit = _parse_email_list(raw)
    if explicit:
        return explicit
    return _parse_email_list(os.environ.get("CHAT_ADMIN_EMAILS") or "")


def chat_admin_emails() -> set[str]:
    raw = (os.environ.get("CHAT_ADMIN_EMAILS") or "").strip()
    if not raw and chat_auth_mode() == "dev":
        return {"dev@bigas.local"}
    return _parse_email_list(raw)


def is_chat_admin(user: Dict[str, Any]) -> bool:
    email = (user.get("email") or "").strip().lower()
    return bool(email) and email in chat_admin_emails()


def is_chat_allowed(user: Dict[str, Any]) -> bool:
    mode = chat_auth_mode()
    if mode == "local":
        email = (user.get("email") or "").strip().lower()
        return bool(email) and email in chat_admin_emails()
    if mode != "firebase":
        return True
    allowed = chat_allowed_emails()
    if not allowed:
        return True
    email = (user.get("email") or "").strip().lower()
    return bool(email) and email in allowed


def _bind_ticket_actor(user: Dict[str, Any]) -> None:
    from bigas.tickets.actors import human_actor_from_user

    g.ticket_actor = human_actor_from_user(user)


def require_chat_auth(view: Callable):
    @wraps(view)
    def wrapper(*args, **kwargs):
        user, err = authenticate_request()
        if err:
            return err
        g.chat_user = user
        _bind_ticket_actor(user)
        return view(*args, **kwargs)

    return wrapper


def verify_callback_secret() -> bool:
    secret = (os.environ.get("CHAT_CALLBACK_SECRET") or os.environ.get("BIGAS_ACCESS_KEYS") or "").split(",")[0].strip()
    if not secret:
        return False
    provided = request.headers.get("X-Bigas-Chat-Callback") or request.headers.get("Authorization", "").replace("Bearer ", "", 1).strip()
    return bool(provided and provided == secret)