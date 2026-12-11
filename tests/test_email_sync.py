"""Tests for email ingest (BIG-9)."""
from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")
os.environ.setdefault("BIGAS_EMAIL_IMAP_SERVER", "imap.test.local")
os.environ.setdefault("BIGAS_EMAIL_USERNAME", "cos@bigas.me")
os.environ.setdefault("BIGAS_EMAIL_PASSWORD", "test-password")

from app import create_app
from bigas.providers.email.base import InboundEmail
from bigas.providers.email.imap import truncate_body


@pytest.fixture
def client():
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _auth_headers():
    return {"Authorization": "Bearer test-dev-token", "Content-Type": "application/json"}


def _access_headers():
    return {"Content-Type": "application/json", "X-Bigas-Access-Key": "scheduler-key"}


class TestTruncateBody:
    def test_no_truncation_when_short(self):
        assert truncate_body("hello", max_chars=100) == "hello"

    def test_truncates_long_body(self):
        text = "x" * 200
        result = truncate_body(text, max_chars=50)
        assert len(result) <= 50
        assert "truncated" in result

    def test_truncates_with_small_limit(self):
        text = "x" * 100
        result = truncate_body(text, max_chars=10)
        assert "truncated" in result
        assert "x" not in result


class TestEmailSyncEndpoint:
    def test_imap_fetch_failure_returns_generic_error(self, client, monkeypatch):
        class BrokenProvider:
            def fetch_unread(self):
                raise RuntimeError("password failed for user@domain")

        monkeypatch.setattr("bigas.resources.email.endpoints._email_provider", lambda: BrokenProvider())
        client.application.config["BIGAS_ACCESS_MODE"] = "open"

        resp = client.post("/api/v1/providers/email/sync", headers=_access_headers())
        assert resp.status_code == 500
        body = resp.get_json()
        assert body["error"] == "IMAP sync failed. Check server logs for details."
        assert "password" not in body["error"]

    def test_sync_requires_imap_and_posts_to_chief_thread(self, client, monkeypatch):
        from bigas.chat.db import get_chat_store

        store = get_chat_store()
        store.upsert_user("dev-user", "dev@bigas.local")

        sample = InboundEmail(
            message_id="<test@example.com>",
            uid="1",
            sender="vendor@example.com",
            subject="Invoice overdue",
            body_text="Please pay invoice #123.",
        )

        class FakeProvider:
            name = "imap"
            marked_uids = []

            def fetch_unread(self):
                return [sample]

            def mark_processed(self, uid):
                self.marked_uids.append(uid)

        fake = FakeProvider()
        monkeypatch.setattr(
            "bigas.resources.email.endpoints._email_provider",
            lambda: fake,
        )
        monkeypatch.setattr(
            "bigas.resources.email.endpoints.analyze_email",
            lambda msg: {
                "is_spam": False,
                "summary": "**From:** vendor@example.com\n\nInvoice needs attention.",
                "proposals": [
                    {
                        "id": "delegate_product",
                        "label": "Ask Product Manager",
                        "kind": "delegate",
                        "params": {"agent_id": "product", "task": "Track invoice follow-up"},
                    }
                ],
            },
        )

        app = client.application
        app.config["BIGAS_ACCESS_MODE"] = "restricted"
        app.config["BIGAS_ACCESS_KEYS"] = {"scheduler-key"}

        resp = client.post("/api/v1/providers/email/sync", headers=_access_headers())
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["synced"] == 1
        assert data["fetched"] == 1
        thread_id = data["thread_id"]

        messages = store.list_messages(thread_id)
        assert len(messages) == 1
        msg = messages[0]
        assert msg["role"] == "assistant"
        assert "Please pay invoice #123." in msg["content"]
        assert "Invoice needs attention" not in msg["content"]
        meta = msg["metadata"]
        assert meta["type"] == "action_proposal"
        assert meta["status"] == "pending"
        assert meta["email_body"] == "Please pay invoice #123."
        assert meta["email_reply_to"] == "vendor@example.com"
        assert len(meta["actions"]) == 1
        assert fake.marked_uids == ["1"]

    def test_sync_skips_spam(self, client, monkeypatch):
        from bigas.chat.db import get_chat_store

        store = get_chat_store()
        store.upsert_user("dev-user", "dev@bigas.local")

        sample = InboundEmail(
            message_id="<spam@example.com>",
            uid="2",
            sender="spam@bad.com",
            subject="WIN NOW",
            body_text="Click here",
        )

        class FakeProvider:
            marked_uids = []

            def fetch_unread(self):
                return [sample]

            def mark_processed(self, uid):
                self.marked_uids.append(uid)

        fake = FakeProvider()
        monkeypatch.setattr("bigas.resources.email.endpoints._email_provider", lambda: fake)
        monkeypatch.setattr(
            "bigas.resources.email.endpoints.analyze_email",
            lambda msg: {"is_spam": True, "summary": "", "proposals": []},
        )

        resp = client.post("/api/v1/providers/email/sync", headers={"Content-Type": "application/json"})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["synced"] == 0
        assert data["skipped_spam"] == 1
        assert fake.marked_uids == ["2"]

    def test_sync_not_configured(self, client, monkeypatch):
        monkeypatch.setattr("bigas.resources.email.endpoints._email_provider", lambda: None)
        resp = client.post("/api/v1/providers/email/sync", headers={"Content-Type": "application/json"})
        assert resp.status_code == 503


class TestProposalApproveReject:
    def _seed_proposal(self, client):
        from bigas.chat.db import get_chat_store

        store = get_chat_store()
        store.upsert_user("dev-user", "dev@bigas.local")
        thread = store.create_thread("dev-user", "chief")
        message = store.add_message(
            thread["thread_id"],
            role="assistant",
            content="Email summary with proposal",
            metadata={
                "type": "action_proposal",
                "proposal_id": "prop-123",
                "status": "pending",
                "agent_id": "chief",
                "source": "email",
                "source_id": "<test@example.com>",
                "email_from": "Vendor <vendor@example.com>",
                "email_reply_to": "vendor@example.com",
                "email_subject": "Invoice overdue",
                "email_body": "Please pay invoice #123.",
                "actions": [
                    {
                        "id": "draft1",
                        "label": "Send",
                        "kind": "draft_reply",
                        "params": {"text": "Thanks, we will review."},
                    }
                ],
            },
        )
        return thread, message

    def test_approve_draft_reply_sends_edited_text(self, client, monkeypatch):
        sent = {}

        def fake_send(**kwargs):
            sent.update(kwargs)

        monkeypatch.setattr("bigas.agents.email_processor.send_outbound_reply", fake_send)
        thread, message = self._seed_proposal(client)
        meta = message["metadata"]

        resp = client.post(
            f"/api/v1/chat/proposals/{meta['proposal_id']}/approve",
            headers=_auth_headers(),
            data=json.dumps(
                {
                    "message_id": message["message_id"],
                    "action_id": "draft1",
                    "text": "Edited reply body.",
                }
            ),
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] == "approved"
        assert sent["to_addr"] == "vendor@example.com"
        assert sent["body"] == "Edited reply body."
        assert sent["in_reply_to"] == "<test@example.com>"
        assert "Edited reply body." in data["result"]

        from bigas.chat.db import get_chat_store

        store = get_chat_store()
        updated = store.get_message(message["message_id"])
        assert updated["metadata"]["status"] == "approved"
        msgs = store.list_messages(thread["thread_id"])
        assert any("Sent" in m.get("content", "") for m in msgs)

    def test_approve_rejects_duplicate(self, client, monkeypatch):
        monkeypatch.setattr("bigas.agents.email_processor.send_outbound_reply", lambda **kwargs: None)
        thread, message = self._seed_proposal(client)
        meta = message["metadata"]
        payload = json.dumps({"message_id": message["message_id"], "action_id": "draft1"})

        first = client.post(
            f"/api/v1/chat/proposals/{meta['proposal_id']}/approve",
            headers=_auth_headers(),
            data=payload,
        )
        assert first.status_code == 200

        second = client.post(
            f"/api/v1/chat/proposals/{meta['proposal_id']}/approve",
            headers=_auth_headers(),
            data=payload,
        )
        assert second.status_code == 409

    def test_reject_proposal(self, client):
        thread, message = self._seed_proposal(client)
        meta = message["metadata"]

        resp = client.post(
            f"/api/v1/chat/proposals/{meta['proposal_id']}/reject",
            headers=_auth_headers(),
            data=json.dumps({"message_id": message["message_id"]}),
        )
        assert resp.status_code == 200
        assert resp.get_json()["status"] == "rejected"

        from bigas.chat.db import get_chat_store

        store = get_chat_store()
        updated = store.get_message(message["message_id"])
        assert updated["metadata"]["status"] == "rejected"

    def test_approve_requires_auth(self, client):
        _, message = self._seed_proposal(client)
        resp = client.post(
            "/api/v1/chat/proposals/prop-123/approve",
            data=json.dumps({"message_id": message["message_id"], "action_id": "draft1"}),
        )
        assert resp.status_code == 401


class TestImapProviderConfigured:
    def test_is_configured_with_env(self):
        from bigas.providers.email.imap import ImapEmailProvider

        assert ImapEmailProvider.is_configured() is True


class TestSendDraftReply:
    def test_execute_sends_edited_text(self, monkeypatch):
        from bigas.agents.email_processor import execute_proposal_action

        sent = {}

        def fake_send(**kwargs):
            sent.update(kwargs)

        monkeypatch.setattr("bigas.agents.email_processor.send_outbound_reply", fake_send)
        result = execute_proposal_action(
            {
                "kind": "draft_reply",
                "params": {"text": "Original draft"},
            },
            thread_id="t1",
            edited_text="Edited reply body.",
            email_meta={
                "email_reply_to": "vendor@example.com",
                "email_subject": "Invoice overdue",
                "source_id": "<test@example.com>",
            },
        )
        assert sent["to_addr"] == "vendor@example.com"
        assert sent["body"] == "Edited reply body."
        assert sent["in_reply_to"] == "<test@example.com>"
        assert "Edited reply body." in result

    def test_execute_requires_recipient(self, monkeypatch):
        from bigas.agents.email_processor import execute_proposal_action

        monkeypatch.setattr("bigas.agents.email_processor.send_outbound_reply", lambda **kwargs: None)
        with pytest.raises(RuntimeError, match="no recipient"):
            execute_proposal_action(
                {"kind": "draft_reply", "params": {"text": "Hi"}},
                thread_id="t1",
                email_meta={"email_from": "not-an-address"},
            )


class TestExtractEmailAddress:
    def test_angle_brackets(self):
        from bigas.providers.email.outbound import extract_email_address

        assert extract_email_address("Marcus Friman <mckort@gmail.com>") == "mckort@gmail.com"

    def test_bare_address_after_name(self):
        from bigas.providers.email.outbound import extract_email_address

        assert extract_email_address("Marcus Friman mckort@gmail.com") == "mckort@gmail.com"

    def test_empty(self):
        from bigas.providers.email.outbound import extract_email_address

        assert extract_email_address("") == ""
