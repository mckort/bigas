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


def test_compute_verdict_compares_prediction():
    partial, partial_reason = compute_verdict(
        baseline=100.0,
        measured=110.0,
        direction="increase",
        predicted_effect="+15%",
        metric="sessions",
    )
    assert partial == "keep"
    assert "Partial" in partial_reason

    shortfall, shortfall_reason = compute_verdict(
        baseline=100.0,
        measured=104.0,
        direction="increase",
        predicted_effect="+15%",
        metric="sessions",
    )
    assert shortfall == "unclear"
    assert "inconclusive" in shortfall_reason

    met, met_reason = compute_verdict(
        baseline=100.0,
        measured=120.0,
        direction="increase",
        predicted_effect="+15%",
        metric="sessions",
    )
    assert met == "keep"
    assert "meets predicted" in met_reason

    unscoped, unscoped_reason = compute_verdict(
        baseline=100.0,
        measured=110.0,
        direction="increase",
        predicted_effect="",
        metric="sessions",
    )
    assert unscoped == "keep"
    assert "after completion" in unscoped_reason

    wrong_way, _ = compute_verdict(
        baseline=100.0,
        measured=80.0,
        direction="increase",
        predicted_effect="+15%",
        metric="sessions",
    )
    assert wrong_way == "kill"

    decrease_partial, decrease_reason = compute_verdict(
        baseline=100.0,
        measured=90.0,
        direction="decrease",
        predicted_effect="-20%",
        metric="bounce",
    )
    assert decrease_partial == "keep"
    assert "Partial" in decrease_reason

    decrease_met, decrease_met_reason = compute_verdict(
        baseline=100.0,
        measured=70.0,
        direction="decrease",
        predicted_effect="-20%",
        metric="bounce",
    )
    assert decrease_met == "keep"
    assert "meets predicted" in decrease_met_reason


def test_review_card_falls_back_to_updated_at_when_done_at_missing():
    store = get_ticket_store()
    board = store.create_board(USER, name="OKR", project_key="BIG")
    legacy = store.create_ticket(board["board_id"], title="Legacy done", status="Done")
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    store.update_ticket(legacy["ticket_id"], done_at="", updated_at=old)
    loaded = store.get_ticket(legacy["ticket_id"])
    assert not loaded.get("done_at")
    result = review_card(loaded, store=store)
    assert result and result["verdict"] == "unclear"

    fresh = store.create_ticket(board["board_id"], title="Fresh legacy", status="Done")
    store.update_ticket(fresh["ticket_id"], done_at="")
    skipped = review_card(store.get_ticket(fresh["ticket_id"]), store=store)
    assert skipped is None


def test_review_card_rerun_updates_same_learning_and_skips_duplicate_comment():
    store = get_ticket_store()
    board = store.create_board(USER, name="OKR", project_key="BIG")
    objective = store.create_ticket(
        board["board_id"],
        title="Grow signups",
        issue_type="Objective",
        labels=["objective"],
    )
    card = store.create_ticket(
        board["board_id"],
        title="CTA test",
        status="Done",
        parent_key=objective["key"],
    )
    done_at = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    store.update_ticket(card["ticket_id"], done_at=done_at)
    card = store.get_ticket(card["ticket_id"])

    first = review_card(card, store=store, force=True)
    assert first
    card = store.get_ticket(card["ticket_id"])
    second = review_card(card, store=store, force=True)
    assert second and second["verdict"] == first["verdict"]

    learnings = get_learning_store().list_all()
    assert len(learnings) == 1
    assert learnings[0]["id"] == f"learning-{card['ticket_id']}"
    comments = [
        item
        for item in (store.get_ticket(card["ticket_id"]).get("comments") or [])
        if item.get("author_name") == "OKR impact review"
    ]
    assert len(comments) == 1
    obj = store.get_ticket(objective["ticket_id"])
    assert len(obj.get("okr_learning_log") or []) == 1

    get_learning_store().patch(
        learnings[0]["id"],
        {"override_verdict": "kill", "override_reason": "manual"},
    )
    review_card(store.get_ticket(card["ticket_id"]), store=store, force=True)
    kept = get_learning_store().get(learnings[0]["id"])
    assert kept["override_verdict"] == "kill"
    assert kept["override_reason"] == "manual"
    assert len(get_learning_store().list_all()) == 1
    comments = [
        item
        for item in (store.get_ticket(card["ticket_id"]).get("comments") or [])
        if item.get("author_name") == "OKR impact review"
    ]
    assert len(comments) == 1


def test_review_card_reuses_existing_learning_id():
    store = get_ticket_store()
    board = store.create_board(USER, name="OKR", project_key="BIG")
    objective = store.create_ticket(
        board["board_id"],
        title="Grow signups",
        issue_type="Objective",
        labels=["objective"],
    )
    card = store.create_ticket(
        board["board_id"],
        title="CTA test",
        status="Done",
        parent_key=objective["key"],
    )
    legacy_id = "legacy-learning-1"
    legacy = {
        "id": legacy_id,
        "card_id": card["ticket_id"],
        "card_key": card["key"],
        "objective_id": objective["ticket_id"],
        "objective_key": objective["key"],
        "verdict": "unclear",
        "reason": "old",
        "card_title": card["title"],
    }
    get_learning_store().put(legacy)
    store.update_ticket(objective["ticket_id"], okr_learning_log=[legacy])
    done_at = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    store.update_ticket(card["ticket_id"], done_at=done_at)
    review_card(store.get_ticket(card["ticket_id"]), store=store, force=True)
    stored = get_learning_store().list_all()
    assert [item["id"] for item in stored] == [legacy_id]
    assert len(store.get_ticket(objective["ticket_id"]).get("okr_learning_log") or []) == 1


def test_review_windows_do_not_share_the_done_day(monkeypatch):
    store = get_ticket_store()
    board = store.create_board(USER, name="OKR", project_key="BIG")
    done_at = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    card = store.create_ticket(board["board_id"], title="CTA test", status="Done")
    store.update_ticket(card["ticket_id"], done_at=done_at, okr_metric="sessions")
    card = store.get_ticket(card["ticket_id"])
    done_dt = datetime.fromisoformat(done_at.replace("Z", "+00:00"))
    calls = []

    def fake_ga4(_project, _metric, start, end):
        calls.append((start, end))
        return 10.0

    monkeypatch.setattr("bigas.okr.impact_review._metric_totals_ga4", fake_ga4)
    review_card(card, store=store, force=True)
    assert len(calls) == 2
    _baseline_start, baseline_end = calls[0]
    measured_start, _measured_end = calls[1]
    assert baseline_end.date() == (done_dt - timedelta(days=1)).date()
    assert measured_start.date() == done_dt.date()
    assert baseline_end.date() < measured_start.date()


def test_run_impact_review_batch_rejects_other_users_card():
    store = get_ticket_store()
    mine = store.create_board(USER, name="Mine", project_key="BIG")
    theirs = store.create_board("other-user", name="Theirs", project_key="OTHER")
    own = store.create_ticket(mine["board_id"], title="Mine", status="Done")
    secret = store.create_ticket(theirs["board_id"], title="Secret", status="Done")

    stolen = run_impact_review_batch(user_id=USER, card_id=secret["ticket_id"], force=True)
    assert stolen["ok"]
    assert stolen["reviewed_count"] == 0
    assert not store.get_ticket(secret["ticket_id"]).get("impact_review")

    owned = run_impact_review_batch(user_id=USER, card_id=own["ticket_id"])
    assert owned["reviewed_count"] == 1
    assert store.get_ticket(own["ticket_id"]).get("impact_review")


@pytest.fixture
def api_client(monkeypatch):
    monkeypatch.setenv("CHAT_AUTH_MODE", "dev")
    monkeypatch.setenv("CHAT_DEV_TOKEN", "test-dev-token")
    monkeypatch.setenv("CHAT_ENABLED", "true")
    from flask import Flask

    from bigas.resources.tickets.endpoints import tickets_bp

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(tickets_bp)
    with app.test_client() as client:
        yield client


def _auth_headers():
    return {"Authorization": "Bearer test-dev-token", "Content-Type": "application/json"}


def test_learnings_list_hides_empty_keys_and_matches_case(api_client):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="OKR", project_key="BIG")
    owned = store.create_ticket(board["board_id"], title="Owned", key="BIG-9")
    blank = store.create_ticket(board["board_id"], title="Blank")
    blank_row = store.get_ticket(blank["ticket_id"]) or blank
    blank_row = dict(blank_row)
    blank_row["key"] = ""
    store._s.ticket_put(blank["ticket_id"], blank_row)
    learning_store = get_learning_store()
    learning_store._entries["mixed"] = {
        "id": "mixed",
        "objective_key": "big-9",
        "card_key": "",
        "verdict": "kill",
        "reason": "mixed case",
        "effective_verdict": "kill",
        "card_title": "Case",
    }
    learning_store._entries["by-card"] = {
        "id": "by-card",
        "objective_key": "",
        "card_key": owned["key"].lower(),
        "verdict": "keep",
        "reason": "card key",
        "effective_verdict": "keep",
        "card_title": "Card",
    }
    learning_store.put(
        {
            "id": "empty-learning",
            "objective_key": "",
            "card_key": "",
            "verdict": "keep",
            "reason": "should not leak",
            "card_title": "Ghost",
        }
    )
    learning_store.put(
        {
            "id": "foreign",
            "objective_key": "OTHER-1",
            "card_key": "OTHER-2",
            "verdict": "keep",
            "reason": "other tenant",
            "card_title": "Other",
        }
    )

    listed = api_client.get("/api/okr/learnings", headers=_auth_headers())
    assert listed.status_code == 200
    ids = {item["id"] for item in listed.get_json()["learnings"]}
    assert ids == {"mixed", "by-card"}

    forbidden = api_client.patch(
        "/api/okr/learnings/empty-learning",
        headers=_auth_headers(),
        json={"override_verdict": "kill"},
    )
    assert forbidden.status_code == 403


def test_learnings_patch_keeps_omitted_fields_and_clears_verdict(api_client):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="OKR", project_key="BIG")
    store.create_ticket(board["board_id"], title="Owned", key="BIG-9")
    get_learning_store().put(
        {
            "id": "learning-keep",
            "objective_key": "big-9",
            "card_key": "BIG-9",
            "verdict": "keep",
            "reason": "auto",
            "override_verdict": "kill",
            "override_reason": "founder note",
            "card_title": "CTA",
        }
    )
    headers = _auth_headers()

    untouched = api_client.patch("/api/okr/learnings/learning-keep", headers=headers, json={})
    assert untouched.status_code == 200
    assert untouched.get_json()["learning"]["override_verdict"] == "kill"
    assert untouched.get_json()["learning"]["override_reason"] == "founder note"

    invalid = api_client.patch(
        "/api/okr/learnings/learning-keep",
        headers=headers,
        json={"override_verdict": "ship"},
    )
    assert invalid.status_code == 400
    assert get_learning_store().get("learning-keep")["override_verdict"] == "kill"

    updated = api_client.patch(
        "/api/okr/learnings/learning-keep",
        headers=headers,
        json={"override_verdict": "unclear"},
    )
    assert updated.status_code == 200
    body = updated.get_json()["learning"]
    assert body["override_verdict"] == "unclear"
    assert body["override_reason"] == "founder note"

    cleared = api_client.patch(
        "/api/okr/learnings/learning-keep",
        headers=headers,
        json={"override_verdict": ""},
    )
    assert cleared.status_code == 200
    cleared_body = cleared.get_json()["learning"]
    assert not cleared_body.get("override_verdict")
    assert cleared_body["effective_verdict"] == "keep"
    assert cleared_body["override_reason"] == "founder note"