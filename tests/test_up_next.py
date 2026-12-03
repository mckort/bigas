"""Tests for board Up next flag, gate auto-advance, and run_up_next."""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")

from bigas.resources.product.update_ticket import UpdateTicketService
from bigas.tickets import store as ticket_store_module
from bigas.tickets.attachments import reset_attachment_blob_store_for_tests, set_image_describer
from bigas.tickets.release_store import reset_release_store_for_tests
from bigas.tickets.store import MemoryTicketStore, get_ticket_store
from bigas.tickets.up_next import (
    MAX_PARALLEL_CAP,
    GateJudgment,
    heuristic_gate_judgment,
    judge_gate,
    maybe_auto_advance_gate,
    plan_up_next_batches,
    run_up_next,
)


@pytest.fixture(autouse=True)
def _reset_store(monkeypatch):
    for key in (
        "JIRA_BASE_URL",
        "JIRA_EMAIL",
        "JIRA_API_TOKEN",
        "USE_INTERNAL_BOARD",
    ):
        monkeypatch.delenv(key, raising=False)
    ticket_store_module._store = None
    reset_release_store_for_tests()
    reset_attachment_blob_store_for_tests()
    set_image_describer(None)
    yield
    ticket_store_module._store = None
    reset_release_store_for_tests()
    reset_attachment_blob_store_for_tests()
    set_image_describer(None)


def test_store_up_next_defaults_false_and_toggles():
    store = get_ticket_store()
    board = store.create_board("u1", name="BIG", project_key="BIG")
    ticket = store.create_ticket(board["board_id"], title="Launch plan")
    assert ticket.get("up_next") is False
    updated = store.update_ticket(ticket["ticket_id"], up_next=True)
    assert updated["up_next"] is True


def test_up_next_cleared_on_final_approval():
    store = get_ticket_store()
    board = store.create_board("u1", name="BIG", project_key="BIG")
    ticket = store.create_ticket(board["board_id"], title="Ship it")
    store.update_ticket(ticket["ticket_id"], up_next=True)
    updated = store.update_ticket(
        ticket["ticket_id"],
        status="Final approval (manual)",
    )
    assert updated["status"] == "Final approval (manual)"
    assert updated["up_next"] is False


def test_up_next_cleared_when_moved_directly_to_done():
    store = get_ticket_store()
    board = store.create_board("u1", name="BIG", project_key="BIG")
    ticket = store.create_ticket(
        board["board_id"],
        title="Skip the gate",
        status="In Progress",
    )
    store.update_ticket(ticket["ticket_id"], up_next=True)
    updated = store.update_ticket(ticket["ticket_id"], status="Done")
    assert updated["status"] == "Done"
    assert updated["up_next"] is False


def test_update_ticket_service_sets_up_next(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("u1", name="BIG", project_key="BIG")
    ticket = store.create_ticket(board["board_id"], title="Queue me")
    monkeypatch.setattr("bigas.tickets.config.use_internal_board", lambda: True)
    result = UpdateTicketService().update(
        issue_key=ticket["key"],
        up_next=True,
        up_next_set=True,
        user_id="u1",
    )
    assert result["ok"] is True
    assert result["up_next"] is True
    assert store.get_ticket(ticket["ticket_id"])["up_next"] is True


def test_search_jql_up_next_filter(monkeypatch):
    from bigas.resources.product.search_jira.internal import (
        parse_internal_filters,
        search_internal_board,
    )

    store = MemoryTicketStore()
    board = store.create_board("u1", name="BIG", project_key="BIG")
    marked = store.create_ticket(board["board_id"], title="Marked")
    store.update_ticket(marked["ticket_id"], up_next=True)
    store.create_ticket(board["board_id"], title="Not marked")
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.internal.get_ticket_store",
        lambda: store,
    )
    filters = parse_internal_filters("project = BIG AND up_next = true")
    assert filters["up_next"] is True
    result = search_internal_board(
        jql="project = BIG AND up_next = true",
        allowed_keys=["BIG"],
        max_results=25,
    )
    assert result["count"] == 1
    assert result["issues"][0]["key"] == marked["key"]
    assert result["issues"][0]["up_next"] is True


def test_heuristic_gate_blocks_open_questions_section():
    text = "## AI Research\n\nLooks fine.\n\n## Open questions\n\n- Which pricing tier?\n"
    judgment = heuristic_gate_judgment(text)
    assert judgment.advance is False
    assert "pricing" in judgment.questions[0].lower()
    assert "agent answer or owner decision" in judgment.reason


def test_heuristic_gate_advances_without_blocking_questions():
    text = "## AI Research\n\nShip the checkbox on project boards.\n"
    judgment = heuristic_gate_judgment(text)
    assert judgment.advance is True


@pytest.mark.parametrize(
    "text",
    [
        "## Open Questions\n- None\n",
        "## Open Questions\nNone.\n",
        "### Open questions\nNo open questions\n",
        "## Open questions\n- No open questions.\n",
        "## Blocking questions\nN/A.\n",
        "## Open questions\n- nothing blocking\n",
        "## Needs human\nTBD.\n",
        "## Open questions\n- No questions\n",
    ],
)
def test_heuristic_gate_ignores_placeholder_open_questions(text):
    judgment = heuristic_gate_judgment(text)
    assert judgment.advance is True
    assert judgment.questions == []


def test_heuristic_gate_keeps_real_question_next_to_placeholder():
    text = "## Open Questions\n- None\n- Which pricing tier?\n"
    judgment = heuristic_gate_judgment(text)
    assert judgment.advance is False
    assert any("pricing" in q.lower() for q in judgment.questions)
    assert all(q.lower() != "none" for q in judgment.questions)


def test_heuristic_gate_blocks_open_question_without_mark():
    text = "## Open questions\n- Confirm the API shape with the founder\n"
    judgment = heuristic_gate_judgment(text)
    assert judgment.advance is False


def test_judge_gate_uses_heuristic_for_empty_open_questions():
    judgment = judge_gate(
        ticket={"key": "BIG-1", "title": "Ship", "description": ""},
        approval_status="Description approval (manual)",
        artifact_text="## Open Questions\nNone.\n",
    )
    assert judgment.advance is True


def test_maybe_auto_advance_moves_when_clear():
    store = get_ticket_store()
    board = store.create_board("u1", name="BIG", project_key="BIG")
    ticket = store.create_ticket(
        board["board_id"],
        title="Safe advance",
        description="## AI Research\n\nReady.\n",
        status="Description approval (manual)",
    )
    store.update_ticket(ticket["ticket_id"], up_next=True)
    moved = []

    def set_status(key, status):
        moved.append((key, status))
        return store.update_ticket(ticket["ticket_id"], status=status)

    comments = []
    result = maybe_auto_advance_gate(
        issue_key=ticket["key"],
        approval_status="Description approval (manual)",
        artifact_text=ticket["description"],
        judge=lambda **_: GateJudgment(advance=True, questions=[], reason="clear"),
        set_status=set_status,
        add_comment=lambda key, body: comments.append((key, body)),
    )
    assert result["advanced"] is True
    assert moved == [(ticket["key"], "Design and plan (AI)")]
    assert any("auto-approved" in body.lower() for _, body in comments)


def test_maybe_auto_advance_stays_when_blocking():
    store = get_ticket_store()
    board = store.create_board("u1", name="BIG", project_key="BIG")
    ticket = store.create_ticket(
        board["board_id"],
        title="Needs human",
        description="## Open questions\n\n- Confirm API shape?\n",
        status="Design approval (manual)",
    )
    store.update_ticket(ticket["ticket_id"], up_next=True)
    moved = []
    result = maybe_auto_advance_gate(
        issue_key=ticket["key"],
        approval_status="Design approval (manual)",
        artifact_text=ticket["description"],
        judge=lambda **_: GateJudgment(
            advance=False,
            questions=["Confirm API shape?"],
            reason="needs human",
        ),
        set_status=lambda key, status: moved.append((key, status)),
        add_comment=lambda key, body: None,
    )
    assert result["advanced"] is False
    assert moved == []
    refreshed = store.get_ticket(ticket["ticket_id"])
    assert refreshed["status"] == "Design approval (manual)"


def test_pause_comment_is_not_repeated_until_a_newer_comment():
    store = get_ticket_store()
    board = store.create_board("u1", name="BIG", project_key="BIG")
    ticket = store.create_ticket(
        board["board_id"],
        title="Needs human",
        description="## Open questions\n\n- Confirm API shape?\n",
        status="Design approval (manual)",
    )
    store.update_ticket(ticket["ticket_id"], up_next=True)
    comments = []

    def add_comment(key, body):
        comments.append(body)
        row = store.get_ticket_by_key(key)
        store.add_comment(row["ticket_id"], body, author_name="Bigas")

    kwargs = dict(
        issue_key=ticket["key"],
        approval_status="Design approval (manual)",
        artifact_text=ticket["description"],
        set_status=lambda key, status: None,
        add_comment=add_comment,
    )
    first = maybe_auto_advance_gate(**kwargs)
    second = maybe_auto_advance_gate(**kwargs)
    assert first["advanced"] is False
    assert second["advanced"] is False
    assert len(comments) == 1
    assert comments[0].startswith(
        "[bigas-jira-ai] Up next paused at **Design approval (manual)**"
    )
    assert "Outside agents:" in comments[0]
    assert "agent answer or owner decision" in comments[0]

    store.add_comment(ticket["ticket_id"], "Still unclear.", author_name="Ada")
    third = maybe_auto_advance_gate(**kwargs)
    assert third["advanced"] is False
    assert len(comments) == 2


def test_maybe_auto_advance_never_final():
    result = maybe_auto_advance_gate(
        issue_key="BIG-1",
        approval_status="Final approval (manual)",
        artifact_text="done",
    )
    assert result["skipped"] is True


def test_plan_up_next_batches_sequences_same_parent():
    tickets = [
        {
            "key": "BIG-2",
            "parent_key": "BIG-1",
            "status": "To Do",
            "issue_type": "Task",
            "up_next": True,
        },
        {
            "key": "BIG-3",
            "parent_key": "BIG-1",
            "status": "To Do",
            "issue_type": "Task",
            "up_next": True,
        },
        {
            "key": "BIG-9",
            "parent_key": "",
            "status": "To Do",
            "issue_type": "Feature",
            "up_next": True,
        },
    ]
    plan = plan_up_next_batches(tickets, parallel_cap=3)
    started = {t["key"] for t in plan["start_now"]}
    assert "BIG-2" in started
    assert "BIG-9" in started
    assert "BIG-3" not in started
    blocked = {row["key"]: row.get("_blocked_reason") for row in plan["blocked"]}
    assert blocked["BIG-3"].startswith("waits_on:")


def test_run_up_next_dry_run_and_start():
    store = get_ticket_store()
    board = store.create_board("u1", name="BIG", project_key="BIG")
    a = store.create_ticket(board["board_id"], title="A")
    b = store.create_ticket(board["board_id"], title="B")
    store.update_ticket(a["ticket_id"], up_next=True)
    store.update_ticket(b["ticket_id"], up_next=True)

    dry = run_up_next(project_key="BIG", dry_run=True, store=store, parallel_cap=2)
    assert dry["ok"] is True
    assert set(dry["started"]) == {a["key"], b["key"]}
    assert store.get_ticket(a["ticket_id"])["status"] == "To Do"

    def set_status(key, status):
        ticket = store.get_ticket_by_key(key)
        return store.update_ticket(ticket["ticket_id"], status=status)

    live = run_up_next(
        project_key="BIG",
        dry_run=False,
        store=store,
        parallel_cap=2,
        set_status=set_status,
    )
    assert live["ok"] is True
    assert set(live["started"]) == {a["key"], b["key"]}
    assert store.get_ticket(a["ticket_id"])["status"] == "Research and describe (AI)"
    assert "Started 2" in live["summary"]


def test_run_up_next_does_not_repeat_pause_comments():
    store = get_ticket_store()
    board = store.create_board("u1", name="BIG", project_key="BIG")
    ticket = store.create_ticket(
        board["board_id"],
        title="Waiting",
        description="## Open questions\n- Which tier?\n",
        status="Description approval (manual)",
    )
    store.update_ticket(ticket["ticket_id"], up_next=True)

    def set_status(key, status):
        row = store.get_ticket_by_key(key)
        return store.update_ticket(row["ticket_id"], status=status)

    first = run_up_next(project_key="BIG", store=store, set_status=set_status)
    second = run_up_next(project_key="BIG", store=store, set_status=set_status)
    comments = store.list_comments(ticket["ticket_id"])
    assert first["waiting_human"] == [ticket["key"]]
    assert second["waiting_human"] == [ticket["key"]]
    assert len(comments) == 1
    assert "Up next paused" in comments[0]["body"]


def test_run_up_next_clamps_parallel_cap():
    store = get_ticket_store()
    board = store.create_board("u1", name="BIG", project_key="BIG")
    for index in range(MAX_PARALLEL_CAP + 2):
        ticket = store.create_ticket(board["board_id"], title=f"Task {index}")
        store.update_ticket(ticket["ticket_id"], up_next=True)

    result = run_up_next(
        project_key="BIG",
        dry_run=True,
        store=store,
        parallel_cap=100,
    )
    assert MAX_PARALLEL_CAP == 10
    assert len(result["started"]) == MAX_PARALLEL_CAP
    assert len(result["blocked"]) == 2


def test_run_up_next_empty_queue():
    store = get_ticket_store()
    store.create_board("u1", name="BIG", project_key="BIG")
    result = run_up_next(project_key="BIG", dry_run=True, store=store)
    assert result["ok"] is True
    assert result["count"] == 0
    assert "No Up next" in result["summary"]
