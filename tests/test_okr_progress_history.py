"""KR progress_history: append on every measurement, preserve across saves."""

from __future__ import annotations

import os
from datetime import datetime, timezone

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")

from bigas.okr.model import (
    KR_PROGRESS_HISTORY_CAP,
    append_kr_progress,
    merge_key_results_progress,
    normalize_key_result,
    normalize_progress_point,
)
from bigas.okr.plan import apply_current_updates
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


def test_normalize_key_result_preserves_progress_history():
    kr = normalize_key_result(
        {
            "title": "Website visitors",
            "baseline": 0,
            "target": 1000,
            "current": 256,
            "source": "ga4",
            "progress_history": [
                {"at": "2026-12-09T10:00:00+00:00", "value": 116, "source": "ga4"},
                {"at": "2026-12-16T10:00:00+00:00", "value": 256, "source": "ga4"},
                {"at": "bad", "value": "x"},
            ],
        }
    )
    assert kr is not None
    assert kr["progress_history"] == [
        {"at": "2026-12-09T10:00:00+00:00", "value": 116.0, "source": "ga4"},
        {"at": "2026-12-16T10:00:00+00:00", "value": 256.0, "source": "ga4"},
    ]


def test_append_kr_progress_records_same_value_and_caps():
    kr = {"id": "kr-visit", "source": "ga4", "progress_history": []}
    append_kr_progress(kr, 116, at="2026-12-09T10:00:00+00:00", source="ga4")
    append_kr_progress(kr, 116, at="2026-12-16T10:00:00+00:00", source="ga4")
    assert len(kr["progress_history"]) == 2
    assert kr["progress_history"][0]["value"] == 116.0
    assert kr["progress_history"][1]["value"] == 116.0

    for i in range(KR_PROGRESS_HISTORY_CAP + 5):
        append_kr_progress(
            kr,
            i,
            at=f"2027-01-{(i % 28) + 1:02d}T12:00:00+00:00",
            source="ga4",
        )
    assert len(kr["progress_history"]) == KR_PROGRESS_HISTORY_CAP
    assert kr["progress_history"][-1]["value"] == float(KR_PROGRESS_HISTORY_CAP + 5 - 1)


def test_apply_current_updates_appends_even_when_unchanged():
    krs = [
        {
            "id": "kr-a",
            "measurable": True,
            "current": 116,
            "source": "ga4",
            "progress_history": [],
        }
    ]
    apply_current_updates(
        krs,
        [
            {
                "id": "kr-a",
                "current": 116,
                "source": "ga4",
                "updated_at": "2026-12-09T10:00:00+00:00",
            }
        ],
    )
    apply_current_updates(
        krs,
        [
            {
                "id": "kr-a",
                "current": 116,
                "source": "ga4",
                "updated_at": "2026-12-16T10:00:00+00:00",
            }
        ],
    )
    hist = krs[0]["progress_history"]
    assert len(hist) == 2
    assert hist[0] == {
        "at": "2026-12-09T10:00:00+00:00",
        "value": 116.0,
        "source": "ga4",
    }
    assert hist[1] == {
        "at": "2026-12-16T10:00:00+00:00",
        "value": 116.0,
        "source": "ga4",
    }


def test_merge_sign_off_appends_title_only_does_not():
    previous = [
        {
            "id": "kr-a",
            "title": "Visitors",
            "measurable": True,
            "current": 116,
            "source": "ga4",
            "progress_history": [
                {"at": "2026-12-09T10:00:00+00:00", "value": 116, "source": "ga4"},
            ],
        }
    ]
    signed = merge_key_results_progress(
        previous,
        [
            {
                "id": "kr-a",
                "title": "Visitors",
                "measurable": True,
                "current": 256,
                "source": "ga4",
                "signed_off_at": "2026-12-16T12:00:00+00:00",
                "progress_history": previous[0]["progress_history"],
            }
        ],
    )
    assert len(signed[0]["progress_history"]) == 2
    assert signed[0]["progress_history"][-1]["value"] == 256.0
    assert signed[0]["progress_history"][-1]["source"] == "manual"

    title_only = merge_key_results_progress(
        signed,
        [
            {
                "id": "kr-a",
                "title": "Website visitors",
                "measurable": True,
                "current": 256,
                "source": "ga4",
                "signed_off_at": "2026-12-16T12:00:00+00:00",
                "progress_history": signed[0]["progress_history"],
            }
        ],
    )
    assert len(title_only[0]["progress_history"]) == 2


def test_merge_no_double_append_when_engine_already_recorded():
    previous = [
        {
            "id": "kr-a",
            "title": "Visitors",
            "measurable": True,
            "current": 116,
            "progress_history": [],
        }
    ]
    incoming = [
        {
            "id": "kr-a",
            "title": "Visitors",
            "measurable": True,
            "current": 256,
            "updated_at": "2026-12-16T10:00:00+00:00",
            "source": "ga4",
            "progress_history": [
                {"at": "2026-12-16T10:00:00+00:00", "value": 256, "source": "ga4"},
            ],
        }
    ]
    merged = merge_key_results_progress(previous, incoming)
    assert len(merged[0]["progress_history"]) == 1
    assert merged[0]["progress_history"][0]["value"] == 256.0


def test_merge_current_only_without_updated_at_bump_appends(monkeypatch):
    monkeypatch.setattr(
        "bigas.okr.model._utcnow",
        lambda: datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc),
    )
    previous = [
        {
            "id": "kr-a",
            "measurable": True,
            "current": 116,
            "updated_at": "2026-12-09T10:00:00+00:00",
            "source": "ga4",
            "progress_history": [
                {"at": "2026-12-09T10:00:00+00:00", "value": 116, "source": "ga4"},
            ],
        }
    ]
    incoming = [
        {
            **previous[0],
            "current": 256,
        }
    ]
    merged = merge_key_results_progress(previous, incoming)
    hist = merged[0]["progress_history"]
    assert len(hist) == 2
    assert hist[-1] == {
        "at": "2026-12-16T15:00:00+00:00",
        "value": 256.0,
        "source": "ga4",
    }


def test_merge_same_stamp_different_value_still_appends():
    previous = [
        {
            "id": "kr-a",
            "measurable": True,
            "current": 116,
            "updated_at": "2026-12-09T10:00:00+00:00",
            "source": "ga4",
            "progress_history": [
                {"at": "2026-12-16T10:00:00+00:00", "value": 116, "source": "ga4"},
            ],
        }
    ]
    incoming = [
        {
            **previous[0],
            "current": 256,
            "updated_at": "2026-12-16T10:00:00+00:00",
        }
    ]
    merged = merge_key_results_progress(previous, incoming)
    hist = merged[0]["progress_history"]
    assert [point["value"] for point in hist] == [116.0, 256.0]
    assert hist[-1]["at"] == "2026-12-16T10:00:00+00:00"


def test_merge_at_cap_keeps_newer_stored_tail():
    def point(i):
        month = (i // 28) + 1
        day = (i % 28) + 1
        return {
            "at": f"2026-{month:02d}-{day:02d}T12:00:00+00:00",
            "value": float(i),
            "source": "ga4",
        }

    stored = [point(i) for i in range(1, KR_PROGRESS_HISTORY_CAP + 1)]
    stale = [point(i) for i in range(0, KR_PROGRESS_HISTORY_CAP)]
    previous = [
        {
            "id": "kr-a",
            "measurable": True,
            "current": float(KR_PROGRESS_HISTORY_CAP),
            "updated_at": stored[-1]["at"],
            "source": "ga4",
            "progress_history": stored,
        }
    ]
    incoming = [
        {
            "id": "kr-a",
            "measurable": True,
            "current": float(KR_PROGRESS_HISTORY_CAP),
            "updated_at": stored[-1]["at"],
            "source": "ga4",
            "progress_history": stale,
        }
    ]
    merged = merge_key_results_progress(previous, incoming)
    hist = merged[0]["progress_history"]
    assert len(hist) == KR_PROGRESS_HISTORY_CAP
    assert hist[0]["value"] == 1.0
    assert hist[-1]["value"] == float(KR_PROGRESS_HISTORY_CAP)


def test_merge_keeps_points_from_both_sides_when_tails_differ():
    previous = [
        {
            "id": "kr-a",
            "measurable": True,
            "current": 30,
            "updated_at": "2026-12-16T10:00:00+00:00",
            "source": "ga4",
            "progress_history": [
                {"at": "2026-12-09T10:00:00+00:00", "value": 10, "source": "ga4"},
                {"at": "2026-12-16T10:00:00+00:00", "value": 30, "source": "ga4"},
            ],
        }
    ]
    incoming = [
        {
            "id": "kr-a",
            "measurable": True,
            "current": 30,
            "updated_at": "2026-12-16T10:00:00+00:00",
            "source": "ga4",
            "progress_history": [
                {"at": "2026-12-09T10:00:00+00:00", "value": 10, "source": "ga4"},
                {"at": "2026-12-12T10:00:00+00:00", "value": 20, "source": "manual"},
            ],
        }
    ]
    merged = merge_key_results_progress(previous, incoming)
    assert [point["value"] for point in merged[0]["progress_history"]] == [10.0, 20.0, 30.0]


def test_normalize_and_append_reject_non_finite_values():
    stamp = "2026-12-16T10:00:00+00:00"
    assert normalize_progress_point({"at": stamp, "value": float("nan"), "source": "ga4"}) is None
    assert normalize_progress_point({"at": stamp, "value": float("inf"), "source": "ga4"}) is None
    assert (
        normalize_progress_point({"at": stamp, "value": float("-inf"), "source": "ga4"})
        is None
    )
    kr = {"source": "ga4", "progress_history": []}
    append_kr_progress(kr, float("nan"), at=stamp)
    append_kr_progress(kr, float("inf"), at=stamp)
    assert kr["progress_history"] == []


def test_update_ticket_key_results_records_sign_off_history():
    store = get_ticket_store()
    board = store.create_board("dev-user", name="OKR hist", project_key="BIG")
    ticket = store.create_ticket(
        board["board_id"],
        title="Grow traffic",
        issue_type="Objective",
        key_results=[
            {
                "id": "kr-visit01",
                "title": "Website visitors",
                "baseline": 0,
                "target": 1000,
                "current": 116,
                "source": "ga4",
                "measurable": True,
            }
        ],
    )
    updated = store.update_ticket(
        ticket["ticket_id"],
        key_results=[
            {
                "id": "kr-visit01",
                "title": "Website visitors",
                "baseline": 0,
                "target": 1000,
                "current": 256,
                "source": "ga4",
                "measurable": True,
                "signed_off_at": "2026-12-16T12:00:00+00:00",
                "signed_off_by": "owner@example.com",
            }
        ],
    )
    hist = updated["key_results"][0]["progress_history"]
    assert len(hist) == 1
    assert hist[0]["value"] == 256.0
    assert hist[0]["source"] == "manual"
    assert hist[0]["at"] == "2026-12-16T12:00:00+00:00"

    title_only = store.update_ticket(
        ticket["ticket_id"],
        key_results=[
            {
                **updated["key_results"][0],
                "title": "Website visitors (renamed)",
            }
        ],
    )
    assert len(title_only["key_results"][0]["progress_history"]) == 1
