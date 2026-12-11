"""Shared access-key auth for Bigas HTTP/MCP endpoints."""
from __future__ import annotations

import hmac
import os
from functools import wraps
from typing import Callable, Optional

from flask import current_app, jsonify, request

from bigas.mcp_urls import oauth_protected_resource_url
from bigas.resources.product.jira_automation.service import verify_webhook_secret


def www_authenticate_value() -> str:
    return f'Bearer realm="bigas-mcp", resource_metadata="{oauth_protected_resource_url()}"'


def unauthorized_response(payload):
    """401 with resource_metadata so Claude can discover OAuth; Cursor still sends a key."""
    response = jsonify(payload)
    response.status_code = 401
    response.headers["WWW-Authenticate"] = www_authenticate_value()
    return response


def _unauthorized(payload):
    return unauthorized_response(payload)


def resolve_access_mode() -> str:
    """
    Effective BIGAS_ACCESS_MODE from the environment.

    Defaults to open only for explicit local dev (BIGAS_ENV=local, not on Cloud Run).
    """
    from bigas.core.settings import get_core_config

    explicit = (get_core_config().bigas_access_mode or "").strip().lower()
    if explicit:
        if explicit not in ("open", "restricted"):
            raise ValueError("BIGAS_ACCESS_MODE must be either 'open' or 'restricted'.")
        return explicit

    is_cloud_run = bool(os.getenv("K_SERVICE"))
    bigas_env = (get_core_config().bigas_env or "").lower().strip()
    is_explicit_local = not is_cloud_run and bigas_env == "local"
    return "open" if is_explicit_local else "restricted"


def query_access_key_supplied() -> bool:
    return bool((request.args.get("access_key") or "").strip())


def reject_if_query_access_key():
    """Reject any request carrying ?access_key=.

    A header credential does not make the query key allowed.
    Query-string keys are written to access logs.
    """
    if not query_access_key_supplied():
        return None
    return unauthorized_response(
        {
            "error": (
                "Query parameter authentication is not permitted. "
                "Pass the access key via the configured request header instead."
            )
        }
    )


def _extract_bearer_or_header_token(*header_names: str) -> Optional[str]:
    for name in header_names:
        value = (request.headers.get(name) or "").strip()
        if value:
            return value
    auth = (request.headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
        return token or None
    return None


def provided_mcp_credential() -> Optional[str]:
    header_name = current_app.config.get("BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key")
    return request.headers.get(header_name) or _extract_bearer_or_header_token()


def _key_matches(provided_key: str, expected_key: str) -> bool:
    if not expected_key:
        return False
    return hmac.compare_digest(
        provided_key.encode("utf-8"),
        expected_key.encode("utf-8"),
    )


def is_valid_mcp_credential(provided_key: Optional[str]) -> bool:
    if not provided_key:
        return False
    expected_keys = current_app.config.get("BIGAS_ACCESS_KEYS") or set()
    if any(_key_matches(provided_key, key) for key in expected_keys):
        return True
    from bigas.oauth.service import verify_access_token

    return verify_access_token(provided_key) is not None


def verify_bigas_access_key():
    """Return None if allowed, or a 401 response if denied."""
    err = reject_if_query_access_key()
    if err is not None:
        return err

    mode = current_app.config.get("BIGAS_ACCESS_MODE", "open")
    if mode != "restricted":
        return None

    provided_key = provided_mcp_credential()
    if not is_valid_mcp_credential(provided_key):
        return _unauthorized({"detail": "Invalid or missing access key"})
    return None


def verify_scheduled_task_auth(*, task_name: str = "scheduled task"):
    """
    Return None if allowed, or a 401/503 response if denied.

    Scheduler webhooks always require auth, even when BIGAS_ACCESS_MODE=open.
    Accepts BIGAS_ACCESS_KEY or legacy CRON_SECRET (headers only).
    """
    err = reject_if_query_access_key()
    if err is not None:
        return err

    header_name = current_app.config.get("BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key")
    expected_keys = current_app.config.get("BIGAS_ACCESS_KEYS") or set()
    from bigas.core.settings import get_core_config

    cron_secret = (get_core_config().cron_secret or "").strip()

    provided_key = request.headers.get(header_name) or _extract_bearer_or_header_token()
    cron_provided = _extract_bearer_or_header_token("X-Cron-Secret") or provided_key

    if expected_keys and provided_key and any(_key_matches(provided_key, key) for key in expected_keys):
        return None
    if cron_secret and cron_provided and verify_webhook_secret(cron_provided, cron_secret):
        return None

    if not expected_keys and not cron_secret:
        response = jsonify(
            {
                "detail": (
                    f"{task_name} webhook is not configured "
                    "(set BIGAS_ACCESS_KEYS or CRON_SECRET)"
                )
            }
        )
        response.status_code = 503
        return response

    return _unauthorized({"detail": "Invalid or missing access key"})


def verify_evaluate_goals_webhook_auth():
    """
    Return None if allowed, or a 401/503 response if denied.

    The evaluate-goals scheduler webhook always requires auth, even when
    BIGAS_ACCESS_MODE=open. Accepts BIGAS_ACCESS_KEY or legacy CRON_SECRET.
    """
    return verify_scheduled_task_auth(task_name="Evaluate-goals")


def require_bigas_access_key(view: Callable):
    @wraps(view)
    def wrapper(*args, **kwargs):
        err = verify_bigas_access_key()
        if err is not None:
            return err
        return view(*args, **kwargs)

    return wrapper