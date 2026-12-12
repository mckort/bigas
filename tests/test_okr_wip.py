"""OKR per-Objective WIP cap and stale open-card nudges."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bigas.okr.plan import _normalize_plan_tasks, run_okr_plan
from bigas.okr.wip import (
    collect_stale_open_cards,
    days_untouched,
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


def test_normalize_plan_tasks_zero_max_total_returns_empty():
    krs = [{"id": "kr-a", "title": "KR A"}]
    raw = [
        {
            "title": "Task 0",
            "description": "Do thing 0",
            "kr_id": "kr-a",
            "ai_doable": True,
        },
        {
            "title": "Approve GPWW-12",
            "description": "Human gate for the landing page.",
            "kr_id": "kr-a",
            "existing_key": "GPWW-12",
        },
    ]
    assert _normalize_plan_tasks(raw, key_results=krs, existing_titles=set(), max_total=0) == []
    assert _normalize_plan_tasks(raw, key_results=krs, existing_titles=set(), max_total=-1) == []


def test_normalize_plan_tasks_existing_key_respects_max_total():
    krs = [{"id": "kr-a", "title": "KR A"}]
    raw = [
        {
            "title": "Approve GPWW-12",
            "description": "Human gate for the landing page.",
            "kr_id": "kr-a",
            "existing_key": "GPWW-12",
        },
        {
            "title": "Approve GPWW-13",
            "description": "Human gate for the outreach email.",
            "kr_id": "kr-a",
            "existing_key": "GPWW-13",
        },
    ]
    tasks = _normalize_plan_tasks(raw, key_results=krs, existing_titles=set(), max_total=1)
    assert len(tasks) == 1
    assert tasks[0]["existing_key"] == "GPWW-12"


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
    store.update_ticket(
        ticket_id,
        updated_at=(datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),
    )
    item = {
        "ticket_id": ticket_id,
        "key": ticket["key"],
        "days_untouched": 30,
    }
    assert propose_stale_card_review(store, item, stale_days=21) is True
    assert propose_stale_card_review(store, item, stale_days=21) is False
    assert nudge_stale_open_cards([item], stale_days=21) == 0


def test_days_untouched_accepts_naive_now():
    now = datetime(2026, 6, 1)
    ticket = {"updated_at": "2026-05-01T00:00:00+00:00"}
    assert days_untouched(ticket, now=now) == 31


def test_collect_stale_open_cards_skips_mechanical_tasks():
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    old = (now - timedelta(days=30)).isoformat()
    objectives = [
        {
            "key": "GPWW-10",
            "key_results": [
                {
                    "title": "Increase sessions from 1 to 10",
                    "tickets": [
                        {
                            "key": "GPWW-20",
                            "title": "Rewrite the wholesale landing page",
                            "status": "To Do",
                            "updated_at": old,
                        },
                        {
                            "key": "GPWW-22",
                            "title": "Increase sessions from 1 to 10",
                            "status": "To Do",
                            "updated_at": old,
                        },
                        {
                            "key": "GPWW-23",
                            "title": "Wire weekly snapshot for sessions",
                            "status": "In Progress",
                            "updated_at": old,
                        },
                    ],
                }
            ],
            "unlinked_tickets": [
                {
                    "key": "GPWW-24",
                    "title": "Instrument: sessions",
                    "status": "To Do",
                    "updated_at": old,
                }
            ],
        }
    ]
    stale = collect_stale_open_cards(objectives, stale_days=21, now=now)
    assert [item["key"] for item in stale] == ["GPWW-20"]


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


def test_plan_at_cap_moves_objective_to_design_approval(monkeypatch):
    from bigas.okr.engine import handle_objective_status_change
    from bigas.okr.plan import OkrPlanResult
    from bigas.tickets import store as ticket_store_module

    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    ticket_store_module._store = None
    store = get_ticket_store()
    board = store.create_board("dev-user", name="wip-cap", project_key="GPWW")
    ticket = store.create_ticket(
        board["board_id"],
        title="Grow wholesale",
        issue_type="Objective",
        status="Design and plan (AI)",
        key_results=[
            {
                "id": "kr-abcdef01",
                "title": "Increase orders from 1 to 10",
                "metric": "orders",
                "baseline": 1,
                "target": 10,
                "current": 1,
                "measurable": True,
                "source": "manual",
            }
        ],
    )

    def _at_cap(*_args, **_kwargs):
        return OkrPlanResult(
            tasks=[
                {
                    "title": "Should not open",
                    "description": "Cap already reached.",
                    "kr_id": "kr-abcdef01",
                }
            ],
            plan_markdown="### Finish these first",
            briefing="Finish these first.",
            at_cap=True,
            open_card_count=5,
            cap=5,
        )

    monkeypatch.setattr("bigas.okr.engine.run_okr_plan", _at_cap)
    result = handle_objective_status_change(ticket, to_status="Design and plan (AI)")
    assert result["moved_to"] == "Design approval (manual)"
    assert result["at_cap"] is True
    assert result["tasks_created"] == []
    live = store.get_ticket(ticket["ticket_id"])
    assert live["status"] == "Design approval (manual)"


def test_in_progress_at_cap_keeps_skipped_next_steps(monkeypatch):
    from bigas.okr.engine import run_okr_in_progress
    from bigas.tickets import store as ticket_store_module

    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("BIGAS_OKR_MAX_OPEN_CARDS", "1")
    ticket_store_module._store = None
    store = get_ticket_store()
    board = store.create_board("dev-user", name="wip-pulse", project_key="GPWW")
    kr = {
        "id": "kr-abcdef01",
        "title": "Increase sessions from 1 to 10",
        "metric": "sessions",
        "baseline": 1,
        "target": 10,
        "current": 2,
        "measurable": True,
        "source": "manual",
    }
    objective = store.create_ticket(
        board["board_id"],
        title="Grow",
        issue_type="Objective",
        status="In Progress (AI)",
        key_results=[kr],
    )
    store.create_ticket(
        board["board_id"],
        title="Already open",
        status="To Do",
        parent_key=objective["key"],
        parent_kr_id=kr["id"],
    )

    class _Client:
        def complete_detailed(self, *_args, **_kwargs):
            return None

    class _Loop:
        tasks = [
            {
                "title": "Rewrite the wholesale landing page",
                "description": "Ship a page that explains the wholesale offer.",
                "kr_id": kr["id"],
                "ai_doable": True,
            },
            {
                "title": "Email five wholesale buyers",
                "description": "Send a short note to five buyers this week.",
                "kr_id": kr["id"],
                "ai_doable": False,
            },
        ]
        current_updates = []
        briefing = "Hold new cards."

    monkeypatch.setattr("bigas.okr.context.gather_okr_evidence", lambda _ticket: {"brand": "Test"})
    monkeypatch.setattr(
        "bigas.llm.factory.get_llm_client",
        lambda **_kwargs: (_Client(), "test"),
    )
    monkeypatch.setattr("bigas.okr.loop.run_goal_loop", lambda *_args, **_kwargs: _Loop())

    result = run_okr_in_progress(objective, create_tasks=True)
    assert result["tasks_created"] == []
    skipped = [step for step in result["next_steps"] if step.get("skipped") == "objective_wip_cap"]
    assert {step["action"] for step in skipped} == {
        "Rewrite the wholesale landing page",
        "Email five wholesale buyers",
    }


def test_weekly_pulse_nudges_only_scoped_projects(monkeypatch):
    from bigas.okr.pulse import build_weekly_okr_pulse

    captured = {}

    def _fake_nudge(cards, *, stale_days):
        captured["keys"] = [card["key"] for card in cards]
        captured["stale_days"] = stale_days
        return 0

    monkeypatch.setattr(
        "bigas.okr.pulse.load_okr_scoreboard",
        lambda **_kwargs: {
            "stale_open_cards": [
                {"key": "GPWW-1", "objective_key": "GPWW-10"},
                {"key": "BIG-2", "objective_key": "BIG-9"},
            ],
            "stale_card_days": 21,
            "objective_count": 0,
            "key_result_count": 0,
            "stats": {},
        },
    )
    monkeypatch.setattr("bigas.okr.wip.nudge_stale_open_cards", _fake_nudge)

    build_weekly_okr_pulse(user_id="dev-user", propose_work=False, project_keys=["gpww"])
    assert captured["keys"] == ["GPWW-1"]
    assert captured["stale_days"] == 21

    build_weekly_okr_pulse(user_id="dev-user", propose_work=False)
    assert captured["keys"] == ["GPWW-1", "BIG-2"]
