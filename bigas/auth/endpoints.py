"""HTTP routes for local owner authentication."""
from __future__ import annotations

import logging
import os

from flask import Blueprint, jsonify, request

from bigas.auth import credentials, rate_limit
from bigas.auth.crypto import verify_password
from bigas.auth.session import (
    SESSION_COOKIE,
    clear_session_cookie,
    create_session,
    delete_session,
    prune_expired_sessions,
    resolve_session_from_request,
    set_session_cookie,
    unsign_session_token,
)
from bigas.chat.auth import chat_admin_emails, chat_auth_mode, is_chat_allowed

logger = logging.getLogger(__name__)

local_auth_bp = Blueprint("local_auth", __name__)


def magic_link_configured() -> bool:
    host = (os.environ.get("BIGAS_EMAIL_SMTP_SERVER") or "").strip()
    port = (os.environ.get("BIGAS_EMAIL_SMTP_PORT") or "").strip()
    return bool(host and port)


def send_magic_link(email: str) -> None:
    """Fast-follow: email magic-link sign-in when SMTP is configured."""
    if not magic_link_configured():
        return
    logger.debug("Magic-link sign-in is not implemented yet (smtp configured for %s)", email)


@local_auth_bp.route("/api/auth/mode", methods=["GET"])
def auth_mode():
    mode = chat_auth_mode()
    payload = {"mode": mode}
    if mode == "local":
        payload["magic_link"] = magic_link_configured()
    return jsonify(payload)


@local_auth_bp.route("/api/auth/session", methods=["GET"])
def auth_session():
    if chat_auth_mode() != "local":
        return jsonify({"error": "Not available"}), 404
    user, record, err = resolve_session_from_request()
    if err:
        response = err[0]
        clear_session_cookie(response)
        return response, err[1]
    if not user or not is_chat_allowed(user):
        response = jsonify({"error": "This account is not allowed to use Bigas chat."})
        clear_session_cookie(response)
        return response, 403
    return jsonify(
        {
            "authenticated": True,
            "email": user["email"],
            "csrf_token": record.get("csrf_token") if record else "",
        }
    )


@local_auth_bp.route("/api/auth/login", methods=["POST"])
def auth_login():
    if chat_auth_mode() != "local":
        return jsonify({"error": "Not available"}), 404
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        body = {}
    email_raw = body.get("email")
    password = body.get("password")
    # ProxyFix rewrites remote_addr from the trusted hop when
    # TRUST_PROXY_HEADERS is on. A client-supplied X-Forwarded-For is not
    # read here: the leftmost entry is attacker-controlled, and an empty
    # header must not replace the peer address.
    ip = (request.remote_addr or "").strip() or "unknown"
    email = credentials.normalize_email(email_raw) if isinstance(email_raw, str) else ""

    allowed, retry_after = rate_limit.check_allowed(ip=ip, email=email)
    if not allowed:
        response = jsonify({"error": "Too many login attempts. Try again later."})
        if retry_after:
            response.headers["Retry-After"] = str(retry_after)
        return response, 429

    generic_error = jsonify({"error": "Invalid email or password"})

    if not isinstance(email_raw, str) or not isinstance(password, str):
        return generic_error, 400

    if not email or email not in chat_admin_emails():
        rate_limit.record_failure(ip=ip, email=email)
        return generic_error, 401

    cred = credentials.get_credential(email)
    if not cred or not verify_password(password, str(cred.get("password_hash") or "")):
        rate_limit.record_failure(ip=ip, email=email)
        return generic_error, 401

    rate_limit.reset_failures(ip=ip, email=email)
    signed, record = create_session(
        email=email,
        user_agent=request.headers.get("User-Agent") or "",
        ip=ip,
    )
    response = jsonify(
        {
            "user": {"email": email},
            "csrf_token": record.get("csrf_token"),
            "session_token": signed,
        }
    )
    set_session_cookie(response, signed)
    return response


@local_auth_bp.route("/api/auth/logout", methods=["POST"])
def auth_logout():
    if chat_auth_mode() != "local":
        return jsonify({"error": "Not available"}), 404
    # Bearer first, matching session resolution, then the cookie. Revoke both
    # when they name different server sessions.
    tokens: list[str] = []
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        bearer = auth_header[7:].strip()
        if bearer:
            tokens.append(bearer)
    cookie = (request.cookies.get(SESSION_COOKIE) or "").strip()
    if cookie and cookie not in tokens:
        tokens.append(cookie)
    for token in tokens:
        session_id = unsign_session_token(token)
        if session_id:
            delete_session(session_id)
    response = jsonify({"ok": True})
    clear_session_cookie(response)
    return response


@local_auth_bp.route("/tasks/auth/prune-expired", methods=["POST"])
def auth_prune_expired():
    """Delete expired owner sessions and stale login rate-limit rows.

    Scheduled daily. ``app.py`` requires the scheduler access key before
    this handler runs.
    """
    sessions_deleted = prune_expired_sessions()
    rate_limits_deleted = rate_limit.prune_expired_rate_limits()
    return jsonify(
        {
            "ok": True,
            "sessions_deleted": sessions_deleted,
            "rate_limits_deleted": rate_limits_deleted,
        }
    )