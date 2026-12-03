"""Draft external deliverables and Discord-gated publish."""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Sequence
from urllib.parse import urlencode

from bigas.discord_webhook import post_to_discord
from bigas.llm.factory import get_llm_client
from bigas.resources.product.external_publish.channels import (
    can_publish,
    channel_status,
    extract_channel_payloads,
    publish_channel,
)
from bigas.resources.product.external_publish.drafts import (
    DEFAULT_TTL_HOURS,
    default_draft_store,
    is_expired,
)
from bigas.resources.product.jira_automation.config import (
    BIGAS_COMMENT_MARKER,
    JiraAutomationConfig,
)
from bigas.resources.product.jira_automation.prompts import build_external_deliverable_prompt
from bigas.resources.product.x_posts.signing import sign_draft_id, signing_secret
from bigas.resources.product.x_posts.service import public_base_url

logger = logging.getLogger(__name__)


class ExternalPublishError(RuntimeError):
    pass


def _ttl_hours() -> int:
    raw = (os.environ.get("EXTERNAL_PUBLISH_DRAFT_TTL_HOURS") or "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return DEFAULT_TTL_HOURS


def review_url(draft_id: str, *, base_url: str, token: str) -> str:
    query = urlencode({"token": token})
    return f"{base_url.rstrip('/')}/api/external-publish/{draft_id}?{query}"


def _discord_marketing_url() -> str:
    return (
        (os.environ.get("DISCORD_WEBHOOK_URL_MARKETING") or "").strip()
        or (os.environ.get("DISCORD_WEBHOOK_URL_PRODUCT") or "").strip()
    )


class ExternalPublishService:
    def __init__(self, *, draft_store: Any = None, llm: Any = None, model: str = "") -> None:
        self._store = draft_store
        self._llm = llm
        self._model = model

    def _store_or_default(self):
        if self._store is None:
            self._store = default_draft_store()
        return self._store

    def _llm_client(self):
        if self._llm is None:
            self._llm, self._model = get_llm_client(feature="external_publish")
        return self._llm

    def draft_deliverable(
        self,
        *,
        issue_key: str,
        summary: str,
        brief: str,
        research: str,
        plan: str,
        comments_text: str,
        attachments_text: str = "(none)",
        channels: Optional[Sequence[str]] = None,
        okr_context: str = "",
    ) -> str:
        system, user = build_external_deliverable_prompt(
            issue_key=issue_key,
            summary=summary,
            brief=brief,
            research=research,
            plan=plan,
            comments_text=comments_text,
            attachments_text=attachments_text,
            channels=channels,
            okr_context=okr_context,
        )
        try:
            body = self._llm_client().complete(
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                max_tokens=5000,
                temperature=0.45,
            )
        except Exception as e:
            raise ExternalPublishError(f"LLM draft failed: {e}") from e
        text = (body or "").strip()
        if not text:
            raise ExternalPublishError("LLM returned empty deliverable")
        for prefix in (
            "## AI Deliverable (Bigas)",
            "## AI Plan (Bigas)",
            "## AI Research (Bigas)",
            "## Brief",
        ):
            if text.lower().startswith(prefix.lower()):
                text = text.split("\n", 1)[-1].strip()
        return text

    def create_pending_publish(
        self,
        *,
        issue_key: str,
        summary: str,
        deliverable: str,
        channels: Optional[Sequence[str]] = None,
        public_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        channel_list = [str(c).strip().lower() for c in (channels or []) if str(c).strip()]
        status = channel_status(channel_list or None)
        publishable = [c for c, info in status.items() if info.get("can_publish")]
        manual = [c for c, info in status.items() if not info.get("can_publish")]
        payloads = extract_channel_payloads(deliverable)

        result: Dict[str, Any] = {
            "ok": True,
            "issue_key": issue_key,
            "channels": channel_list,
            "publishable_channels": publishable,
            "manual_channels": manual,
            "channel_status": status,
            "payloads": payloads,
            "review_url": "",
            "draft_id": "",
        }
        if not publishable:
            return result

        secret = signing_secret()
        if not secret:
            result["warning"] = (
                "Publishable channels exist but no signing secret "
                "(X_POST_SIGNING_SECRET / JIRA_AUTOMATION_WEBHOOK_SECRET)."
            )
            return result

        draft_id = str(uuid.uuid4())
        payload = {
            "id": draft_id,
            "kind": "external_publish",
            "issue_key": issue_key,
            "summary": summary,
            "deliverable": deliverable,
            "channels": channel_list,
            "publishable_channels": publishable,
            "manual_channels": manual,
            "payloads": payloads,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "remaining_channels": list(publishable),
        }
        self._store_or_default().save(draft_id, payload)
        token = sign_draft_id(draft_id, secret=secret)
        base = public_base_url(public_url)
        result["draft_id"] = draft_id
        result["review_url"] = review_url(draft_id, base_url=base, token=token) if base else ""
        result["expires_hours"] = _ttl_hours()
        result["token"] = token
        return result

    def load_draft(self, draft_id: str) -> Dict[str, Any]:
        payload = self._store_or_default().load(draft_id)
        if not payload:
            raise ExternalPublishError("Draft not found")
        if is_expired(payload, ttl_hours=_ttl_hours()):
            self._store_or_default().delete(draft_id)
            raise ExternalPublishError("Draft expired")
        return payload

    def approve(self, draft_id: str, *, channel: str) -> Dict[str, Any]:
        payload = self.load_draft(draft_id)
        name = (channel or "").strip().lower()
        raw_remaining = payload.get("remaining_channels")
        if raw_remaining is None:
            raw_remaining = payload.get("publishable_channels") or []
        remaining = [
            str(c).strip().lower()
            for c in raw_remaining
            if str(c).strip()
        ]
        if name not in remaining:
            raise ExternalPublishError(f"Channel {name} is not pending on this draft")
        if not can_publish(name):
            raise ExternalPublishError(f"Channel {name} is not configured to publish")

        channel_payloads = payload.get("payloads") or {}
        channel_body = channel_payloads.get(name) or {}
        if name == "x" and not channel_body:
            # Fall back to whole deliverable as one tweet chunk.
            channel_body = {"tweets": [str(payload.get("deliverable") or "")[:270]]}
        if name == "devto" and not channel_body:
            channel_body = {
                "title": str(payload.get("summary") or "Untitled"),
                "body_markdown": str(payload.get("deliverable") or ""),
            }

        posted = publish_channel(name, channel_body)
        remaining = [c for c in remaining if c != name]
        issue_key = str(payload.get("issue_key") or "").strip()
        if remaining:
            payload["remaining_channels"] = remaining
            self._store_or_default().save(draft_id, payload)
        else:
            self._store_or_default().delete(draft_id)
            if issue_key:
                self._move_to_final_approval(issue_key, note=f"Published {name}")

        return {
            "ok": True,
            "channel": name,
            "posted": posted,
            "remaining_channels": remaining,
            "issue_key": issue_key,
        }

    def decline(self, draft_id: str) -> Dict[str, Any]:
        payload = self.load_draft(draft_id)
        issue_key = str(payload.get("issue_key") or "").strip()
        self._store_or_default().delete(draft_id)
        if issue_key:
            self._move_to_final_approval(
                issue_key, note="Publish draft declined — deliverable remains on the ticket"
            )
        return {"ok": True, "declined": True, "issue_key": issue_key}

    def _move_to_final_approval(self, issue_key: str, *, note: str) -> None:
        try:
            cfg = JiraAutomationConfig.from_env()
            comment = (
                f"{BIGAS_COMMENT_MARKER} {note}. Moved to {cfg.status_final_approval}."
            )
            client = _transition_client(issue_key)
            client.transition_issue(
                issue_key,
                to_status_name=cfg.status_final_approval,
                comment=comment,
            )
        except Exception:
            logger.warning(
                "Failed to move %s to Final approval after publish action",
                issue_key,
                exc_info=True,
            )

    def notify_discord(
        self,
        *,
        issue_key: str,
        summary: str,
        deliverable_preview: str,
        pending: Dict[str, Any],
    ) -> bool:
        url = _discord_marketing_url()
        if not url:
            return False
        preview = (deliverable_preview or "").strip()
        if len(preview) > 1200:
            preview = preview[:1200] + "…"
        lines = [
            f"**External deliverable ready — {issue_key}**",
            summary or "",
        ]
        publishable = pending.get("publishable_channels") or []
        manual = pending.get("manual_channels") or []
        if publishable:
            review = pending.get("review_url") or ""
            lines.append(f"Publishable: {', '.join(publishable)}")
            if review:
                lines.append(f"Review / approve: {review}")
            else:
                lines.append("Set BIGAS_PUBLIC_URL so Approve links work.")
        if manual:
            lines.append(
                "Manual paste: "
                + ", ".join(manual)
                + " (copy from the ticket AI Deliverable section)."
            )
        if not publishable and not manual:
            lines.append("Draft saved on the ticket — no channels listed.")
        lines.append("")
        lines.append(preview)
        message = _clamp_discord_message("\n".join(lines))
        try:
            post_to_discord(url, message)
            return True
        except Exception:
            logger.warning("Discord notify for external publish failed", exc_info=True)
            return False


_DISCORD_MESSAGE_LIMIT = 1950


def _clamp_discord_message(message: str) -> str:
    """Discord rejects content over 2000 characters (error 50035)."""
    text = message or ""
    if len(text) <= _DISCORD_MESSAGE_LIMIT:
        return text
    return text[: _DISCORD_MESSAGE_LIMIT - 1].rstrip() + "…"


def _jira_cloud_credentials() -> Optional[tuple[str, str, str]]:
    """Jira Cloud base URL, email, and API token when all three are set."""
    base_url = (os.environ.get("JIRA_BASE_URL") or "").strip().rstrip("/")
    email = (os.environ.get("JIRA_EMAIL") or "").strip()
    api_token = (os.environ.get("JIRA_API_TOKEN") or "").strip()
    if not (base_url and email and api_token):
        return None
    return base_url, email, api_token


def _transition_client(issue_key: str):
    """Internal board when that ticket exists; Jira Cloud when credentials do."""
    from bigas.tickets.jira_adapter import TicketJiraAdapter
    from bigas.tickets.store import get_ticket_store

    try:
        if get_ticket_store().get_ticket_by_key(issue_key):
            return TicketJiraAdapter()
    except Exception:
        logger.debug("Internal ticket lookup skipped for %s", issue_key, exc_info=True)

    creds = _jira_cloud_credentials()
    if creds:
        from bigas.resources.product.create_release_notes.jira_client import (
            JiraClient,
            JiraConfig,
        )
        from bigas.tickets.config import jira_configured

        if jira_configured():
            return JiraClient(JiraConfig.from_env())
        base_url, email, api_token = creds
        return JiraClient(
            JiraConfig(
                base_url=base_url,
                email=email,
                api_token=api_token,
                project_keys=(),
            )
        )
    return TicketJiraAdapter()
