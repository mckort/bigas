"""Reporter and assignee actors on board tickets."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("USE_INTERNAL_BOARD", "true")

from bigas.tickets.actors import (
    actor_matches_filter,
    normalize_ticket_actors,
    parse_assignee_input,
)
from bigas.tickets.store import MemoryTicketStore


def test_normalize_legacy_ticket_assignee_string():
    ticket = {"title": "Old", "assignee": "Ada"}
    normalized = normalize_ticket_actors(ticket)
    assert normalized["reporter"]["display_name"] == "Marcus"
    assert normalized["assignee"]["type"] == "human"
    assert normalized["assignee"]["display_name"] == "Ada"


def test_create_ticket_sets_reporter(monkeypatch):
    monkeypatch.setattr(
        "bigas.tickets.store.request_creation_reporter",
        lambda explicit=None: {
            "type": "agent",
            "id": "grok",
            "display_name": "Grok",
        },
    )
    store = MemoryTicketStore()
    board = store.create_board("u1", name="Board", project_key="BIG")
    ticket = store.create_ticket(board["board_id"], title="Track ownership")
    assert ticket["reporter"]["id"] == "grok"
    assert ticket.get("assignee") is None


def test_search_assignee_filter(monkeypatch):
    from bigas.resources.product.search_jira.internal import search_internal_board

    store = MemoryTicketStore()
    board = store.create_board("u1", name="BIG Board", project_key="BIG")
    assigned = store.create_ticket(
        board["board_id"],
        title="Grok task",
        assignee=parse_assignee_input("grok"),
    )
    store.create_ticket(board["board_id"], title="Unassigned task")
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.internal.get_ticket_store",
        lambda: store,
    )
    result = search_internal_board(
        jql="project = BIG",
        allowed_keys=["BIG"],
        max_results=10,
        assignee="grok",
    )
    assert result["count"] == 1
    assert result["issues"][0]["key"] == assigned["key"]
    assert actor_matches_filter(assigned.get("assignee"), "grok")


def test_update_assignee_via_store():
    store = MemoryTicketStore()
    board = store.create_board("u1", name="Board", project_key="VFA")
    ticket = store.create_ticket(board["board_id"], title="Assignable")
    updated = store.update_ticket(
        ticket["ticket_id"],
        assignee=parse_assignee_input("cursor"),
    )
    assert updated
    assert updated["assignee"]["id"] == "cursor"
    cleared = store.update_ticket(ticket["ticket_id"], assignee="")
    assert cleared and cleared.get("assignee") is None


def test_jira_user_object_aliases_assignee_field():
    from bigas.tickets.actors import jira_assignee_fields

    human = jira_assignee_fields(
        {"type": "human", "id": "marcus", "display_name": "Marcus"}
    )
    assert human["user"] == {"displayName": "Marcus"}
    assert human["assignee"] is human["user"]
    agent = jira_assignee_fields(
        {"type": "agent", "id": "grok", "display_name": "Grok"}
    )
    assert agent["user"] is None
    assert agent["assignee"] is None
    assert agent["extra_labels"] == ["agent:grok"]


def test_default_reporter_env(monkeypatch):
    monkeypatch.setenv("BIGAS_DEFAULT_REPORTER_ID", "alex")
    monkeypatch.setenv("BIGAS_DEFAULT_REPORTER_NAME", "Alex")
    from bigas.tickets import actors

    actor = actors.default_reporter()
    assert actor["id"] == "alex"
    assert actor["display_name"] == "Alex"
