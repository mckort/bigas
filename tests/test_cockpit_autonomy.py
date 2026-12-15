"""Project autonomy scorecard for the cockpit Agents page."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")

from app import create_app
from bigas.cockpit_autonomy import (
    AUTONOMY_STEPS,
    RECEIPT_MAX_PAGES,
    RECEIPT_PAGE_SIZE,
    summarize_project_autonomy,
)
from bigas.tickets import store as ticket_store_module
from bigas.tickets.release_store import reset_release_store_for_tests

_JIRA_ENV_KEYS = (
    "JIRA_BASE_URL",
    "JIRA_EMAIL",
    "JIRA_API_TOKEN",
    "JIRA_PROJECT_KEY",
    "JIRA_PROJECT_KEYS",
    "USE_INTERNAL_BOARD",
)


def _auth():
    return {"Authorization": "Bearer test-dev-token", "Content-Type": "application/json"}


@pytest.fixture
def client(monkeypatch):
    for key in _JIRA_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SECRET_MANAGER", "false")
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("BIGAS_STORAGE", "memory")
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "off")
    monkeypatch.setenv("BIGAS_AUTONOMY_PILOT", "MYL")
    monkeypatch.delenv("BIGAS_DAILY_AUTONOMY_PLAN", raising=False)
    ticket_store_module._store = None
    reset_release_store_for_tests()
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c
    ticket_store_module._store = None
    reset_release_store_for_tests()


def test_summarize_readiness_excludes_daily_plan_until_enabled(monkeypatch):
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)
    monkeypatch.delenv("BIGAS_DEPLOY_WORKFLOW_MAP", raising=False)
    monkeypatch.setenv("BIGAS_JIRA_AUTOMATION_ALLOWED_PROJECTS", "MYL")
    monkeypatch.setenv("BIGAS_JIRA_PROJECT_REPO_MAP", "MYL:mckort/mylifesdeed")
    monkeypatch.delenv("BIGAS_DAILY_AUTONOMY_PLAN", raising=False)

    row = summarize_project_autonomy(
        project_key="MYL",
        tickets=[],
        days=7,
        now=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc),
        pilot="MYL",
        name="My Life's Deed",
    )
    assert row["pilot"] is True
    assert row["total_steps"] == len(AUTONOMY_STEPS)
    daily = next(s for s in row["steps"] if s["id"] == "daily_plan")
    assert daily["ready"] is False
    assert "7am" in daily["blocker"]
    create = next(s for s in row["steps"] if s["id"] == "create_tickets")
    assert create["ready"] is True
    # Without Cursor key, implement/review stay blocked.
    impl = next(s for s in row["steps"] if s["id"] == "claim_implement")
    assert impl["ready"] is False
    for sid in ("heal_conflicts", "ci_heal", "review_autofix"):
        step = next(s for s in row["steps"] if s["id"] == sid)
        assert step["ready"] is False
        assert "CURSOR_API_KEY" in step["blocker"]


def test_summarize_realized_agent_share_and_by_agent(monkeypatch):
    monkeypatch.setenv("CURSOR_API_KEY", "cursor-test")
    monkeypatch.setenv("BIGAS_JIRA_AUTOMATION_ALLOWED_PROJECTS", "MYL")
    monkeypatch.setenv("BIGAS_JIRA_PROJECT_REPO_MAP", "MYL:mckort/mylifesdeed")
    monkeypatch.setenv("BIGAS_DEPLOY_WORKFLOW_MAP", "MYL:deploy.yml")
    monkeypatch.setenv("BIGAS_DAILY_AUTONOMY_PLAN", "on")
    monkeypatch.setenv("X_ACCOUNT_PROJECT_MAP", "mylifesdeed:MYL")
    monkeypatch.setenv("X_ACCOUNTS", "mylifesdeed")
    monkeypatch.setattr(
        "bigas.resources.product.x_posts.service.configured_x_accounts",
        lambda: ["mylifesdeed"],
    )

    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    day = now - timedelta(hours=6)
    tickets = [
        {
            "key": "MYL-1",
            "issue_type": "Task",
            "created_at": day.isoformat(),
            "reporter": {"type": "agent", "id": "grok", "display_name": "Grok"},
            "assignee": {"type": "agent", "id": "cursor", "display_name": "Cursor"},
            "in_progress_at": day.isoformat(),
            "pr_created_at": day.isoformat(),
            "claim_audit": [
                {"event": "claim", "at": day.isoformat(), "by": "grok"},
            ],
        },
        {
            "key": "MYL-2",
            "issue_type": "Task",
            "created_at": day.isoformat(),
            "reporter": {"type": "human", "id": "owner-key", "display_name": "Owner"},
            "assignee": None,
        },
        {
            "key": "MYL-99",
            "issue_type": "Objective",
            "status": "In Progress",
            "title": "Grow MYL",
            "key_results": [{"id": "kr-1", "title": "Sessions"}],
        },
    ]
    receipts = [
        {
            "card_id": "MYL-1",
            "agent_id": "grok-1",
            "agent_name": "Grok Growth",
            "started_at": day.timestamp(),
            "tools_used": {"heal_base_conflicts": 1, "trigger_deployment": 1},
        }
    ]

    row = summarize_project_autonomy(
        project_key="MYL",
        tickets=tickets,
        receipts=receipts,
        days=7,
        now=now,
        pilot="MYL",
    )
    assert row["okr"]["approved"] is True
    assert row["readiness_pct"] == 100.0
    assert row["autonomy_pct"] == 100.0 or row["autonomy_pct"] >= 90.0
    assert row["agent_events"] > 0
    assert row["human_events"] >= 1
    assert row["realized_pct"] is not None
    assert row["realized_pct"] > 50
    assert any(a["id"] == "grok" for a in row["by_agent"]) or any(
        a["id"] == "grok-1" for a in row["by_agent"]
    )
    heal = next(s for s in row["steps"] if s["id"] == "heal_conflicts")
    assert heal["agent_events"] >= 1
    deploy = next(s for s in row["steps"] if s["id"] == "production_deploy")
    assert deploy["agent_events"] >= 1


def test_autonomy_pct_penalizes_gaps_even_when_observed_is_all_ai(monkeypatch):
    """GPW-style: tickets are AI-driven, but deploy/marketing/daily plan gaps → not 100%."""
    monkeypatch.setenv("CURSOR_API_KEY", "cursor-test")
    monkeypatch.setenv("BIGAS_JIRA_AUTOMATION_ALLOWED_PROJECTS", "GPW-PROD")
    monkeypatch.setenv("BIGAS_JIRA_PROJECT_REPO_MAP", "GPW-PROD:Green-Promo-Wear-Global/GPW")
    monkeypatch.delenv("BIGAS_DEPLOY_WORKFLOW_MAP", raising=False)
    monkeypatch.delenv("X_ACCOUNT_PROJECT_MAP", raising=False)
    monkeypatch.delenv("BIGAS_DAILY_AUTONOMY_PLAN", raising=False)

    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    day = now - timedelta(hours=4)
    row = summarize_project_autonomy(
        project_key="GPW-PROD",
        tickets=[
            {
                "key": "GPW-PROD-1",
                "issue_type": "Task",
                "created_at": day.isoformat(),
                "reporter": {"type": "agent", "id": "cursor", "display_name": "Cursor"},
                "assignee": {"type": "agent", "id": "cursor", "display_name": "Cursor"},
                "in_progress_at": day.isoformat(),
                "pr_created_at": day.isoformat(),
            }
        ],
        days=7,
        now=now,
        pilot="MYL",
    )
    assert row["observed_pct"] == 100.0 or row["realized_pct"] == 100.0
    assert row["gap_steps"] >= 3
    assert row["autonomy_pct"] == row["readiness_pct"]
    assert row["autonomy_pct"] < 100.0
    assert row["autonomy_pct"] == 70.0


def test_human_assignee_pipeline_stamps_count_as_human(monkeypatch):
    monkeypatch.setenv("CURSOR_API_KEY", "cursor-test")
    monkeypatch.setenv("BIGAS_JIRA_AUTOMATION_ALLOWED_PROJECTS", "MYL")
    monkeypatch.setenv("BIGAS_JIRA_PROJECT_REPO_MAP", "MYL:mckort/mylifesdeed")
    monkeypatch.setenv("BIGAS_DEPLOY_WORKFLOW_MAP", "MYL:deploy.yml")
    monkeypatch.setenv("X_ACCOUNT_PROJECT_MAP", "mylifesdeed:MYL")
    monkeypatch.setenv("BIGAS_DAILY_AUTONOMY_PLAN", "on")

    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    day = now - timedelta(hours=3)
    row = summarize_project_autonomy(
        project_key="MYL",
        tickets=[
            {
                "key": "MYL-7",
                "issue_type": "Task",
                "assignee": {"type": "human", "id": "owner-key", "display_name": "Owner"},
                "in_progress_at": day.isoformat(),
                "pr_created_at": day.isoformat(),
            }
        ],
        days=7,
        now=now,
        pilot="MYL",
    )
    impl = next(s for s in row["steps"] if s["id"] == "claim_implement")
    review = next(s for s in row["steps"] if s["id"] == "review_autofix")
    assert impl["human_events"] >= 1
    assert impl["agent_events"] == 0
    assert review["human_events"] >= 1
    assert review["agent_events"] == 0


def test_done_objective_does_not_mark_okrs_approved():
    row = summarize_project_autonomy(
        project_key="MYL",
        tickets=[
            {
                "key": "MYL-1",
                "issue_type": "Objective",
                "status": "Done",
                "title": "Old goal",
                "key_results": [{"id": "kr-old"}],
            },
            {
                "key": "MYL-2",
                "issue_type": "Objective",
                "status": "Description approval (manual)",
                "title": "New goal",
                "key_results": [{"id": "kr-new"}],
            },
        ],
        days=7,
        now=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc),
        pilot="MYL",
    )
    assert row["okr"]["approved"] is False
    assert row["okr"]["proposed"] is True


def test_cockpit_agents_api_includes_autonomy(client, monkeypatch):
    monkeypatch.setenv("BIGAS_AUTONOMY_PILOT", "MYL")
    resp = client.get("/api/cockpit/agents?days=7", headers=_auth())
    assert resp.status_code == 200
    body = resp.get_json()
    autonomy = body["autonomy"]
    assert autonomy["pilot_project"] == "MYL"
    assert autonomy["manual_gate"]["id"] == "okr_approval"
    assert autonomy["truncated"] is False
    assert autonomy["receipt_scan_cap"] == RECEIPT_PAGE_SIZE * RECEIPT_MAX_PAGES
    assert len(autonomy["catalog"]) == len(AUTONOMY_STEPS)
    assert "totals" in autonomy
    assert "projects" in autonomy


def test_parse_time_rejects_bool():
    from bigas.cockpit_autonomy import _parse_time

    assert _parse_time(True) is None
    assert _parse_time(False) is None
    parsed = _parse_time(1_700_000_000)
    assert parsed is not None
    assert parsed.tzinfo is not None


def test_heal_and_ci_need_a_mapped_repo(monkeypatch):
    monkeypatch.setenv("CURSOR_API_KEY", "cursor-test")
    monkeypatch.delenv("BIGAS_JIRA_PROJECT_REPO_MAP", raising=False)
    monkeypatch.delenv("BIGAS_PORTFOLIO_FILE", raising=False)

    row = summarize_project_autonomy(
        project_key="ZZZ",
        tickets=[],
        days=7,
        now=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc),
        pilot="MYL",
    )
    for sid in ("heal_conflicts", "ci_heal", "claim_implement"):
        step = next(s for s in row["steps"] if s["id"] == sid)
        assert step["ready"] is False
        assert "No GitHub repo" in step["blocker"]


def test_load_gateway_receipts_pages_until_window(monkeypatch):
    from bigas.cockpit_autonomy import RECEIPT_PAGE_SIZE, _load_gateway_receipts, _window_start
    from bigas.gateway.store import get_gateway_store, reset_gateway_store_for_tests

    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("BIGAS_STORAGE", "memory")
    reset_gateway_store_for_tests()
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    start = _window_start(now, 7)
    store = get_gateway_store()
    try:
        for i in range(130):
            store.put_receipt(
                {
                    "id": f"run_{i:04d}",
                    "started_at": (now - timedelta(minutes=i)).timestamp(),
                    "status": "completed",
                    "agent_id": "grok",
                    "tools_used": {},
                }
            )
        for i in range(20):
            store.put_receipt(
                {
                    "id": f"old_{i:04d}",
                    "started_at": (start - timedelta(days=1, minutes=i)).timestamp(),
                    "status": "completed",
                    "agent_id": "grok",
                    "tools_used": {},
                }
            )
        rows, truncated = _load_gateway_receipts(start)
        assert truncated is False
        assert len(rows) == 130
        assert all(str(row["id"]).startswith("run_") for row in rows)
        assert len(rows) > RECEIPT_PAGE_SIZE
    finally:
        reset_gateway_store_for_tests()


def test_load_gateway_receipts_flags_page_cap(monkeypatch):
    from bigas import cockpit_autonomy as ca
    from bigas.gateway.store import get_gateway_store, reset_gateway_store_for_tests

    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("BIGAS_STORAGE", "memory")
    monkeypatch.setattr(ca, "RECEIPT_MAX_PAGES", 1)
    reset_gateway_store_for_tests()
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    start = ca._window_start(now, 7)
    store = get_gateway_store()
    try:
        for i in range(130):
            store.put_receipt(
                {
                    "id": f"run_{i:04d}",
                    "started_at": (now - timedelta(minutes=i)).timestamp(),
                    "status": "completed",
                    "agent_id": "grok",
                    "tools_used": {},
                }
            )
        rows, truncated = ca._load_gateway_receipts(start)
        assert truncated is True
        assert len(rows) == ca.RECEIPT_PAGE_SIZE
    finally:
        reset_gateway_store_for_tests()
