"""OKR conservative KR auto-link on Research and describe."""

from __future__ import annotations

import json

import pytest

from bigas.okr.auto_link import (
    KR_LINK_SOURCE_AI,
    KR_LINK_SOURCE_MANUAL,
    apply_confident_kr_link,
    auto_link_threshold,
    evaluate_fixture_case,
    maybe_auto_link_after_research,
    parse_kr_match_response,
    research_suffix_for_link,
    should_attempt_kr_auto_link,
)
from bigas.okr.kr_context import list_active_project_krs, resolve_kr_link_context
from bigas.tickets.jira_adapter import TicketJiraAdapter
from bigas.tickets.store import get_ticket_store


class _FakeLlm:
    def __init__(self, payload: str):
        self._payload = payload

    def complete(self, messages, **kwargs):
        return self._payload


@pytest.fixture
def board_setup():
    store = get_ticket_store()
    board = store.create_board("user-1", name="BIG board", project_key="BIG")
    obj = store.create_ticket(
        board["board_id"],
        title="Grow weekly orders",
        issue_type="Objective",
        status="In Progress",
        key_results=[
            {
                "id": "kr-orders01",
                "title": "Increase wholesale orders from 5 to 15",
                "metric": "Orders",
                "baseline": 5,
                "target": 15,
                "current": 5,
                "measurable": True,
                "status": "committed",
            }
        ],
        user_id="user-1",
    )
    task = store.create_ticket(
        board["board_id"],
        title="Add SAMPLE30 banner to store homepage",
        issue_type="Task",
        status="Research and describe (AI)",
        user_id="user-1",
    )
    return store, board, obj, task


def test_should_skip_manual_kr_link():
    ticket = {"parent_kr_id": None, "kr_link_source": KR_LINK_SOURCE_MANUAL}
    assert should_attempt_kr_auto_link(ticket) is False


def test_should_skip_existing_non_ai_link():
    ticket = {"parent_kr_id": "kr-orders01", "kr_link_source": ""}
    assert should_attempt_kr_auto_link(ticket) is False


def test_apply_above_threshold(board_setup):
    store, _board, _obj, _task = board_setup
    candidates = list_active_project_krs(store, "BIG")
    match = {"kr_id": "kr-orders01", "confidence": 0.9, "reason": "Directly lifts orders"}
    applied = apply_confident_kr_link(match, candidates=candidates, threshold=0.8)
    assert applied
    assert applied["kr_id"] == "kr-orders01"


def test_apply_below_threshold():
    match = {"kr_id": "kr-orders01", "confidence": 0.5, "reason": "Weak"}
    applied = apply_confident_kr_link(
        match,
        candidates=[{"kr_id": "kr-orders01", "kr_title": "Orders"}],
        threshold=0.8,
    )
    assert applied is None


def test_research_suffix():
    text = research_suffix_for_link(
        {"kr_title": "Increase orders", "reason": "Homepage drives checkout"}
    )
    assert "Linked to KR: Increase orders" in text
    assert "because Homepage drives checkout" in text


def test_maybe_auto_link_end_to_end(board_setup, monkeypatch):
    monkeypatch.setenv("BIGAS_FEATURES", "objectives")
    store, _board, _obj, task = board_setup
    adapter = TicketJiraAdapter()
    adapter._store = store
    llm = _FakeLlm(
        json.dumps(
            {
                "kr_id": "kr-orders01",
                "confidence": 0.92,
                "reason": "Store banner moves the orders KR",
            }
        )
    )
    result = maybe_auto_link_after_research(
        adapter,
        issue_key=task["key"],
        summary=task["title"],
        brief="Put SAMPLE30 on the homepage",
        research_body="## Context\nHomepage CTA test.",
        llm=llm,
        project_key="BIG",
    )
    assert result.get("linked") is True
    updated = store.get_ticket_by_key(task["key"])
    assert updated.get("parent_kr_id") == "kr-orders01"
    assert updated.get("kr_link_source") == KR_LINK_SOURCE_AI
    assert result.get("research_suffix")


def test_manual_override_skips_llm(board_setup, monkeypatch):
    monkeypatch.setenv("BIGAS_FEATURES", "objectives")
    store, _board, _obj, task = board_setup
    store.update_ticket(
        task["ticket_id"],
        parent_kr_id="",
        kr_link_source=KR_LINK_SOURCE_MANUAL,
    )
    adapter = TicketJiraAdapter()
    adapter._store = store
    llm = _FakeLlm(
        json.dumps({"kr_id": "kr-orders01", "confidence": 0.99, "reason": "nope"})
    )
    result = maybe_auto_link_after_research(
        adapter,
        issue_key=task["key"],
        summary=task["title"],
        brief="x",
        research_body="y",
        llm=llm,
        project_key="BIG",
    )
    assert result.get("skipped")
    updated = store.get_ticket_by_key(task["key"])
    assert not updated.get("parent_kr_id")


def test_resolve_kr_context(board_setup):
    store, _board, obj, task = board_setup
    store.update_ticket(task["ticket_id"], parent_kr_id="kr-orders01")
    ctx = resolve_kr_link_context(store, store.get_ticket_by_key(task["key"]) or {})
    assert ctx
    assert ctx["objective_title"] == obj["title"]
    assert "orders" in ctx["kr_title"].lower()


def test_eval_fixture_ignores_objectives_feature(monkeypatch):
    monkeypatch.setenv("BIGAS_FEATURES", "none")
    result = evaluate_fixture_case(
        {
            "id": "clear_match",
            "ticket": {},
            "candidates": [{"kr_id": "kr-a"}],
            "match": {"kr_id": "kr-a", "confidence": 0.91, "reason": "x"},
            "expected_linked": True,
        }
    )
    assert result["attempt"] is True
    assert result["linked"] is True
    assert result["pass"] is True
    assert should_attempt_kr_auto_link({}) is False


@pytest.mark.parametrize(
    "raw, expected",
    [
        ('{"kr_id": "null", "confidence": 0.9, "reason": "x"}', None),
        ('{"kr_id": "none", "confidence": 0.9, "reason": "x"}', None),
        ('{"kr_id": "NULL", "confidence": 0.9, "reason": "x"}', None),
        ('{"kr_id": "", "confidence": 0.9, "reason": "x"}', None),
        ('{"kr_id": "  ", "confidence": 0.2, "reason": ""}', None),
        ('{"kr_id": null, "confidence": 0, "reason": ""}', None),
        ('{"kr_id": "kr-a", "confidence": 0.9, "reason": "ok"}', "kr-a"),
    ],
)
def test_parse_kr_match_response_normalizes_nullish_ids(raw, expected):
    assert parse_kr_match_response(raw)["kr_id"] == expected


def test_lookup_tickets_fetches_once_and_caches_objectives(board_setup):
    store, board, _obj, task = board_setup
    task2 = store.create_ticket(
        board["board_id"],
        title="Second homepage change",
        issue_type="Task",
        status="To Do",
        user_id="user-1",
    )
    store.update_ticket(task["ticket_id"], parent_kr_id="kr-orders01")
    store.update_ticket(task2["ticket_id"], parent_kr_id="kr-orders01")

    fetches = {"n": 0}
    scans = {"n": 0}
    orig_get = store.get_ticket_by_key
    orig_list = store.list_tickets_by_project

    def counting_get(key):
        fetches["n"] += 1
        return orig_get(key)

    def counting_list(project_key, **kwargs):
        scans["n"] += 1
        return orig_list(project_key, **kwargs)

    store.get_ticket_by_key = counting_get
    store.list_tickets_by_project = counting_list
    try:
        from bigas.tickets.service import TicketService

        service = TicketService()
        service._store = store
        rows = service.lookup_tickets([task["key"], task2["key"], "BIG-MISSING"])
    finally:
        store.get_ticket_by_key = orig_get
        store.list_tickets_by_project = orig_list

    assert len(rows) == 2
    assert fetches["n"] == 3
    assert scans["n"] == 1
    assert all(row.get("okr_context") for row in rows)
    assert all("orders" in (row.get("key_result_title") or "").lower() for row in rows)


def test_eval_fixture_cases():
    cases = [
        {
            "id": "confident_match",
            "ticket": {},
            "candidates": [{"kr_id": "kr-a"}],
            "match": {"kr_id": "kr-a", "confidence": 0.85, "reason": "x"},
            "expected_linked": True,
        },
        {
            "id": "low_confidence",
            "ticket": {},
            "candidates": [{"kr_id": "kr-a"}],
            "match": {"kr_id": "kr-a", "confidence": 0.4, "reason": "x"},
            "expected_linked": False,
        },
        {
            "id": "manual_block",
            "ticket": {"kr_link_source": KR_LINK_SOURCE_MANUAL},
            "candidates": [{"kr_id": "kr-a"}],
            "match": {"kr_id": "kr-a", "confidence": 0.99, "reason": "x"},
            "expected_linked": False,
        },
    ]
    results = [evaluate_fixture_case(c) for c in cases]
    assert all(r["pass"] for r in results)


def test_auto_link_threshold_env(monkeypatch):
    monkeypatch.setenv("OKR_AUTO_LINK_THRESHOLD", "0.65")
    assert auto_link_threshold() == pytest.approx(0.65)