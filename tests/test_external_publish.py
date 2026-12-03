"""Unit tests for external publish adapters."""

from __future__ import annotations

from bigas.resources.product.external_publish.channels import (
    can_publish,
    channel_status,
    extract_channel_payloads,
)
from bigas.resources.product.external_publish.drafts import InMemoryDraftStore
from bigas.resources.product.external_publish.service import ExternalPublishService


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
