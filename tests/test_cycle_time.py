"""Cycle-time stamps: In Progress → PR → merge."""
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
os.environ.setdefault("USE_INTERNAL_BOARD", "true")

from bigas.cockpit import build_cockpit
from bigas.tickets import store as ticket_store_module
from bigas.tickets.attachments import reset_attachment_blob_store_for_tests, set_image_describer
from bigas.tickets.cycle_time import aggregate_cycle_stats, ticket_cycle_metrics
from bigas.tickets.release_store import reset_release_store_for_tests
from bigas.tickets.review import attach_review_from_pr
from bigas.tickets.service import TicketService


@pytest.fixture(autouse=True)
def _fresh_store(monkeypatch):
    for key in (
        "JIRA_BASE_URL",
        "JIRA_EMAIL",
        "JIRA_API_TOKEN",
        "JIRA_PROJECT_KEY",
        "JIRA_PROJECT_KEYS",
        "USE_INTERNAL_BOARD",
    ):
        monkeypatch.delenv(key, raising=False)
    ticket_store_module._store = None
    reset_release_store_for_tests()
    reset_attachment_blob_store_for_tests()
    set_image_describer(None)
    monkeypatch.setattr(
        "bigas.tickets.service.dispatch_ticket_status_automation",
        lambda *args, **kwargs: None,
    )
    yield
    ticket_store_module._store = None
    reset_release_store_for_tests()
    reset_attachment_blob_store_for_tests()
    set_image_describer(None)


def test_in_progress_stamp_set_once_on_reentry():
    svc = TicketService()
    ticket = svc.create_ticket_for_project(
        "BIG",
        title="Cycle stamp",
        description="",
        status="To Do",
    )
    assert not ticket.get("in_progress_at")

    moved = svc.update_ticket(ticket["ticket_id"], user_id="dev-user", status="In Progress (AI)")
    first = moved["in_progress_at"]
    assert first

    parked = svc.update_ticket(ticket["ticket_id"], user_id="dev-user", status="To Do")
    assert parked["in_progress_at"] == first

    again = svc.update_ticket(ticket["ticket_id"], user_id="dev-user", status="In Progress (AI)")
    assert again["in_progress_at"] == first


def test_create_in_progress_stamps_immediately():
    ticket = TicketService().create_ticket_for_project(
        "BIG",
        title="Already working",
        description="",
        status="In Progress (AI)",
    )
    assert ticket["status"] == "In Progress (AI)"
    assert ticket["in_progress_at"]


def test_attach_pr_and_final_approval_complete_cycle(monkeypatch):
    monkeypatch.setattr(
        "bigas.tickets.review.list_pr_file_paths",
        lambda *args, **kwargs: [],
    )
    svc = TicketService()
    ticket = svc.create_ticket_for_project(
        "BIG",
        title="Ship it",
        description="",
        status="In Progress (AI)",
    )
    key = ticket["key"]
    assert ticket["in_progress_at"]

    review = attach_review_from_pr(
        key,
        pr_url="https://github.com/mckort/bigas/pull/999",
        pr_title="BIG-999: Ship it",
        file_paths=[],
        comment=False,
    )
    assert review["pr_url"]
    store = ticket_store_module.get_ticket_store()
    after_pr = store.get_ticket_by_key(key)
    assert after_pr["pr_created_at"]
    first_pr = after_pr["pr_created_at"]

    attach_review_from_pr(
        key,
        pr_url="https://github.com/mckort/bigas/pull/999",
        pr_title="BIG-999: Ship it again",
        file_paths=[],
        comment=False,
    )
    assert store.get_ticket_by_key(key)["pr_created_at"] == first_pr

    done = svc.update_ticket(
        ticket["ticket_id"],
        user_id="dev-user",
        status="Final approval (manual)",
    )
    assert done["pr_merged_at"]
    metrics = ticket_cycle_metrics(done)
    assert metrics["hours_to_pr"] is not None
    assert metrics["hours_to_merge"] is not None
    assert metrics["hours_to_merge"] >= 0


def test_personal_in_progress_also_stamps():
    store = ticket_store_module.get_ticket_store()
    boards = store.ensure_default_boards("dev-user")
    personal = next(b for b in boards if not b.get("project_key"))
    ticket = store.create_ticket(
        personal["board_id"],
        title="Personal chore",
        status="To Do",
        user_id="dev-user",
    )
    updated = store.update_ticket(ticket["ticket_id"], status="In Progress", user_id="dev-user")
    assert updated["in_progress_at"]


def test_research_and_design_stage_stamps():
    svc = TicketService()
    ticket = svc.create_ticket_for_project(
        "BIG",
        title="Stage timers",
        description="",
        status="To Do",
    )
    researching = svc.update_ticket(
        ticket["ticket_id"],
        user_id="dev-user",
        status="Research and describe (AI)",
    )
    assert researching["research_started_at"]
    first = researching["research_started_at"]

    parked = svc.update_ticket(ticket["ticket_id"], user_id="dev-user", status="To Do")
    assert parked["research_started_at"] == first

    again = svc.update_ticket(
        ticket["ticket_id"],
        user_id="dev-user",
        status="Research and describe (AI)",
    )
    assert again["research_started_at"] == first

    described = svc.update_ticket(
        ticket["ticket_id"],
        user_id="dev-user",
        status="Description approval (manual)",
    )
    assert described["research_finished_at"]

    designing = svc.update_ticket(
        ticket["ticket_id"],
        user_id="dev-user",
        status="Design and plan (AI)",
    )
    assert designing["design_started_at"]
    designed = svc.update_ticket(
        ticket["ticket_id"],
        user_id="dev-user",
        status="Design approval (manual)",
    )
    assert designed["design_finished_at"]


def test_aggregate_research_and_design_hours():
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    stats = aggregate_cycle_stats(
        [
            {
                "issue_type": "Task",
                "research_started_at": (now - timedelta(hours=3)).isoformat(),
                "research_finished_at": (now - timedelta(hours=1)).isoformat(),
                "design_started_at": (now - timedelta(hours=2)).isoformat(),
                "design_finished_at": (now - timedelta(minutes=30)).isoformat(),
            },
            {
                "issue_type": "Task",
                "research_started_at": (now - timedelta(hours=5)).isoformat(),
                "research_finished_at": (now - timedelta(hours=4)).isoformat(),
            },
        ],
        since=now - timedelta(days=7),
    )
    assert stats["research_sample_count"] == 2
    assert stats["avg_research_hours"] == 1.5  # (2 + 1) / 2
    assert stats["design_sample_count"] == 1
    assert stats["avg_design_hours"] == 1.5


def test_aggregate_ignores_negative_stage_durations():
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    stats = aggregate_cycle_stats(
        [
            {
                "issue_type": "Task",
                "research_started_at": now.isoformat(),
                "research_finished_at": (now - timedelta(hours=2)).isoformat(),
                "design_started_at": now.isoformat(),
                "design_finished_at": (now - timedelta(hours=1)).isoformat(),
            },
            {
                "issue_type": "Task",
                "research_started_at": (now - timedelta(hours=3)).isoformat(),
                "research_finished_at": (now - timedelta(hours=1)).isoformat(),
            },
        ],
        since=now - timedelta(days=7),
    )
    assert stats["research_sample_count"] == 1
    assert stats["avg_research_hours"] == 2.0
    assert stats["design_sample_count"] == 0
    assert stats["avg_design_hours"] is None


def test_week_stats_include_cycle_averages():
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    ip = (now - timedelta(hours=20)).isoformat()
    pr = (now - timedelta(hours=10)).isoformat()
    merged = (now - timedelta(hours=2)).isoformat()
    board = {"board_id": "b1", "project_key": "VFA", "name": "VC Field Assistant"}
    payload = build_cockpit(
        boards=[board],
        tickets_by_board={
            "b1": [
                {
                    "ticket_id": "1",
                    "board_id": "b1",
                    "key": "VFA-1",
                    "title": "Fast",
                    "status": "Final approval (manual)",
                    "issue_type": "Task",
                    "updated_at": merged,
                    "in_progress_at": ip,
                    "pr_created_at": pr,
                    "pr_merged_at": merged,
                },
                {
                    "ticket_id": "2",
                    "board_id": "b1",
                    "key": "VFA-2",
                    "title": "Slow",
                    "status": "Done",
                    "issue_type": "Task",
                    "updated_at": merged,
                    "in_progress_at": (now - timedelta(hours=40)).isoformat(),
                    "pr_created_at": (now - timedelta(hours=30)).isoformat(),
                    "pr_merged_at": merged,
                },
                {
                    "ticket_id": "3",
                    "board_id": "b1",
                    "key": "VFA-3",
                    "title": "No stamps",
                    "status": "Done",
                    "issue_type": "Task",
                    "updated_at": merged,
                },
            ]
        },
        threads=[],
        now=now,
    )
    week = payload["week"]
    assert week["cycle_sample_count"] == 2
    assert week["cycle_pr_sample_count"] == 2
    assert week["avg_hours_to_pr"] == 10.0  # (10 + 10) / 2
    assert week["avg_hours_to_merge"] == 28.0  # (18 + 38) / 2
    assert {card["hours_to_merge"] for card in week["cards"] if card.get("hours_to_merge") is not None} == {
        18.0,
        38.0,
    }


def test_aggregate_treats_naive_since_as_utc():
    merged = datetime(2026, 11, 10, 12, tzinfo=timezone.utc)
    started = merged - timedelta(hours=5)
    stats = aggregate_cycle_stats(
        [
            {
                "issue_type": "Task",
                "in_progress_at": started.isoformat(),
                "pr_created_at": (started + timedelta(hours=2)).isoformat(),
                "pr_merged_at": merged.isoformat(),
            }
        ],
        since=datetime(2026, 11, 9, 0, 0, 0),
    )
    assert stats["cycle_sample_count"] == 1
    assert stats["avg_hours_to_merge"] == 5.0
    assert stats["avg_hours_to_pr"] == 2.0


def test_week_stats_count_a_shared_card_once():
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    merged = (now - timedelta(hours=2)).isoformat()
    shared = {
        "ticket_id": "1",
        "key": "VFA-1",
        "title": "Shared",
        "status": "Done",
        "issue_type": "Task",
        "updated_at": merged,
        "in_progress_at": (now - timedelta(hours=20)).isoformat(),
        "pr_created_at": (now - timedelta(hours=10)).isoformat(),
        "pr_merged_at": merged,
    }
    key_only = {
        "key": "VFA-9",
        "title": "Key only",
        "status": "Done",
        "issue_type": "Task",
        "updated_at": merged,
        "in_progress_at": (now - timedelta(hours=8)).isoformat(),
        "pr_merged_at": merged,
    }
    payload = build_cockpit(
        boards=[
            {"board_id": "b1", "project_key": "VFA", "name": "Board A"},
            {"board_id": "b2", "project_key": "VFA", "name": "Board B"},
        ],
        tickets_by_board={
            "b1": [shared, key_only],
            "b2": [dict(shared), dict(key_only)],
        },
        threads=[],
        now=now,
    )
    week = payload["week"]
    assert week["cycle_sample_count"] == 2
    assert week["cycle_pr_sample_count"] == 1
    assert week["avg_hours_to_pr"] == 10.0
    assert week["avg_hours_to_merge"] == 12.0  # (18 + 6) / 2


def test_aggregate_ignores_old_merges():
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    since = now - timedelta(days=7)
    stats = aggregate_cycle_stats(
        [
            {
                "issue_type": "Task",
                "in_progress_at": (now - timedelta(days=20)).isoformat(),
                "pr_created_at": (now - timedelta(days=19)).isoformat(),
                "pr_merged_at": (now - timedelta(days=18)).isoformat(),
            }
        ],
        since=since,
    )
    assert stats["cycle_sample_count"] == 0
    assert stats["avg_hours_to_merge"] is None
