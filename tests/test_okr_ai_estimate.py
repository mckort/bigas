"""AI estimation source for Key Result currents."""

from __future__ import annotations

import json
import os

os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")

from bigas.okr.ai_estimate import (
    build_ai_estimate_payload,
    estimate_ai_kr_currents,
    parse_ai_estimate_response,
)
from bigas.okr.model import normalize_key_result
from bigas.okr.plan import apply_current_updates


class _FakeLlm:
    def __init__(self, payload):
        self._payload = payload
        self.calls = 0

    def complete(self, messages, **kwargs):
        self.calls += 1
        self.messages = messages
        return self._payload


def test_normalize_key_result_accepts_ai_source():
    kr = normalize_key_result(
        {
            "title": "Steps for Q1 automation",
            "baseline": 0,
            "target": 100,
            "current": 0,
            "source": "ai",
            "measurable": True,
        }
    )
    assert kr is not None
    assert kr["source"] == "ai"


def test_build_payload_only_includes_ai_measurable_krs():
    ticket = {"key": "BIG-238", "title": "Automate one project", "description": "…"}
    krs = [
        {
            "id": "kr-ai01",
            "title": "Journey steps",
            "baseline": 0,
            "target": 100,
            "current": 0,
            "source": "ai",
            "measurable": True,
        },
        {
            "id": "kr-ga401",
            "title": "Sessions",
            "baseline": 10,
            "target": 50,
            "current": 12,
            "source": "ga4",
            "measurable": True,
        },
        {
            "id": "kr-man01",
            "title": "Manual score",
            "baseline": 0,
            "target": 100,
            "current": 20,
            "source": "manual",
            "measurable": True,
        },
        {
            "id": "kr-ai02",
            "title": "Unmeasured journey",
            "source": "ai",
            "measurable": False,
        },
    ]
    payload = build_ai_estimate_payload(ticket, krs, {"board": "3 Done"}, [])
    assert payload is not None
    ids = [item["id"] for item in payload["key_results"]]
    assert ids == ["kr-ai01"]


def test_build_payload_none_when_no_ai_krs():
    assert (
        build_ai_estimate_payload(
            {"key": "BIG-1"},
            [{"id": "kr-m", "title": "X", "source": "manual", "measurable": True}],
            {},
            [],
        )
        is None
    )


def test_parse_clamps_and_skips_bad_rows():
    krs = [
        {
            "id": "kr-ai01",
            "title": "Journey",
            "baseline": 0,
            "target": 100,
            "current": 0,
            "source": "ai",
            "measurable": True,
        },
        {
            "id": "kr-ga401",
            "title": "Sessions",
            "baseline": 10,
            "target": 50,
            "current": 12,
            "source": "ga4",
            "measurable": True,
        },
    ]
    updates = parse_ai_estimate_response(
        {
            "updates": [
                {"id": "kr-ai01", "current": 140, "ai_note": "Past target"},
                {"id": "kr-ga401", "current": 99, "ai_note": "must ignore"},
                {"id": "kr-missing", "current": 10},
                {"id": "kr-ai01", "current": 55},
                {"id": "kr-bad", "current": "nope"},
            ]
        },
        key_results=krs,
        now="2026-12-01T10:00:00Z",
    )
    assert len(updates) == 1
    assert updates[0]["id"] == "kr-ai01"
    assert updates[0]["current"] == 100.0
    assert updates[0]["source"] == "ai"
    assert updates[0]["ai_note"] == "Past target"
    assert updates[0]["updated_at"] == "2026-12-01T10:00:00Z"


def test_child_summary_counts_alternate_completed_statuses():
    ticket = {"key": "BIG-238", "title": "Automate one project"}
    krs = [
        {
            "id": "kr-ai01",
            "title": "Journey steps",
            "baseline": 0,
            "target": 100,
            "current": 0,
            "source": "ai",
            "measurable": True,
        }
    ]
    children = [
        {"parent_kr_id": "kr-ai01", "key": "BIG-1", "title": "Exact", "status": "Done"},
        {"parent_kr_id": "kr-ai01", "key": "BIG-2", "title": "AI column", "status": "Done (AI)"},
        {"parent_kr_id": "kr-ai01", "key": "BIG-3", "title": "Jira", "status": "Closed"},
        {"parent_kr_id": "kr-ai01", "key": "BIG-4", "title": "Still going", "status": "In Progress (AI)"},
        {"parent_kr_id": "kr-ai01", "key": "BIG-5", "title": "Queued", "status": "To Do"},
        {"parent_kr_id": "other", "key": "BIG-6", "title": "Other KR", "status": "Done"},
    ]
    payload = build_ai_estimate_payload(ticket, krs, {}, children)
    assert payload is not None
    linked = payload["key_results"][0]["linked_work"]
    assert linked["done_count"] == 3
    assert linked["open_count"] == 2
    assert any(line.startswith("BIG-2 ") for line in linked["done"])
    assert any(line.startswith("BIG-3 ") for line in linked["done"])
    assert any(line.startswith("BIG-4 ") for line in linked["open"])
    assert all("BIG-6" not in line for line in linked["done"] + linked["open"])


def test_parse_skips_boolean_current():
    krs = [
        {
            "id": "kr-ai01",
            "title": "Journey",
            "baseline": 0,
            "target": 100,
            "current": 0,
            "source": "ai",
            "measurable": True,
        }
    ]
    assert (
        parse_ai_estimate_response(
            {"updates": [{"id": "kr-ai01", "current": True, "ai_note": "not a score"}]},
            key_results=krs,
        )
        == []
    )
    assert (
        parse_ai_estimate_response(
            {"updates": [{"id": "kr-ai01", "current": False}]},
            key_results=krs,
        )
        == []
    )


def test_parse_invalid_json_returns_empty():
    krs = [
        {
            "id": "kr-ai01",
            "title": "Journey",
            "baseline": 0,
            "target": 100,
            "source": "ai",
            "measurable": True,
        }
    ]
    assert parse_ai_estimate_response("not json", key_results=krs) == []


def test_estimate_ai_kr_currents_uses_llm_and_filters():
    ticket = {"key": "BIG-238", "title": "Automate"}
    krs = [
        {
            "id": "kr-ai01",
            "title": "Journey steps",
            "baseline": 0,
            "target": 100,
            "current": 0,
            "source": "ai",
            "measurable": True,
        },
        {
            "id": "kr-man01",
            "title": "Manual",
            "baseline": 0,
            "target": 100,
            "current": 5,
            "source": "manual",
            "measurable": True,
        },
    ]
    llm = _FakeLlm(
        json.dumps(
            {
                "updates": [
                    {
                        "id": "kr-ai01",
                        "current": 35,
                        "ai_note": "Foundation scripts landed; Q1 steps still open.",
                    }
                ]
            }
        )
    )
    updates = estimate_ai_kr_currents(ticket, krs, {"board": "done: 1"}, [], llm=llm)
    assert llm.calls == 1
    assert len(updates) == 1
    assert updates[0]["current"] == 35.0
    assert "Foundation" in updates[0]["ai_note"]


def test_estimate_ai_kr_currents_empty_without_ai_krs():
    llm = _FakeLlm('{"updates":[]}')
    updates = estimate_ai_kr_currents(
        {"key": "BIG-1"},
        [{"id": "kr-m", "title": "X", "source": "manual", "measurable": True}],
        {},
        [],
        llm=llm,
    )
    assert updates == []
    assert llm.calls == 0


def test_apply_current_updates_merges_ai_note():
    krs = [
        {
            "id": "kr-ai01",
            "title": "Journey",
            "measurable": True,
            "baseline": 0,
            "target": 100,
            "current": 0,
            "source": "ai",
            "ai_note": "old",
        }
    ]
    apply_current_updates(
        krs,
        [
            {
                "id": "kr-ai01",
                "current": 42,
                "source": "ai",
                "ai_note": "Halfway through foundation work.",
                "updated_at": "2026-12-01T10:00:00Z",
            }
        ],
    )
    assert krs[0]["current"] == 42.0
    assert krs[0]["ai_note"] == "Halfway through foundation work."
    assert krs[0]["updated_at"] == "2026-12-01T10:00:00Z"


def test_run_okr_in_progress_applies_ai_updates(monkeypatch):
    from bigas.okr.engine import run_okr_in_progress
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.store import get_ticket_store

    ticket_store_module._store = None
    store = get_ticket_store()
    board = store.create_board("u-ai", name="Test", project_key="BIG")
    objective = store.create_ticket(
        board["board_id"],
        title="Automate one project",
        description="Apply automation.",
        status="In Progress (AI)",
        issue_type="Objective",
        key_results=[
            {
                "id": "kr-ai01",
                "title": "Steps that are most important",
                "metric": "Journey %",
                "unit": "%",
                "baseline": 0,
                "target": 100,
                "current": 0,
                "source": "ai",
                "measurable": True,
            },
            {
                "id": "kr-man01",
                "title": "Manual check",
                "baseline": 0,
                "target": 10,
                "current": 1,
                "source": "manual",
                "measurable": True,
            },
        ],
    )

    monkeypatch.setattr("bigas.okr.context.gather_okr_evidence", lambda _t: {"board": "ok"})
    monkeypatch.setattr("bigas.okr.plan.heuristic_okr_currents", lambda *_a, **_k: [])
    monkeypatch.setattr(
        "bigas.okr.ai_estimate.estimate_ai_kr_currents",
        lambda *_a, **_k: [
            {
                "id": "kr-ai01",
                "current": 28,
                "source": "ai",
                "ai_note": "First automation steps done.",
                "updated_at": "2026-12-01T09:00:00Z",
            }
        ],
    )
    monkeypatch.setattr("bigas.okr.loop.llm_supports_tools", lambda _c: False)

    result = run_okr_in_progress(objective, create_tasks=False, card_cap=0)
    assert result["ok"] is True
    refreshed = store.get_ticket(objective["ticket_id"])
    by_id = {kr["id"]: kr for kr in refreshed["key_results"]}
    assert by_id["kr-ai01"]["current"] == 28.0
    assert by_id["kr-ai01"]["ai_note"] == "First automation steps done."
    assert by_id["kr-man01"]["current"] == 1.0

    ticket_store_module._store = None
