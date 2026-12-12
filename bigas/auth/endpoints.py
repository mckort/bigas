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
    resolve_session_from_request,
    resolve_session_token,
    set_session_cookie,
    unsign_session_token,
)
from bigas.chat.auth import chat_admin_emails, chat_auth_mode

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
    body = request.get_json(silent=True) or {}
    email = credentials.normalize_email(body.get("email") or "")
    password = body.get("password") or ""
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()

    allowed, retry_after = rate_limit.check_allowed(ip=ip, email=email)
    if not allowed:
        response = jsonify({"error": "Too many login attempts. Try again later."})
        if retry_after:
            response.headers["Retry-After"] = str(retry_after)
        return response, 429

    generic_error = jsonify({"error": "Invalid email or password"})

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
    token = (
        (request.cookies.get(SESSION_COOKIE) or "").strip()
        or (
            request.headers.get("Authorization", "").replace("Bearer ", "", 1).strip()
            if request.headers.get("Authorization", "").startswith("Bearer ")
            else ""
        )
    )
    session_id = unsign_session_token(token)
    if session_id:
        delete_session(session_id)
    response = jsonify({"ok": True})
    clear_session_cookie(response)
    return response