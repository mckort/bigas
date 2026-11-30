"""OKR per-Objective WIP cap and stale open-card nudges."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bigas.okr.plan import _normalize_plan_tasks, run_okr_plan
from bigas.okr.wip import (
    collect_stale_open_cards,
    format_stale_cards_pulse_section,
    is_stale_open_card,
    max_open_cards_from_env,
    nudge_stale_open_cards,
    open_work_items,
    propose_stale_card_review,
    stale_card_days_from_env,
)
from bigas.tickets.store import get_ticket_store


def test_env_defaults(monkeypatch):
    monkeypatch.delenv("BIGAS_OKR_MAX_OPEN_CARDS", raising=False)
    monkeypatch.delenv("OKR_MAX_OPEN_CARDS", raising=False)
    monkeypatch.delenv("BIGAS_OKR_STALE_CARD_DAYS", raising=False)
    assert max_open_cards_from_env() == 5
    assert stale_card_days_from_env() == 21


def test_open_work_items_skips_done_and_mechanical():
    krs = [{"id": "kr-1", "title": "Increase sessions from 1 to 10"}]
    children = [
        {"title": "Real work", "status": "To Do"},
        {"title": "Increase sessions from 1 to 10", "status": "To Do"},
        {"title": "Old", "status": "Done"},
        {"title": "Wire weekly snapshot for sessions", "status": "To Do"},
    ]
    open_cards = open_work_items(children, krs)
    assert len(open_cards) == 1
    assert open_cards[0]["title"] == "Real work"


def test_normalize_plan_tasks_respects_max_total():
    krs = [{"id": "kr-a", "title": "KR A"}, {"id": "kr-b", "title": "KR B"}]
    raw = [
        {
            "title": f"Task {i}",
            "description": f"Do thing {i}",
            "kr_id": "kr-a" if i % 2 else "kr-b",
            "ai_doable": True,
        }
        for i in range(6)
    ]
    tasks = _normalize_plan_tasks(raw, key_results=krs, existing_titles=set(), max_total=2)
    assert len(tasks) == 2


def test_run_okr_plan_at_cap_skips_llm(monkeypatch):
    monkeypatch.setenv("BIGAS_OKR_MAX_OPEN_CARDS", "5")
    called = {"n": 0}

    class _ShouldNotRun:
        def complete(self, *args, **kwargs):
            called["n"] += 1
            return "{}"

    krs = [{"id": "kr-abcdef01", "title": "KR", "measurable": True, "source": "manual"}]
    existing = [
        {"key": f"T-{i}", "title": f"Open {i}", "status": "To Do"} for i in range(5)
    ]
    ticket = {"key": "GPWW-1", "title": "Objective", "key_results": krs}
    result = run_okr_plan(
        ticket,
        key_results=krs,
        existing_tasks=existing,
        evidence={"brand": "Test"},
        llm=_ShouldNotRun(),
    )
    assert called["n"] == 0
    assert result.tasks == []
    assert result.at_cap
    assert result.open_card_count == 5
    assert result.cap == 5
    assert "finish these first" in result.plan_markdown.lower()


def test_run_okr_plan_below_cap_limits_proposals(monkeypatch):
    import json

    monkeypatch.setenv("BIGAS_OKR_MAX_OPEN_CARDS", "5")
    krs = [{"id": "kr-abcdef01", "title": "KR", "measurable": True, "source": "manual"}]
    kr_id = krs[0]["id"]
    payload = json.dumps(
        {
            "briefing": "Two slots left.",
            "plan_markdown": "Plan",
            "tasks_to_create": [
                {
                    "title": "First action",
                    "description": "One",
                    "kr_id": kr_id,
                    "ai_doable": True,
                },
                {
                    "title": "Second action",
                    "description": "Two",
                    "kr_id": kr_id,
                    "ai_doable": True,
                },
                {
                    "title": "Third action",
                    "description": "Three",
                    "kr_id": kr_id,
                    "ai_doable": True,
                },
            ],
        }
    )

    class _FakeLlm:
        def complete(self, *args, **kwargs):
            return payload

    existing = [
        {"key": "T-1", "title": "Open 1", "status": "To Do"},
        {"key": "T-2", "title": "Open 2", "status": "To Do"},
        {"key": "T-3", "title": "Open 3", "status": "To Do"},
    ]

    ticket = {"key": "GPWW-1", "title": "Objective", "key_results": krs}
    result = run_okr_plan(
        ticket,
        key_results=krs,
        existing_tasks=existing,
        evidence={"brand": "Test"},
        llm=_FakeLlm(),
        model="test",
    )
    assert len(result.tasks) == 2


def test_stale_detection_and_pulse_section():
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    old = (now - timedelta(days=22)).isoformat()
    fresh = (now - timedelta(days=5)).isoformat()
    objectives = [
        {
            "key": "GPWW-10",
            "key_results": [
                {
                    "tickets": [
                        {"key": "GPWW-20", "title": "Stale task", "status": "To Do", "updated_at": old},
                        {"key": "GPWW-21", "title": "Fresh", "status": "To Do", "updated_at": fresh},
                    ]
                }
            ],
            "unlinked_tickets": [],
        }
    ]
    stale = collect_stale_open_cards(objectives, stale_days=21, now=now)
    assert len(stale) == 1
    assert stale[0]["key"] == "GPWW-20"
    assert stale[0]["days_untouched"] >= 21
    section = format_stale_cards_pulse_section(stale, stale_days=21)
    assert "Stale open cards" in section
    assert "GPWW-20" in section


def test_stale_nudge_idempotent(monkeypatch):
    monkeypatch.setenv("USE_INTERNAL_BOARD", "true")
    store = get_ticket_store()
    board = store.create_board("dev-user", name="wip-test", project_key="WIP")
    ticket = store.create_ticket(board["board_id"], title="Ancient card", status="To Do")
    ticket_id = ticket["ticket_id"]
    store._tickets[ticket_id]["updated_at"] = (
        datetime.now(timezone.utc) - timedelta(days=30)
    ).isoformat()
    item = {
        "ticket_id": ticket_id,
        "key": ticket["key"],
        "days_untouched": 30,
    }
    assert propose_stale_card_review(store, item, stale_days=21) is True
    assert propose_stale_card_review(store, item, stale_days=21) is False
    assert nudge_stale_open_cards([item], stale_days=21) == 0


def test_is_stale_open_card_ignores_done():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    old = (now - timedelta(days=40)).isoformat()
    assert not is_stale_open_card(
        {"status": "Done", "updated_at": old},
        stale_days=21,
        now=now,
    )
    assert is_stale_open_card(
        {"status": "To Do", "updated_at": old},
        stale_days=21,
        now=now,
    )
