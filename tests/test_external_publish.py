"""Unit tests for external publish adapters."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")

from bigas.resources.product.external_publish.channels import (
    can_publish,
    channel_status,
    extract_channel_payloads,
)
from bigas.resources.product.external_publish.drafts import InMemoryDraftStore
from bigas.resources.product.external_publish.html import preview_page, success_page
from bigas.resources.product.external_publish.service import (
    ExternalPublishError,
    ExternalPublishService,
)


def test_hn_never_auto_publishes():
    assert can_publish("hn") is False
    status = channel_status(["hn", "devto"])
    assert status["hn"]["can_publish"] is False
    assert "copy" in status["hn"]["note"].lower() or "paste" in status["hn"]["note"].lower()


def test_extract_channel_payloads_sections():
    body = """### Title
Hello World

### Dev.to
Article body for Dev.to

### Hacker News
title: Hello World HN
url: https://example.com

### X
First tweet
Second tweet
"""
    payloads = extract_channel_payloads(body)
    assert payloads["devto"]["title"] == "Hello World"
    assert "Article body" in payloads["devto"]["body_markdown"]
    assert "Hello World HN" in payloads["hn"]["title"]
    assert len(payloads["x"]["tweets"]) >= 1


def test_create_pending_without_keys_is_manual(monkeypatch):
    monkeypatch.delenv("DEVTO_API_KEY", raising=False)
    monkeypatch.delenv("DEV_TO_API_KEY", raising=False)
    store = InMemoryDraftStore()
    svc = ExternalPublishService(draft_store=store)
    pending = svc.create_pending_publish(
        issue_key="BIG-46",
        summary="Launch",
        deliverable="### Title\nHi\n",
        channels=["devto", "hn"],
    )
    assert pending["publishable_channels"] == []
    assert "hn" in pending["manual_channels"]
    assert pending.get("draft_id") == ""


def test_extract_x_keeps_a_multiline_tweet_together():
    body = """### X
First sentence of the tweet.
https://example.com/article

Second tweet stands alone.
"""
    tweets = extract_channel_payloads(body)["x"]["tweets"]
    assert tweets == [
        "First sentence of the tweet.\nhttps://example.com/article",
        "Second tweet stands alone.",
    ]


def test_extract_x_splits_numbered_tweet_prefixes():
    body = """### X
1/ Hello there
still the first tweet
2/ Second tweet
"""
    tweets = extract_channel_payloads(body)["x"]["tweets"]
    assert tweets == [
        "Hello there\nstill the first tweet",
        "Second tweet",
    ]


def test_approve_rejects_channel_already_removed_from_remaining(monkeypatch):
    published = []

    def fake_publish(name, body):
        published.append(name)
        return {"channel": name}

    monkeypatch.setattr(
        "bigas.resources.product.external_publish.service.publish_channel",
        fake_publish,
    )
    monkeypatch.setattr(
        "bigas.resources.product.external_publish.service.can_publish",
        lambda name: True,
    )
    store = InMemoryDraftStore()
    store.save(
        "d1",
        {
            "issue_key": "BIG-1",
            "summary": "Launch",
            "deliverable": "body",
            "publishable_channels": ["devto", "x"],
            "remaining_channels": ["x"],
            "payloads": {
                "devto": {"title": "T", "body_markdown": "B"},
                "x": {"tweets": ["hi"]},
            },
        },
    )
    svc = ExternalPublishService(draft_store=store)
    with pytest.raises(ExternalPublishError, match="not pending"):
        svc.approve("d1", channel="devto")
    assert published == []
    result = svc.approve("d1", channel="x")
    assert result["remaining_channels"] == []
    assert published == ["x"]


def test_preview_page_uses_remaining_channels():
    html = preview_page(
        {
            "issue_key": "BIG-1",
            "summary": "Launch",
            "publishable_channels": ["devto", "x"],
            "remaining_channels": ["x"],
            "deliverable": "body",
        },
        action_base="/api/external-publish/d1",
        token="tok",
    )
    assert "Approve x" in html
    assert "Approve devto" not in html


def test_preview_page_falls_back_when_remaining_unset():
    html = preview_page(
        {
            "issue_key": "BIG-1",
            "summary": "Launch",
            "publishable_channels": ["devto"],
            "deliverable": "body",
        },
        action_base="/api/external-publish/d1",
        token="tok",
    )
    assert "Approve devto" in html


def test_success_page_links_back_to_review():
    html = success_page(
        title="Published",
        message="Still pending: x.",
        review_url="/api/external-publish/d1?token=abc",
    )
    assert 'href="/api/external-publish/d1?token=abc"' in html
    assert "Review remaining channels" in html


def test_notify_discord_clamps_to_1950(monkeypatch):
    captured = {}

    def fake_post(url, message):
        captured["message"] = message

    monkeypatch.setattr(
        "bigas.resources.product.external_publish.service.post_to_discord",
        fake_post,
    )
    monkeypatch.setenv("DISCORD_WEBHOOK_URL_MARKETING", "https://discord.example/hook")
    ok = ExternalPublishService(draft_store=InMemoryDraftStore()).notify_discord(
        issue_key="BIG-1",
        summary="S" * 800,
        deliverable_preview="P" * 2000,
        pending={
            "publishable_channels": ["devto", "x"],
            "manual_channels": ["hn"],
            "review_url": "https://example.com/" + ("u" * 500),
        },
    )
    assert ok is True
    assert len(captured["message"]) <= 1950
    assert captured["message"].endswith("…")


def test_move_to_final_approval_uses_jira_cloud(monkeypatch):
    seen = {}

    class FakeJira:
        def __init__(self, config, **kwargs):
            seen["base_url"] = config.base_url

        def transition_issue(self, issue_key, *, to_status_name, comment=None):
            seen["call"] = (issue_key, to_status_name, comment)

    class Store:
        def get_ticket_by_key(self, key):
            return None

    monkeypatch.setenv("JIRA_BASE_URL", "https://example.atlassian.net")
    monkeypatch.setenv("JIRA_EMAIL", "founder@example.com")
    monkeypatch.setenv("JIRA_API_TOKEN", "token")
    monkeypatch.setenv("JIRA_PROJECT_KEY", "BIG")
    monkeypatch.setattr("bigas.tickets.store.get_ticket_store", lambda: Store())
    monkeypatch.setattr(
        "bigas.resources.product.create_release_notes.jira_client.JiraClient",
        FakeJira,
    )

    ExternalPublishService(draft_store=InMemoryDraftStore())._move_to_final_approval(
        "BIG-9", note="Published devto"
    )
    assert seen["base_url"] == "https://example.atlassian.net"
    assert seen["call"][0] == "BIG-9"
    assert "Final approval" in seen["call"][1]
    assert "Published devto" in seen["call"][2]


def test_move_to_final_approval_uses_internal_board(monkeypatch):
    seen = {}

    class FakeAdapter:
        def transition_issue(self, issue_key, *, to_status_name, comment=None):
            seen["call"] = (issue_key, to_status_name)

    class Store:
        def get_ticket_by_key(self, key):
            return {"key": key}

    monkeypatch.setenv("JIRA_BASE_URL", "https://example.atlassian.net")
    monkeypatch.setenv("JIRA_EMAIL", "founder@example.com")
    monkeypatch.setenv("JIRA_API_TOKEN", "token")
    monkeypatch.setenv("JIRA_PROJECT_KEY", "BIG")
    monkeypatch.setattr("bigas.tickets.store.get_ticket_store", lambda: Store())
    monkeypatch.setattr("bigas.tickets.jira_adapter.TicketJiraAdapter", FakeAdapter)

    ExternalPublishService(draft_store=InMemoryDraftStore())._move_to_final_approval(
        "BIG-9", note="Published devto"
    )
    assert seen["call"][0] == "BIG-9"


@pytest.fixture
def client():
    from app import create_app

    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_publish_routes_require_access_key(client, monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.product.endpoints.external_can_publish",
        lambda channel: True,
    )
    monkeypatch.setattr(
        "bigas.resources.product.endpoints.external_publish_channel",
        lambda channel, payload: {"ok": True},
    )

    class FakeDraft:
        def draft_deliverable(self, **kwargs):
            return "### Title\nHi\n"

        def create_pending_publish(self, **kwargs):
            return {
                "draft_id": "",
                "review_url": "",
                "publishable_channels": [],
                "manual_channels": ["hn"],
                "warning": None,
            }

        def notify_discord(self, **kwargs):
            return False

    monkeypatch.setattr(
        "bigas.resources.product.endpoints.ExternalPublishService",
        lambda: FakeDraft(),
    )
    client.application.config["BIGAS_ACCESS_MODE"] = "restricted"
    client.application.config["BIGAS_ACCESS_KEYS"] = {"scheduler-key"}
    client.application.config["BIGAS_ACCESS_HEADER"] = "X-Bigas-Access-Key"
    headers = {"X-Bigas-Access-Key": "scheduler-key"}
    body = {"summary": "Launch", "brief": "Post it", "channels": ["hn"]}

    assert client.post("/mcp/tools/draft_external_publish", json=body).status_code == 401
    allowed = client.post("/mcp/tools/draft_external_publish", json=body, headers=headers)
    assert allowed.status_code == 200

    publish = {"channel": "devto", "title": "T", "body_markdown": "B"}
    assert client.post("/mcp/tools/publish_external_channel", json=publish).status_code == 401
    posted = client.post("/mcp/tools/publish_external_channel", json=publish, headers=headers)
    assert posted.status_code == 200


def test_publish_draft_requires_hmac_token(client, monkeypatch):
    called = {}

    class Fake:
        def approve(self, draft_id, *, channel):
            called["draft_id"] = draft_id
            return {
                "ok": True,
                "channel": channel,
                "posted": {},
                "remaining_channels": [],
            }

    monkeypatch.setattr(
        "bigas.resources.product.endpoints.ExternalPublishService",
        lambda: Fake(),
    )
    monkeypatch.setattr(
        "bigas.resources.product.endpoints.verify_draft_token",
        lambda draft_id, token: token == "good",
    )
    denied = client.post(
        "/mcp/tools/publish_external_channel",
        json={"draft_id": "d1", "channel": "devto"},
    )
    assert denied.status_code == 403
    assert called == {}
    allowed = client.post(
        "/mcp/tools/publish_external_channel",
        json={"draft_id": "d1", "channel": "devto", "token": "good"},
    )
    assert allowed.status_code == 200
    assert called["draft_id"] == "d1"


def test_partial_approve_page_links_to_remaining_review(client, monkeypatch):
    store = InMemoryDraftStore()
    store.save(
        "d1",
        {
            "issue_key": "BIG-1",
            "summary": "Launch",
            "deliverable": "body",
            "publishable_channels": ["devto", "x"],
            "remaining_channels": ["devto", "x"],
            "payloads": {
                "devto": {"title": "T", "body_markdown": "B"},
                "x": {"tweets": ["hi"]},
            },
        },
    )
    monkeypatch.setattr(
        "bigas.resources.product.external_publish.endpoints.ExternalPublishService",
        lambda: ExternalPublishService(draft_store=store),
    )
    monkeypatch.setattr(
        "bigas.resources.product.external_publish.service.publish_channel",
        lambda name, body: {"url": "https://dev.to/post"},
    )
    monkeypatch.setattr(
        "bigas.resources.product.external_publish.service.can_publish",
        lambda name: True,
    )
    monkeypatch.setenv("X_POST_SIGNING_SECRET", "sekrit")
    from bigas.resources.product.x_posts.signing import sign_draft_id

    token = sign_draft_id("d1")
    resp = client.post(
        f"/api/external-publish/d1/approve?token={token}",
        data={"channel": "devto"},
    )
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert "Still pending: x" in page
    assert f"/api/external-publish/d1?token={token}" in page
    assert "Review remaining channels" in page


def test_external_publish_review_bypasses_access_key(client):
    client.application.config["BIGAS_ACCESS_MODE"] = "restricted"
    client.application.config["BIGAS_ACCESS_KEYS"] = {"scheduler-key"}
    client.application.config["BIGAS_ACCESS_HEADER"] = "X-Bigas-Access-Key"
    resp = client.get("/api/external-publish/missing?token=nope")
    assert resp.status_code == 403
    assert "Invalid link" in resp.get_data(as_text=True)
