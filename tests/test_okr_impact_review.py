"""BIG-224: OKR impact review and learning log."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from bigas.okr.impact_review import (
    compute_verdict,
    default_days_after_done,
    normalize_impact_review,
    review_card,
    run_impact_review_batch,
)
from bigas.okr.learning_log import (
    format_learning_log_for_prompt,
    get_learning_store,
    normalize_learning_entry,
    reset_learning_store_for_tests,
)
from bigas.tickets import store as ticket_store_module
from bigas.tickets.store import get_ticket_store

USER = "test-okr-impact-user"


@pytest.fixture(autouse=True)
def _clean_stores(monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    ticket_store_module._store = None
    reset_learning_store_for_tests()
    yield
    ticket_store_module._store = None
    reset_learning_store_for_tests()


def test_compute_verdict_unclear_without_data():
    verdict, reason = compute_verdict(
        baseline=None,
        measured=1.0,
        direction="increase",
        predicted_effect="+10%",
        metric="signup",
    )
    assert verdict == "unclear"
    assert "could not be resolved" in reason.lower() or "no data" in reason.lower()


def test_compute_verdict_keep_on_improvement():
    verdict, _ = compute_verdict(
        baseline=10.0,
        measured=20.0,
        direction="increase",
        predicted_effect="+15%",
        metric="sessions",
    )
    assert verdict == "keep"


def test_compute_verdict_kill_on_flat():
    verdict, _ = compute_verdict(
        baseline=100.0,
        measured=100.5,
        direction="increase",
        predicted_effect="+10%",
        metric="sessions",
    )
    assert verdict == "kill"


def test_review_card_posts_comment_and_learning(monkeypatch):
    store = get_ticket_store()
    board = store.create_board(USER, name="OKR", project_key="BIG")
    objective = store.create_ticket(
        board["board_id"],
        title="Grow signups",
        issue_type="Objective",
        labels=["objective"],
        key_results=[
            {
                "id": "kr-test01",
                "title": "Signups",
                "metric": "signup_complete",
                "baseline": 10,
                "target": 20,
                "current": 10,
                "measurable": True,
                "direction": "increase",
                "source": "ga4",
            }
        ],
    )
    done_at = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    card = store.create_ticket(
        board["board_id"],
        title="CTA test",
        status="Done",
        parent_key=objective["key"],
        parent_kr_id="kr-test01",
        labels=["okr"],
    )
    store.update_ticket(card["ticket_id"], done_at=done_at, okr_metric="signup_complete", predicted_effect="+15%")
    card = store.get_ticket(card["ticket_id"])
    done_dt = datetime.fromisoformat(done_at.replace("Z", "+00:00"))

    def fake_ga4(_project, _metric, _start, _end):
        if _end <= done_dt:
            return 10.0
        return 25.0

    monkeypatch.setattr("bigas.okr.impact_review._metric_totals_ga4", fake_ga4)

    result = review_card(card, store=store, force=True)
    assert result and result["verdict"] == "keep"
    refreshed = store.get_ticket(card["ticket_id"])
    assert refreshed.get("impact_review")
    assert any("impact review" in (c.get("body") or "").lower() for c in refreshed.get("comments") or [])
    obj = store.get_ticket(objective["ticket_id"])
    assert len(obj.get("okr_learning_log") or []) == 1
    assert get_learning_store().list_all()


def test_run_impact_review_skips_young_done_cards():
    store = get_ticket_store()
    board = store.create_board(USER, name="OKR", project_key="BIG")
    card = store.create_ticket(board["board_id"], title="Fresh", status="Done", labels=["okr"])
    done_at = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    store.update_ticket(card["ticket_id"], done_at=done_at)
    out = run_impact_review_batch(user_id=USER)
    assert out["ok"]
    assert out["reviewed_count"] == 0


def test_format_learning_log_prompt_cross_project():
    entries = [
        normalize_learning_entry(
            {
                "id": "1",
                "project_key": "GPWW",
                "verdict": "keep",
                "card_title": "CTA",
                "metric": "clicks",
                "reason": "Worked",
            }
        ),
        normalize_learning_entry(
            {
                "id": "2",
                "project_key": "BIG",
                "verdict": "kill",
                "card_title": "Banner",
                "metric": "views",
                "reason": "No lift",
            }
        ),
    ]
    text = format_learning_log_for_prompt(entries, project_key="BIG", include_other_projects=True)
    assert "Other projects" in text
    assert "DO NOT repeat" in text
    assert "GPWW" in text


def test_normalize_impact_review():
    raw = {"verdict": "unclear", "reason": "No metric"}
    norm = normalize_impact_review(raw)
    assert norm and norm["verdict"] == "unclear"
    assert default_days_after_done() >= 1