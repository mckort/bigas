"""On-demand Objective evaluate endpoint and Carbon model wiring."""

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

from flask import Flask

from bigas.llm.factory import FEATURE_DEFAULT_MODELS, _resolve_model_name
from bigas.okr.engine import run_okr_in_progress
from bigas.resources.tickets.endpoints import tickets_bp
from bigas.tickets import store as ticket_store_module
from bigas.tickets.attachments import reset_attachment_blob_store_for_tests, set_image_describer
from bigas.tickets.store import get_ticket_store

_JIRA_ENV_KEYS = (
    "JIRA_BASE_URL",
    "JIRA_EMAIL",
    "JIRA_API_TOKEN",
    "JIRA_PROJECT_KEY",
    "JIRA_PROJECT_KEYS",
    "USE_INTERNAL_BOARD",
)


@pytest.fixture(autouse=True)
def _force_internal_board(monkeypatch):
    for key in _JIRA_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    ticket_store_module._store = None
    reset_attachment_blob_store_for_tests()
    set_image_describer(None)
    yield
    ticket_store_module._store = None
    reset_attachment_blob_store_for_tests()
    set_image_describer(None)


@pytest.fixture
def client():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(tickets_bp)
    with app.test_client() as c:
        yield c


def _auth_headers():
    return {"Authorization": "Bearer test-dev-token", "Content-Type": "application/json"}


def _objective_ticket(client, *, status="In Progress (AI)", key_results=None):
    boards = client.get("/api/boards", headers=_auth_headers()).get_json()["boards"]
    board = next(b for b in boards if b.get("project_key"))
    if key_results is None:
        key_results = [
            {
                "title": "Increase sessions from 43 to 1000",
                "baseline": 43,
                "target": 1000,
                "current": 100,
                "measurable": True,
                "source": "ga4",
            }
        ]
    created = client.post(
        f"/api/boards/{board['board_id']}/tickets",
        headers=_auth_headers(),
        data=json.dumps(
            {
                "title": "10 paying customers",
                "issue_type": "Objective",
                "status": "To Do",
                "key_results": key_results,
            }
        ),
    )
    assert created.status_code in (200, 201)
    ticket = created.get_json()["ticket"]
    if status != "To Do":
        updated = get_ticket_store().update_ticket(ticket["ticket_id"], status=status)
        assert updated and updated.get("status") == status
        ticket = {**ticket, **updated}
    return ticket


def test_resolve_okr_evaluate_defaults_to_carbon(monkeypatch):
    monkeypatch.delenv("BIGAS_OKR_EVALUATE_MODEL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    assert FEATURE_DEFAULT_MODELS["okr_evaluate"] == "gemini-4-carbon"
    assert _resolve_model_name(feature="okr_evaluate") == "gemini-4-carbon"


def test_resolve_okr_evaluate_env_override(monkeypatch):
    monkeypatch.setenv("BIGAS_OKR_EVALUATE_MODEL", "gemini-4-argon")
    monkeypatch.setenv("LLM_MODEL", "gpt-4.1-mini")
    assert _resolve_model_name(feature="okr_evaluate") == "gemini-4-argon"


def test_resolve_okr_evaluate_llm_model_before_feature_default(monkeypatch):
    monkeypatch.delenv("BIGAS_OKR_EVALUATE_MODEL", raising=False)
    monkeypatch.setenv("LLM_MODEL", "gpt-4.1-mini")
    assert _resolve_model_name(feature="okr_evaluate") == "gpt-4.1-mini"


def test_evaluate_endpoint_not_found(client):
    res = client.post(
        "/api/objectives/missing-id/evaluate",
        headers=_auth_headers(),
        data=json.dumps({}),
    )
    assert res.status_code == 404


def test_evaluate_endpoint_rejects_non_objective(client):
    boards = client.get("/api/boards", headers=_auth_headers()).get_json()["boards"]
    board = next(b for b in boards if b.get("project_key"))
    created = client.post(
        f"/api/boards/{board['board_id']}/tickets",
        headers=_auth_headers(),
        data=json.dumps({"title": "Ordinary task", "issue_type": "Task"}),
    )
    ticket = created.get_json()["ticket"]
    res = client.post(
        f"/api/objectives/{ticket['ticket_id']}/evaluate",
        headers=_auth_headers(),
        data=json.dumps({}),
    )
    assert res.status_code == 400
    assert "Objective" in res.get_json().get("error", "")


def test_evaluate_endpoint_rejects_done_and_unplanned(client, monkeypatch):
    calls = []

    def fake_run(*_args, **_kwargs):
        calls.append(True)
        return {"ok": True}

    monkeypatch.setattr("bigas.okr.engine.run_okr_in_progress", fake_run)

    done = _objective_ticket(
        client,
        status="Done",
        key_results=[
            {
                "title": "Reached the target",
                "baseline": 0,
                "target": 10,
                "current": 10,
                "measurable": True,
            }
        ],
    )
    draft = _objective_ticket(client, status="To Do", key_results=[])
    in_progress_without_krs = _objective_ticket(
        client, status="In Progress (AI)", key_results=[]
    )

    for ticket, needle in (
        (done, "Done"),
        (draft, "To Do"),
        (in_progress_without_krs, "Key Result"),
    ):
        res = client.post(
            f"/api/objectives/{ticket['ticket_id']}/evaluate",
            headers=_auth_headers(),
            data=json.dumps({}),
        )
        assert res.status_code == 400
        body = res.get_json()
        assert body.get("ok") is False
        assert needle in body.get("error", "")
    assert calls == []


def test_evaluate_endpoint_calls_in_progress_with_carbon_feature(client, monkeypatch):
    ticket = _objective_ticket(client)
    calls = []

    def fake_run(obj, *, create_tasks=True, card_cap=None, llm_feature="okr_plan"):
        calls.append(
            {
                "key": obj.get("key"),
                "create_tasks": create_tasks,
                "llm_feature": llm_feature,
            }
        )
        return {
            "ok": True,
            "handler": "okr_evaluate",
            "issue_key": obj.get("key"),
            "tasks_created": [{"key": "GPWW-99", "kr_id": "kr1"}],
            "next_steps": [],
            "briefing": "Evaluate for test.",
            "model": "gemini-4-carbon",
        }

    monkeypatch.setattr("bigas.okr.engine.run_okr_in_progress", fake_run)

    res = client.post(
        f"/api/objectives/{ticket['ticket_id']}/evaluate",
        headers=_auth_headers(),
        data=json.dumps({}),
    )
    assert res.status_code == 200
    body = res.get_json()
    assert body["ok"] is True
    assert body["handler"] == "okr_evaluate"
    assert body["tasks_created"][0]["key"] == "GPWW-99"
    assert len(calls) == 1
    assert calls[0]["create_tasks"] is True
    assert calls[0]["llm_feature"] == "okr_evaluate"


def test_run_okr_in_progress_evaluate_uses_okr_evaluate_feature(monkeypatch):
    features = []
    loop_calls = []

    class FakeClient:
        def complete_detailed(self, *args, **kwargs):
            return type("C", (), {"text": "", "tool_calls": []})()

    def fake_get_llm_client(*, feature, explicit_model=None):
        features.append(feature)
        return FakeClient(), "gemini-4-carbon"

    def fake_loop(client, *, snapshot, model="", thinking_budget=None, thinking_level=None, **kwargs):
        loop_calls.append(
            {
                "model": model,
                "thinking_level": thinking_level,
                "thinking_budget": thinking_budget,
                "raise_llm_errors": kwargs.get("raise_llm_errors"),
            }
        )
        from bigas.okr.loop import GoalLoopResult

        return GoalLoopResult(
            briefing="Sharp next steps.",
            tasks=[
                {
                    "title": "Ship a conversion experiment on /store",
                    "description": "Move sessions KR.",
                    "kr_id": "kr-sess",
                    "ai_doable": True,
                }
            ],
            current_updates=[],
            used_llm=True,
        )

    store = get_ticket_store()
    board = store.create_board("dev-user", name="GPWW", project_key="GPWW")
    objective = store.create_ticket(
        board["board_id"],
        title="Grow traffic",
        issue_type="Objective",
        user_id="dev-user",
        status="In Progress (AI)",
        key_results=[
            {
                "id": "kr-sess",
                "title": "Sessions",
                "measurable": True,
                "baseline": 1,
                "target": 10,
                "current": 2,
            }
        ],
    )

    monkeypatch.setattr("bigas.llm.factory.get_llm_client", fake_get_llm_client)
    monkeypatch.setattr("bigas.okr.loop.llm_supports_tools", lambda _c: True)
    monkeypatch.setattr("bigas.okr.loop.run_goal_loop", fake_loop)
    monkeypatch.setattr("bigas.okr.context.gather_okr_evidence", lambda _t: {"ga4": ""})
    monkeypatch.setattr(
        "bigas.okr.ai_estimate.estimate_ai_kr_currents",
        lambda *a, **k: [],
    )
    monkeypatch.setenv("BIGAS_OKR_MAX_OPEN_CARDS", "5")

    result = run_okr_in_progress(
        objective,
        create_tasks=True,
        llm_feature="okr_evaluate",
    )
    assert features == ["okr_evaluate"]
    assert loop_calls and loop_calls[0]["thinking_level"] == "HIGH"
    assert loop_calls[0]["thinking_budget"] is None
    assert result["handler"] == "okr_evaluate"
    assert result["briefing"].startswith("Evaluate for")
    assert result.get("model") == "gemini-4-carbon"
    assert loop_calls[0].get("raise_llm_errors") is True


def test_run_okr_in_progress_evaluate_skips_thinking_level_for_gemini_3(monkeypatch):
    loop_calls = []

    class FakeClient:
        def complete_detailed(self, *args, **kwargs):
            return type("C", (), {"text": "", "tool_calls": []})()

    def fake_loop(client, *, snapshot, model="", thinking_budget=None, thinking_level=None, **kwargs):
        loop_calls.append(
            {
                "model": model,
                "thinking_level": thinking_level,
                "thinking_budget": thinking_budget,
            }
        )
        from bigas.okr.loop import GoalLoopResult

        return GoalLoopResult(briefing="ok", used_llm=True)

    store = get_ticket_store()
    board = store.create_board("dev-user", name="GPWW", project_key="GPWW")
    objective = store.create_ticket(
        board["board_id"],
        title="Grow traffic",
        issue_type="Objective",
        user_id="dev-user",
        status="In Progress (AI)",
        key_results=[{"id": "kr-sess", "title": "Sessions", "measurable": True, "baseline": 1, "target": 10, "current": 2}],
    )
    monkeypatch.setattr(
        "bigas.llm.factory.get_llm_client",
        lambda **_kwargs: (FakeClient(), "gemini-3.1-pro-preview"),
    )
    monkeypatch.setattr("bigas.okr.loop.llm_supports_tools", lambda _c: True)
    monkeypatch.setattr("bigas.okr.loop.run_goal_loop", fake_loop)
    monkeypatch.setattr("bigas.okr.context.gather_okr_evidence", lambda _t: {})
    monkeypatch.setattr("bigas.okr.ai_estimate.estimate_ai_kr_currents", lambda *a, **k: [])

    result = run_okr_in_progress(objective, create_tasks=False, llm_feature="okr_evaluate")
    assert result["ok"] is True
    assert loop_calls[0]["model"] == "gemini-3.1-pro-preview"
    assert loop_calls[0]["thinking_level"] is None
    assert loop_calls[0]["thinking_budget"] is None


def test_run_okr_in_progress_evaluate_llm_failure_does_not_succeed(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="GPWW", project_key="GPWW")
    objective = store.create_ticket(
        board["board_id"],
        title="Grow traffic",
        issue_type="Objective",
        user_id="dev-user",
        status="In Progress (AI)",
        key_results=[{"id": "kr-sess", "title": "Sessions", "measurable": True, "baseline": 1, "target": 10, "current": 2}],
    )

    def boom(**_kwargs):
        raise RuntimeError("GEMINI_API_KEY is not set")

    monkeypatch.setattr("bigas.llm.factory.get_llm_client", boom)
    monkeypatch.setattr("bigas.okr.context.gather_okr_evidence", lambda _t: {})
    monkeypatch.setattr("bigas.okr.ai_estimate.estimate_ai_kr_currents", lambda *a, **k: [])

    result = run_okr_in_progress(objective, create_tasks=True, llm_feature="okr_evaluate")
    assert result["ok"] is False
    assert "GEMINI_API_KEY" in result["error"]
    saved = store.get_ticket(objective["ticket_id"])
    assert not (saved.get("okr_phase") or "")
    assert not (saved.get("okr_briefing") or "")
    assert store.list_comments(objective["ticket_id"]) == []


def test_run_okr_in_progress_evaluate_loop_error_does_not_comment(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="GPWW", project_key="GPWW")
    objective = store.create_ticket(
        board["board_id"],
        title="Grow traffic",
        issue_type="Objective",
        user_id="dev-user",
        status="Done",
        okr_phase="plan",
        key_results=[{"id": "kr-sess", "title": "Sessions", "measurable": True, "baseline": 1, "target": 10, "current": 2}],
    )
    monkeypatch.setattr(
        "bigas.llm.factory.get_llm_client",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("llm should not run")),
    )

    blocked = run_okr_in_progress(objective, create_tasks=True, llm_feature="okr_evaluate")
    assert blocked["ok"] is False
    assert "Done" in blocked["error"]
    saved = store.get_ticket(objective["ticket_id"])
    assert saved.get("okr_phase") == "plan"
    assert store.list_comments(objective["ticket_id"]) == []

    objective = store.update_ticket(objective["ticket_id"], status="In Progress (AI)")

    def fake_loop(*_args, **_kwargs):
        raise TimeoutError("deadline exceeded")

    monkeypatch.setattr(
        "bigas.llm.factory.get_llm_client",
        lambda **_kwargs: (object(), "gemini-4-carbon"),
    )
    monkeypatch.setattr("bigas.okr.loop.llm_supports_tools", lambda _c: True)
    monkeypatch.setattr("bigas.okr.loop.run_goal_loop", fake_loop)
    monkeypatch.setattr("bigas.okr.context.gather_okr_evidence", lambda _t: {})
    monkeypatch.setattr("bigas.okr.ai_estimate.estimate_ai_kr_currents", lambda *a, **k: [])

    failed = run_okr_in_progress(objective, create_tasks=True, llm_feature="okr_evaluate")
    assert failed["ok"] is False
    assert "deadline exceeded" in failed["error"]
    saved = store.get_ticket(objective["ticket_id"])
    assert saved.get("okr_phase") == "plan"
    assert store.list_comments(objective["ticket_id"]) == []


def test_run_okr_in_progress_pulse_still_succeeds_when_loop_raises(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="GPWW", project_key="GPWW")
    objective = store.create_ticket(
        board["board_id"],
        title="Grow traffic",
        issue_type="Objective",
        user_id="dev-user",
        status="In Progress",
        key_results=[{"id": "kr-sess", "title": "Sessions", "measurable": True, "baseline": 1, "target": 10, "current": 2}],
    )

    def fake_loop(*_args, **kwargs):
        assert kwargs.get("raise_llm_errors") is not True
        raise RuntimeError("provider 500")

    monkeypatch.setattr(
        "bigas.llm.factory.get_llm_client",
        lambda **_kwargs: (object(), "gemini-3.1-pro-preview"),
    )
    monkeypatch.setattr("bigas.okr.loop.llm_supports_tools", lambda _c: True)
    monkeypatch.setattr("bigas.okr.loop.run_goal_loop", fake_loop)
    monkeypatch.setattr("bigas.okr.context.gather_okr_evidence", lambda _t: {})
    monkeypatch.setattr("bigas.okr.ai_estimate.estimate_ai_kr_currents", lambda *a, **k: [])

    result = run_okr_in_progress(objective, create_tasks=False, card_cap=0)
    assert result["ok"] is True
    assert result["handler"] == "okr_in_progress"
