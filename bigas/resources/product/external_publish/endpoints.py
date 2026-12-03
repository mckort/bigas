"""HTTP routes for Discord-approved external publish."""

from __future__ import annotations

import logging
from urllib.parse import urlencode

from flask import Blueprint, Response, request

from bigas.resources.product.external_publish.html import (
    error_page,
    preview_page,
    success_page,
)
from bigas.resources.product.external_publish.service import (
    ExternalPublishError,
    ExternalPublishService,
)
from bigas.resources.product.x_posts.signing import verify_draft_token

logger = logging.getLogger(__name__)

external_publish_bp = Blueprint(
    "external_publish_bp", __name__, url_prefix="/api/external-publish"
)


def _service() -> ExternalPublishService:
    return ExternalPublishService()


def _html(body: str, status: int = 200) -> Response:
    return Response(body, status=status, mimetype="text/html; charset=utf-8")


def _require_token(draft_id: str) -> str | None:
    token = (request.args.get("token") or request.form.get("token") or "").strip()
    if not verify_draft_token(draft_id, token):
        return None
    return token


@external_publish_bp.route("/<draft_id>", methods=["GET"])
def review_external_publish(draft_id: str):
    token = _require_token(draft_id)
    if token is None:
        return _html(
            error_page(title="Invalid link", message="This approval link is invalid."),
            403,
        )
    try:
        draft = _service().load_draft(draft_id)
    except ExternalPublishError as e:
        status = 404 if "not found" in str(e).lower() or "expired" in str(e).lower() else 400
        return _html(error_page(title="Draft unavailable", message=str(e)), status)
    except Exception:
        logger.error("Failed to load external publish draft %s", draft_id, exc_info=True)
        return _html(error_page(title="Error", message="Could not load this draft."), 500)
    return _html(
        preview_page(draft, action_base=f"/api/external-publish/{draft_id}", token=token)
    )


@external_publish_bp.route("/<draft_id>/approve", methods=["POST"])
def approve_external_publish(draft_id: str):
    token = _require_token(draft_id)
    if token is None:
        return _html(
            error_page(title="Invalid link", message="This approval link is invalid."),
            403,
        )
    channel = (request.form.get("channel") or request.args.get("channel") or "").strip()
    if not channel:
        return _html(error_page(title="Missing channel", message="Pick a channel to publish."), 400)
    try:
        result = _service().approve(draft_id, channel=channel)
    except ExternalPublishError as e:
        return _html(error_page(title="Publish failed", message=str(e)), 400)
    except Exception as e:
        logger.error("External publish approve failed for %s", draft_id, exc_info=True)
        return _html(error_page(title="Publish failed", message=str(e)), 500)
    posted = result.get("posted") or {}
    details = "\n".join(f"{k}: {v}" for k, v in posted.items())
    remaining = result.get("remaining_channels") or []
    msg = f"Published to {channel}."
    review = ""
    if remaining:
        msg += f" Still pending: {', '.join(remaining)}."
        review = f"/api/external-publish/{draft_id}?{urlencode({'token': token})}"
    else:
        msg += " Ticket moved to Final approval."
    return _html(
        success_page(title="Published", message=msg, details=details, review_url=review)
    )


@external_publish_bp.route("/<draft_id>/decline", methods=["POST"])
def decline_external_publish(draft_id: str):
    token = _require_token(draft_id)
    if token is None:
        return _html(
            error_page(title="Invalid link", message="This approval link is invalid."),
            403,
        )
    try:
        result = _service().decline(draft_id)
    except ExternalPublishError as e:
        return _html(error_page(title="Decline failed", message=str(e)), 400)
    except Exception as e:
        logger.error("External publish decline failed for %s", draft_id, exc_info=True)
        return _html(error_page(title="Decline failed", message=str(e)), 500)
    return _html(
        success_page(
            title="Declined",
            message=(
                f"Draft discarded for {result.get('issue_key') or draft_id}. "
                "The ticket deliverable text is unchanged; card moved to Final approval."
            ),
        )
    )
