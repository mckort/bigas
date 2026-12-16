"""MCP ticket tools: labels, lookup text, comments."""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")

from app import register_mcp_jsonrpc_routes
from bigas.gateway.mcp_text import format_mcp_tool_response_text
from bigas.resources.product.create_jira_issue.service import CreateJiraIssueService
from bigas.resources.product.comment_ticket import CommentTicketService
from bigas.resources.product.update_ticket import UpdateTicketService
from bigas.resources.product.search_jira.service import SearchJiraService
from bigas.tickets.labels import apply_label_delta
from bigas.tickets.store import get_ticket_store


@pytest.fixture(autouse=True)
def _internal_board(monkeypatch):
    monkeypatch.setenv("USE_INTERNAL_BOARD", "true")


def test_apply_label_delta_replace_add_remove():
    base = ["fas-1", "backend"]
    assert apply_label_delta(base, labels=["fas-2"]) == ["fas-2"]
    assert apply_label_delta(base, add_labels=["marketing"]) == ["fas-1", "backend", "marketing"]
    assert apply_label_delta(base, remove_labels=["backend"]) == ["fas-1"]


def test_create_ticket_mcp_text_includes_key():
    text = format_mcp_tool_response_text(
        "create_ticket",
        {"ok": True, "key": "BIG-42", "title": "Labels test", "labels": ["fas-1"]},
    )
    assert text
    assert "BIG-42" in text
    assert "Created ticket" in text


def test_comments_block_omits_header_when_items_are_empty():
    from bigas.gateway.mcp_text import format_ticket_issue

    text = format_ticket_issue(
        {
            "key": "BIG-1",
            "title": "Phase work",
            "comments": [None, "skip", {"body": ""}],
        }
    )
    assert text
    assert "Comments:" not in text


def test_format_ticket_issue_shows_reporter_owner_implementer():
    from bigas.gateway.mcp_text import format_ticket_issue

    text = format_ticket_issue(
        {
            "key": "BIG-358",
            "title": "Roles copy",
            "status": "To Do",
            "reporter": {"id": "claude", "display_name": "Claude"},
            "owner": {"id": "grok-growth", "display_name": "Grok Growth"},
            "claimed_by": "bigas-internal-worker",
            "claimed_by_label": "Bigas implement",
            "claim_expires_at": "2026-12-16T12:00:00+00:00",
        }
    )
    assert "Reporter: Claude" in text
    assert "Owner: Grok Growth" in text
    assert "Implementer: Bigas implement (until 2026-12-16T12:00:00+00:00)" in text
    assert "Claim:" not in text


def test_format_implementer_uses_actor_label_and_empty_claim_fallback():
    from bigas.gateway.mcp_text import format_ticket_issue

    as_implementer = format_ticket_issue(
        {
            "key": "BIG-358",
            "title": "Roles copy",
            "implementer": {"id": "worker-1", "display_name": "Cursor cloud"},
        }
    )
    assert "Implementer: Cursor cloud" in as_implementer
    assert "display_name" not in as_implementer

    as_claimed_by = format_ticket_issue(
        {
            "key": "BIG-358",
            "title": "Roles copy",
            "claimed_by": {"id": "worker-2", "display_name": "Grok implement"},
        }
    )
    assert "Implementer: Grok implement" in as_claimed_by

    from_claim = format_ticket_issue(
        {
            "key": "BIG-358",
            "title": "Roles copy",
            "claim": {
                "claimed_by": {"id": "worker-3", "display_name": "Lease holder"},
                "claim_expires_at": "2026-12-16T18:00:00+00:00",
            },
        }
    )
    assert "Implementer: Lease holder (until 2026-12-16T18:00:00+00:00)" in from_claim

    whitespace_name = format_ticket_issue(
        {
            "key": "BIG-358",
            "title": "Roles copy",
            "reporter": {"id": "claude", "display_name": "   "},
            "implementer": {"id": "worker-id", "display_name": "   "},
        }
    )
    assert "Reporter: claude" in whitespace_name
    assert "Implementer: worker-id" in whitespace_name

    empty_claim = format_ticket_issue(
        {
            "key": "BIG-358",
            "title": "Roles copy",
            "claim": {},
            "claimed_by": "flat-worker",
            "claim_expires_at": "2026-12-16T19:00:00+00:00",
        }
    )
    assert "Implementer: flat-worker (until 2026-12-16T19:00:00+00:00)" in empty_claim


def test_comment_ticket_text_tolerates_null_comment():
    text = format_mcp_tool_response_text(
        "comment_ticket",
        {"ok": True, "key": "BIG-1", "comment": None},
    )
    assert text == "Added comment to BIG-1"
    preview = format_mcp_tool_response_text(
        "comment_ticket",
        {"ok": True, "key": "BIG-1", "comment": {"body": "Ship it"}},
    )
    assert preview == "Added comment to BIG-1: Ship it"


def test_lookup_ticket_mcp_text_includes_description_and_comments():
    body = {
        "ok": True,
        "issue": {
            "key": "BIG-1",
            "title": "Phase work",
            "status": "To Do",
            "labels": ["fas-1"],
            "description": "Open question: use Redis?",
            "comments": [
                {"author": "Grok", "created_at": "2026-01-01T00:00:00Z", "body": "Yes, use Redis."}
            ],
        },
    }
    text = format_mcp_tool_response_text("lookup_ticket", body)
    assert text
    assert "[BIG-1]" in text
    assert "Open question" in text
    assert "Redis" in text


def test_search_tickets_labels_fas_1(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="BIG board", project_key="BIG")
    store.create_ticket(
        board["board_id"],
        title="Fas one card",
        description="Brief",
        labels=["fas-1"],
        user_id="dev-user",
    )
    store.create_ticket(
        board["board_id"],
        title="Other card",
        description="Brief",
        labels=["fas-2"],
        user_id="dev-user",
    )
    result = SearchJiraService().search(jql='labels = fas-1 AND project = BIG', max_results=10)
    assert result["ok"] is True
    assert result["count"] == 1
    assert result["issues"][0]["labels"] == ["fas-1"]


def test_create_and_update_labels_on_internal_board():
    created = CreateJiraIssueService().create(
        project_key="BIG",
        summary="Label ticket",
        description="Body",
        labels=["fas-1", "backend"],
    )
    assert created["ok"] is True
    key = created["key"]
    assert created["summary"] == created["title"]
    assert "fas-1" in (created.get("labels") or [])

    updated = UpdateTicketService().update(
        issue_key=key,
        add_labels=["fas-2"],
        remove_labels=["backend"],
        labels_set=True,
    )
    assert updated["ok"] is True
    assert updated["summary"] == updated["title"]
    assert "fas-2" in updated["labels"]
    assert "backend" not in updated["labels"]


def test_comment_ticket_internal_board():
    created = CreateJiraIssueService().create(
        project_key="BIG",
        summary="Comment me",
        description="Body",
    )
    key = created["key"]
    result = CommentTicketService().comment(
        issue_key=key,
        comment="Answer: ship with feature flag.",
        author_name="Grok",
        author_id="grok",
    )
    assert result["ok"] is True
    ticket = get_ticket_store().get_ticket_by_key(key)
    assert ticket
    comments = list(ticket.get("comments") or [])
    assert comments[-1]["body"].startswith("Answer:")


def test_mcp_tools_call_lookup_includes_description(monkeypatch):
    from flask import Flask

    monkeypatch.setenv("SERVER_URL", "https://mcp.example.test")
    store = get_ticket_store()
    board = store.create_board("dev-user", name="BIG board", project_key="BIG")
    saved = store.create_ticket(
        board["board_id"],
        title="Readable",
        description="Secret brief for agents",
        labels=["fas-1"],
        user_id="dev-user",
    )
    key = saved["key"]

    app = Flask(__name__)
    app.config["BIGAS_ACCESS_MODE"] = "restricted"
    app.config["BIGAS_ACCESS_KEYS"] = {"test-key"}
    app.config["BIGAS_ACCESS_HEADER"] = "X-Bigas-Access-Key"

    @app.route("/mcp/tools/lookup_ticket", methods=["POST"])
    def _lookup():
        from bigas.resources.product.create_jira_issue.lookup import LookupJiraService

        data = __import__("flask").request.get_json() or {}
        return __import__("flask").jsonify(LookupJiraService().lookup(issue_key=data.get("issue_key")))

    register_mcp_jsonrpc_routes(app, lambda: {"tools": [{"name": "lookup_ticket", "path": "/mcp/tools/lookup_ticket", "method": "POST", "parameters": {"type": "object", "properties": {}}}]})
    resp = app.test_client().post(
        "/mcp",
        headers={"Authorization": "Bearer test-key"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "lookup_ticket", "arguments": {"issue_key": key}},
        },
    )
    assert resp.status_code == 200
    text = resp.get_json()["result"]["content"][0]["text"]
    assert key in text
    assert "Secret brief for agents" in text