"""Tests for the cockpit read model and /api/cockpit."""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")

from app import create_app
from bigas.cockpit import build_cockpit, reset_staging_live_cache_for_tests, staging_primary_prompt
from bigas.tickets import store as ticket_store_module
from bigas.tickets.release_store import reset_release_store_for_tests


@pytest.fixture(autouse=True)
def _stub_staging_live(monkeypatch):
    """Ship tests do not hit the live staging URL."""
    reset_staging_live_cache_for_tests()
    monkeypatch.setattr("bigas.cockpit.staging_stack_is_live", lambda key: False)

_JIRA_ENV_KEYS = (
    "JIRA_BASE_URL",
    "JIRA_EMAIL",
    "JIRA_API_TOKEN",
    "JIRA_PROJECT_KEY",
    "JIRA_PROJECT_KEYS",
    "USE_INTERNAL_BOARD",
)


BOARD = {"board_id": "b1", "project_key": "VFA", "name": "VC Field Assistant"}
PERSONAL = {"board_id": "p1", "project_key": None, "name": "Personal tasks"}


def _ticket(tid, status, **extra):
    return {
        "ticket_id": tid,
        "board_id": "b1",
        "key": f"VFA-{tid}",
        "title": f"Ticket {tid}",
        "status": status,
        "issue_type": "Task",
        "updated_at": extra.pop("updated_at", f"2026-11-0{tid}T10:00:00+00:00"),
        **extra,
    }


def test_manual_columns_become_needs_with_next_and_back_columns():
    payload = build_cockpit(
        boards=[BOARD, PERSONAL],
        tickets_by_board={
            "b1": [
                _ticket("1", "Description approval (manual)"),
                _ticket("2", "Design approval (manual)"),
                _ticket("3", "Final approval (manual)"),
                _ticket("4", "To Do"),
                _ticket("5", "Done"),
            ],
            "p1": [_ticket("9", "Review")],
        },
        threads=[],
    )
    by_key = {item["ticket"]["key"]: item for item in payload["needs"]}
    assert set(by_key) == {"VFA-1", "VFA-2"}
    assert by_key["VFA-1"]["approve_status"] == "Design and plan (AI)"
    assert by_key["VFA-1"]["send_back_status"] == "Research and describe (AI)"
    assert by_key["VFA-2"]["approve_status"] == "In Progress (AI)"
    # Oldest waiting card first.
    assert [i["ticket"]["key"] for i in payload["needs"]] == ["VFA-1", "VFA-2"]
    assert payload["counts"]["needs"] == 2
    # Final approval is shipped work: listed apart, not as something blocking.
    assert [i["ticket"]["key"] for i in payload["signoff"]] == ["VFA-3"]
    assert payload["signoff"][0]["approve_status"] == "Done"
    assert payload["counts"]["signoff"] == 1


def test_ai_columns_become_working_and_epics_are_skipped():
    payload = build_cockpit(
        boards=[BOARD],
        tickets_by_board={
            "b1": [
                _ticket("1", "Research and describe (AI)"),
                _ticket("2", "In Progress (AI)", review={"pr_url": "https://github.com/x/y/pull/7"}),
                _ticket("3", "Design approval (manual)", issue_type="Epic"),
            ]
        },
        threads=[],
        now=datetime(2026, 11, 2, 9, tzinfo=timezone.utc),
    )
    stages = {i["ticket"]["key"]: i["stage"] for i in payload["working"]}
    assert stages == {"VFA-1": "Researching", "VFA-2": "Implementing"}
    pr = next(i for i in payload["working"] if i["ticket"]["key"] == "VFA-2")
    assert pr["ticket"]["pr_url"] == "https://github.com/x/y/pull/7"
    assert payload["needs"] == []


def test_devops_thread_state_feeds_needs_working_and_ship():
    threads = [
        {
            "thread_id": "t1",
            "agent_id": "devops",
            "updated_at": "2026-11-11T12:00:00+00:00",
            "pending_deploy": {
                "kind": "prepare",
                "project_key": "VFA",
                "version": "0.2.4",
                "risk_level": "medium",
            },
        },
        {
            "thread_id": "t2",
            "agent_id": "devops",
            "pending_deploy_poll": {
                "kind": "gpw",
                "phase": "prepare_staging",
                "project_key": "GPW-PROD",
                "triggered": [{"html_url": "https://github.com/run/1"}],
                "started_at": "2026-11-11T12:05:00+00:00",
            },
        },
        {"thread_id": "t3", "agent_id": "chief", "pending_deploy": {"project_key": "BIG"}},
    ]
    payload = build_cockpit(
        boards=[BOARD],
        tickets_by_board={
            "b1": [
                _ticket("1", "Done", fix_version="0.2.4"),
                _ticket("2", "Final approval (manual)", fix_version="0.2.4"),
                _ticket("3", "In Progress (AI)", fix_version="0.2.4"),
            ]
        },
        threads=threads,
        projects=[{"key": "VFA", "name": "VC Field Assistant"}],
        command_groups=[
            {
                "key": "GPW-PROD",
                "name": "Green Promo Wear",
                "commands": [{"label": "Prepare staging", "prompt": "prepare staging GPW-PROD"}],
            }
        ],
        releases_by_project={
            "VFA": [
                {"name": "0.2.3", "released": True},
                {"name": "0.2.4", "is_default": True},
            ]
        },
        now=datetime(2026, 11, 11, 12, 30, tzinfo=timezone.utc),
    )
    deploy = payload["needs"][0]
    assert deploy["type"] == "deploy_confirm"
    assert deploy["thread_id"] == "t1"
    assert deploy["title"] == "Version 0.2.4"
    assert deploy["risk_level"] == "medium"
    assert all(i.get("project_key") != "BIG" for i in payload["needs"])

    pipeline = next(i for i in payload["working"] if i["type"] == "pipeline")
    assert pipeline["stage"] == "Building staging"
    assert pipeline["run_url"] == "https://github.com/run/1"

    ship = {row["key"]: row for row in payload["ship"]}
    assert ship["GPW-PROD"]["mode"] == "staging"
    assert ship["GPW-PROD"]["state"] == "running"
    assert ship["VFA"]["version"] == "0.2.4"
    assert ship["VFA"]["cut_count"] == 2
    assert ship["VFA"]["state"] == "waiting"
    assert ship["VFA"]["commands"][0]["prompt"] == "prepare deploy VFA 0.2.4"
    assert ship["VFA"]["deploy_ready"] is True
    assert ship["VFA"]["latest_deploy"]["version"] == "v0.2.3"
    # No undeployed commits → Final approval/Done stay under Sign-off, not Next deploy.
    assert ship["VFA"]["pending"] == []
    assert ship["VFA"]["pending_count"] == 0
    assert ship["GPW-PROD"]["deploy_ready"] is False
    assert ship["GPW-PROD"]["pending"] == []
    assert ship["GPW-PROD"]["pending_count"] == 0
    assert ship["GPW-PROD"]["primary_prompt"] == "prepare staging GPW-PROD"
    assert ship["GPW-PROD"]["staging_live"] is False


def test_staging_primary_prompt_switches_to_update_when_stack_is_live():
    commands = [
        {"label": "Prepare staging", "prompt": "prepare staging GPW-PROD"},
        {"label": "Update staging", "prompt": "update staging GPW-PROD"},
        {"label": "Teardown staging", "prompt": "teardown staging GPW-PROD"},
        {"label": "Prepare deploy", "prompt": "prepare deploy GPW-PROD"},
    ]
    assert staging_primary_prompt(commands, stack_live=False) == "prepare staging GPW-PROD"
    assert staging_primary_prompt(commands, stack_live=True) == "update staging GPW-PROD"


def test_ship_card_highlights_update_staging_when_stack_is_live():
    commands = [
        {"label": "Prepare staging", "prompt": "prepare staging GPW-PROD"},
        {"label": "Update staging", "prompt": "update staging GPW-PROD"},
        {"label": "Teardown staging", "prompt": "teardown staging GPW-PROD"},
        {"label": "Prepare deploy", "prompt": "prepare deploy GPW-PROD"},
    ]
    cold = build_cockpit(
        boards=[],
        tickets_by_board={},
        threads=[],
        command_groups=[{"key": "GPW-PROD", "name": "Green Promo Wear", "commands": commands}],
        staging_live_by_key={"GPW-PROD": False},
    )
    live = build_cockpit(
        boards=[],
        tickets_by_board={},
        threads=[],
        command_groups=[{"key": "GPW-PROD", "name": "Green Promo Wear", "commands": commands}],
        staging_live_by_key={"GPW-PROD": True},
    )
    cold_row = cold["ship"][0]
    live_row = live["ship"][0]
    assert cold_row["primary_prompt"] == "prepare staging GPW-PROD"
    assert cold_row["staging_live"] is False
    assert live_row["primary_prompt"] == "update staging GPW-PROD"
    assert live_row["staging_live"] is True


def test_build_cockpit_does_not_probe_staging_reachability(monkeypatch):
    def boom(key):
        raise AssertionError(key)

    monkeypatch.setattr("bigas.cockpit.staging_stack_is_live", boom)
    payload = build_cockpit(
        boards=[],
        tickets_by_board={},
        threads=[],
        command_groups=[
            {
                "key": "GPW-PROD",
                "name": "Green Promo Wear",
                "commands": [
                    {"label": "Prepare staging", "prompt": "prepare staging GPW-PROD"},
                    {"label": "Update staging", "prompt": "update staging GPW-PROD"},
                ],
            }
        ],
    )
    row = payload["ship"][0]
    assert row["staging_live"] is False
    assert row["primary_prompt"] == "prepare staging GPW-PROD"


_STAGING_COMMANDS = [
    {"label": "Prepare staging", "prompt": "prepare staging GPW-PROD"},
    {"label": "Update staging", "prompt": "update staging GPW-PROD"},
]


def _stub_gpw_cockpit(monkeypatch, *, probe):
    class _Service:
        def list_boards(self, user_id):
            return [{"board_id": "b1", "project_key": "GPW-PROD", "name": "GPW"}]

        def list_tickets(self, *args, **kwargs):
            return []

    monkeypatch.setattr("bigas.tickets.service.TicketService", lambda: _Service())
    monkeypatch.setattr(
        "bigas.chat.db.get_chat_store",
        lambda: type("Store", (), {"list_threads": lambda self, user_id: []})(),
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.list_shortcut_projects", lambda: [])
    monkeypatch.setattr(
        "bigas.plugins.gpw.list_gpw_command_shortcuts",
        lambda: [{"key": "GPW-PROD", "name": "Green Promo Wear", "commands": _STAGING_COMMANDS}],
    )
    monkeypatch.setattr("bigas.cockpit_freshness.lookup_deploy_freshness", lambda specs: {})
    monkeypatch.setattr("bigas.cockpit.staging_stack_is_live", probe)


def test_load_cockpit_highlights_update_from_a_prefetched_staging_check(monkeypatch):
    _stub_gpw_cockpit(monkeypatch, probe=lambda key: True)

    from bigas.cockpit import load_cockpit

    row = load_cockpit("user-1")["ship"][0]
    assert row["staging_live"] is True
    assert row["primary_prompt"] == "update staging GPW-PROD"


def test_load_cockpit_shell_does_not_probe_staging(monkeypatch):
    calls = []

    def probe(key):
        calls.append(key)
        return True

    _stub_gpw_cockpit(monkeypatch, probe=probe)

    from bigas.cockpit import load_cockpit

    row = load_cockpit("user-1", include_tickets=False, include_freshness=False)["ship"][0]
    assert calls == []
    assert row["staging_live"] is False
    assert row["primary_prompt"] == "prepare staging GPW-PROD"
    assert row["ahead"] is None
    assert row["pending"] == []


def test_lookup_staging_live_does_not_wait_out_a_hung_probe(monkeypatch):
    from bigas.cockpit import lookup_staging_live

    reset_staging_live_cache_for_tests()
    monkeypatch.setattr("bigas.cockpit._STAGING_LIVE_WAIT_SEC", 1.0)
    started = threading.Event()
    release = threading.Event()

    def probe(key):
        started.set()
        release.wait(20)
        return True

    monkeypatch.setattr("bigas.cockpit.staging_stack_is_live", probe)
    try:
        t0 = time.monotonic()
        out = lookup_staging_live(["GPW-PROD"])
        elapsed = time.monotonic() - t0
    finally:
        release.set()
    assert elapsed < 4, elapsed
    assert started.is_set()
    assert out == {"GPW-PROD": False}
    # The abandoned check must not be started again while the negative cache is fresh.
    assert lookup_staging_live(["gpw-prod"]) == {"GPW-PROD": False}
    reset_staging_live_cache_for_tests()


def test_ship_card_lists_merged_tickets_from_undeployed_commits():
    payload = build_cockpit(
        boards=[
            BOARD,
            {"board_id": "b2", "project_key": "BIG", "name": "Bigas"},
            {"board_id": "b3", "project_key": "AURA", "name": "AuraLearn"},
        ],
        tickets_by_board={
            "b1": [
                _ticket(
                    "1",
                    "Done",
                    fix_version="0.2.4",
                    title="Already signed off",
                    url="https://board/VFA-1",
                ),
                _ticket(
                    "2",
                    "Final approval (manual)",
                    fix_version="0.2.4",
                    title="Merged, waiting for deploy",
                    url="https://board/VFA-2",
                ),
                _ticket(
                    "325",
                    "Final approval (manual)",
                    fix_version="0.2.4",
                    title="Wrongly still on this version",
                    url="https://board/VFA-325",
                ),
                _ticket("9", "To Do", fix_version="0.2.4", title="Still open"),
            ],
            "b2": [
                _ticket(
                    "4",
                    "Done",
                    fix_version="0.3.0",
                    title="Not what this deploy ships",
                    board_id="b2",
                    key="BIG-4",
                )
            ],
            "b3": [],
        },
        threads=[],
        projects=[
            {"key": "VFA", "name": "VC Field Assistant"},
            {"key": "BIG", "name": "Bigas"},
            {"key": "AURA", "name": "AuraLearn"},
        ],
        command_groups=[{"key": "GPW-PROD", "name": "Store", "commands": []}],
        releases_by_project={
            "VFA": [{"name": "0.2.4", "is_default": True}],
            "BIG": [{"name": "0.3.0", "is_default": True}],
            "AURA": [{"name": "0.5.0", "is_default": True}],
        },
        release_modes={"BIG": "development", "VFA": "production", "AURA": "production"},
        deploy_freshness={
            "VFA": {
                "ahead": True,
                "pending": [
                    {
                        "key": "",
                        "title": "Release 0.2.4: merge staging (VFA-2, VFA-9)",
                        "url": "https://github.com/commit/vfa-release",
                    },
                    {
                        "key": "",
                        "title": "VFA-2: Merged, waiting for deploy",
                        "url": "https://github.com/commit/vfa-2",
                    },
                ],
                "pending_count": 2,
            },
            "BIG": {
                "ahead": True,
                "pending": [
                    {
                        "key": "",
                        "title": "BIG-171: Do not wait on the review job",
                        "url": "https://github.com/commit/1",
                    }
                ],
                "pending_count": 1,
            },
            "AURA": {
                "ahead": True,
                "pending": [
                    {"key": "", "title": "Fix the lesson player", "url": "https://github.com/commit/2"}
                ],
                "pending_count": 1,
            },
            "GPW-PROD": {
                "ahead": True,
                "pending": [{"key": "", "title": "Update the storefront", "url": "https://github.com/commit/3"}],
                "pending_count": 3,
            },
        },
    )
    ship = {row["key"]: row for row in payload["ship"]}
    assert ship["VFA"]["cut_count"] == 3
    # Only keys present in undeployed commits — not VFA-1 / VFA-325 left on the version.
    assert ship["VFA"]["pending"] == [
        {"key": "VFA-2", "title": "Merged, waiting for deploy", "url": "https://board/VFA-2"},
        {
            "key": "VFA-9",
            "title": "Still open",
            "url": "https://github.com/commit/vfa-release",
        },
    ]
    assert ship["VFA"]["pending_count"] == 2
    assert ship["BIG"]["pending"] == [
        {
            "key": "BIG-171",
            "title": "Do not wait on the review job",
            "url": "https://github.com/commit/1",
        },
    ]
    assert ship["BIG"]["pending_count"] == 1
    assert ship["BIG"]["ahead"] is True
    assert ship["AURA"]["cut_count"] == 0
    assert ship["AURA"]["pending"][0]["title"] == "Fix the lesson player"
    assert ship["AURA"]["ahead"] is True
    assert ship["GPW-PROD"]["pending"][0]["title"] == "Update the storefront"
    assert ship["GPW-PROD"]["pending_count"] == 3
    assert ship["GPW-PROD"]["ahead"] is True
    assert ship["VFA"]["ahead"] is True


def test_pending_keeps_unticketed_commits_and_the_upstream_count():
    from bigas.cockpit import _pending_merged_not_deployed

    items, count = _pending_merged_not_deployed(
        project_key="VFA",
        fresh={
            "pending": [
                {
                    "key": "",
                    "title": "VFA-2: Merged, waiting for deploy",
                    "url": "https://github.com/commit/vfa-2",
                },
                {
                    "key": "",
                    "title": "chore: bump the lockfile",
                    "url": "https://github.com/commit/chore",
                },
                {
                    "key": "",
                    "title": "VFA-2: same ticket again",
                    "url": "https://github.com/commit/vfa-2-again",
                },
                {
                    "key": "",
                    "title": "hotfix without a ticket",
                    "url": "https://github.com/commit/hotfix",
                },
            ],
            "pending_count": 28,
        },
        tickets=[
            "not-a-ticket",
            {
                "key": "VFA-2",
                "title": "VFA-2: Merged, waiting for deploy",
                "url": "https://board/VFA-2",
            },
        ],
    )
    assert items == [
        {"key": "VFA-2", "title": "Merged, waiting for deploy", "url": "https://board/VFA-2"},
        {
            "key": "",
            "title": "chore: bump the lockfile",
            "url": "https://github.com/commit/chore",
        },
        {
            "key": "",
            "title": "hotfix without a ticket",
            "url": "https://github.com/commit/hotfix",
        },
    ]
    assert count == 28

    expanded, expanded_count = _pending_merged_not_deployed(
        project_key="VFA",
        fresh={
            "pending": [
                {
                    "key": "",
                    "title": "Release 0.2.4 (VFA-2, VFA-9)",
                    "url": "https://github.com/commit/release",
                }
            ],
            "pending_count": 1,
        },
        tickets=[],
    )
    assert expanded == [
        {
            "key": "VFA-2",
            "title": "Release 0.2.4 (VFA-2, VFA-9)",
            "url": "https://github.com/commit/release",
        },
        {
            "key": "VFA-9",
            "title": "Release 0.2.4 (VFA-2, VFA-9)",
            "url": "https://github.com/commit/release",
        },
    ]
    assert expanded_count == 2


def test_pending_orphan_ticket_key_keeps_commit_link_and_subject():
    """Mistyped / missing board keys must still link to the GitHub commit."""
    from bigas.cockpit import _pending_merged_not_deployed

    items, count = _pending_merged_not_deployed(
        project_key="VFA",
        fresh={
            "pending": [
                {
                    "key": "",
                    "title": "VFA-424: Strengthen versioned production guidance",
                    "url": "https://github.com/mckort/vcfieldassistant/commit/abc",
                }
            ],
            "pending_count": 1,
        },
        tickets=[],
    )
    assert items == [
        {
            "key": "VFA-424",
            "title": "Strengthen versioned production guidance",
            "url": "https://github.com/mckort/vcfieldassistant/commit/abc",
        }
    ]
    assert count == 1


def test_pending_lists_each_distinct_ticket_once_and_keeps_commit_count():
    """Same-key commits collapse to one row; count still reports commits ahead."""
    from bigas.cockpit import _pending_merged_not_deployed

    items, count = _pending_merged_not_deployed(
        project_key="VFA",
        fresh={
            "pending": [
                {"key": "", "title": "VFA-337: Deal memo thought", "url": "https://c/1"},
                {"key": "", "title": "VFA-337: follow-up", "url": "https://c/2"},
                {"key": "", "title": "VFA-340: Cap table fix", "url": "https://c/3"},
            ],
            "pending_count": 3,
        },
        tickets=[
            {"key": "VFA-337", "title": "Deal memo thought", "url": "/board?ticket=VFA-337"},
            {"key": "VFA-340", "title": "Cap table fix", "url": "/board?ticket=VFA-340"},
        ],
    )
    assert [item["key"] for item in items] == ["VFA-337", "VFA-340"]
    assert count == 3


def test_pending_from_compare_skips_blank_subjects_and_keeps_the_full_count():
    from bigas.cockpit_freshness import pending_from_compare

    out = pending_from_compare(
        {
            "ahead_by": 5,
            "total_commits": 4,
            "commits": [
                {"sha": "1", "commit": {"message": "   "}},
                {"sha": "2", "html_url": "https://github.com/c/2", "commit": {"message": "kept"}},
            ],
        }
    )
    assert out["items"] == [{"key": "", "title": "kept", "url": "https://github.com/c/2"}]
    assert out["count"] == 5
    assert pending_from_compare({"ahead_by": 0, "commits": []}) == {"items": [], "count": 0}


def test_pending_from_compare_skips_conflict_notes_on_merge_commits():
    from bigas.cockpit_freshness import pending_from_compare

    out = pending_from_compare(
        {
            "ahead_by": 2,
            "commits": [
                {
                    "sha": "1",
                    "html_url": "https://github.com/c/1",
                    "commit": {
                        "message": "Merge branch 'main' into feature\n\n# Conflicts:\n#\tbigas/cockpit.py\n"
                    },
                },
                {
                    "sha": "2",
                    "html_url": "https://github.com/c/2",
                    "commit": {
                        "message": (
                            "Merge branch 'main' into feature\n\n"
                            "Ship the cockpit card\n\n"
                            "# Conflicts:\n"
                            "#\tbigas/cockpit.py\n"
                        )
                    },
                },
            ],
        }
    )
    assert [item["title"] for item in out["items"]] == [
        "Ship the cockpit card",
        "Merge branch 'main' into feature",
    ]


def test_deploy_project_keys_are_normalized_to_uppercase():
    payload = build_cockpit(
        boards=[BOARD],
        tickets_by_board={"b1": []},
        threads=[
            {
                "thread_id": "t1",
                "agent_id": "devops",
                "pending_deploy": {"project_key": "gpw-prod", "version": "1.0"},
            },
            {
                "thread_id": "t2",
                "agent_id": "devops",
                "pending_deploy_poll": {"project_key": "vfa", "phase": "backup"},
            },
            {
                "thread_id": "t3",
                "agent_id": "devops",
                "pending_prepare_poll": {"project_key": "Big", "phase": "autofix", "version": "0.1"},
            },
        ],
        command_groups=[{"key": "gpw-prod", "name": "GPW", "commands": []}],
    )
    keys = [item["project_key"] for item in payload["needs"] + payload["working"]]
    assert keys == ["GPW-PROD", "VFA", "BIG"]
    ship = {row["key"]: row for row in payload["ship"]}
    assert ship["GPW-PROD"]["state"] == "waiting"


def test_load_cockpit_degrades_when_board_list_fails(monkeypatch):
    class _Service:
        def list_boards(self, user_id):
            raise RuntimeError("jira down")

        def list_tickets(self, *args, **kwargs):
            raise AssertionError("tickets should not be listed")

    monkeypatch.setattr("bigas.tickets.service.TicketService", lambda: _Service())
    monkeypatch.setattr(
        "bigas.chat.db.get_chat_store",
        lambda: type("Store", (), {"list_threads": lambda self, user_id: []})(),
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.list_shortcut_projects", lambda: [])
    monkeypatch.setattr("bigas.plugins.gpw.list_gpw_command_shortcuts", lambda: [])

    from bigas.cockpit import load_cockpit

    payload = load_cockpit("user-1")
    assert payload["needs"] == []
    assert payload["working"] == []
    assert payload["ship"] == []
    assert payload["counts"] == {"needs": 0, "working": 0, "stuck": 0, "signoff": 0}


def test_load_cockpit_keeps_later_release_modes_when_one_fails(monkeypatch):
    class _Service:
        def list_boards(self, user_id):
            return [
                {"board_id": "b1", "project_key": "ACME", "name": "Acme"},
                {"board_id": "b2", "project_key": "VFA", "name": "VFA"},
            ]

        def list_tickets(self, *args, **kwargs):
            return []

    monkeypatch.setattr("bigas.tickets.service.TicketService", lambda: _Service())
    monkeypatch.setattr(
        "bigas.chat.db.get_chat_store",
        lambda: type("Store", (), {"list_threads": lambda self, user_id: []})(),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.list_shortcut_projects",
        lambda: [{"key": "ACME", "name": "Acme"}, {"key": "VFA", "name": "VFA"}],
    )
    monkeypatch.setattr("bigas.plugins.gpw.list_gpw_command_shortcuts", lambda: [])

    def release_state(key):
        if key == "ACME":
            raise RuntimeError("jira config")
        return {"mode": "development"}

    monkeypatch.setattr("bigas.go_live.release_state", release_state)
    monkeypatch.setattr("bigas.cockpit_freshness.lookup_deploy_freshness", lambda specs: {})

    from bigas.cockpit import load_cockpit

    modes = {row["key"]: row["release_mode"] for row in load_cockpit("user-1")["ship"]}
    assert modes["ACME"] == "production"
    assert modes["VFA"] == "development"


@pytest.fixture
def client(monkeypatch):
    for key in _JIRA_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    ticket_store_module._store = None
    reset_release_store_for_tests()
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c
    ticket_store_module._store = None
    reset_release_store_for_tests()


def _auth():
    return {"Authorization": "Bearer test-dev-token", "Content-Type": "application/json"}


def test_cockpit_api_lists_cards_waiting_for_approval(client):
    assert client.get("/api/cockpit").status_code == 401

    boards = client.get("/api/boards", headers=_auth()).get_json()["boards"]
    project_board = next(b for b in boards if b.get("project_key"))
    created = client.post(
        f"/api/boards/{project_board['board_id']}/tickets",
        headers=_auth(),
        data=json.dumps({"title": "Share link", "status": "Description approval (manual)"}),
    )
    assert created.status_code == 201

    resp = client.get("/api/cockpit", headers=_auth())
    assert resp.status_code == 200
    body = resp.get_json()
    titles = [i["ticket"]["title"] for i in body["needs"] if i["type"] == "ticket"]
    assert "Share link" in titles
    assert set(body) >= {"needs", "working", "ship", "counts"}
    assert body.get("storage_backend") == "memory"


def test_cockpit_shell_skips_the_board_scan(client, monkeypatch):
    calls = {"tickets": 0, "freshness": 0}

    from bigas.tickets.service import TicketService

    original = TicketService.list_tickets

    def counting(self, *args, **kwargs):
        calls["tickets"] += 1
        return original(self, *args, **kwargs)

    def counting_fresh(specs):
        calls["freshness"] += 1
        return {}

    monkeypatch.setattr(TicketService, "list_tickets", counting)
    monkeypatch.setattr("bigas.cockpit_freshness.lookup_deploy_freshness", counting_fresh)

    resp = client.get("/api/cockpit?part=shell", headers=_auth())
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["partial"] is True
    assert body["needs"] is None
    assert body["signoff"] is None
    assert body["counts"]["needs"] is None
    assert body["week"]["shipped"] is None
    assert body["week"]["cards"] is None
    assert isinstance(body["week"]["releases"], list)
    assert isinstance(body["ship"], list)
    assert calls == {"tickets": 0, "freshness": 0}

    unknown = client.get("/api/cockpit?part=nope", headers=_auth())
    assert unknown.status_code == 400

    full = client.get("/api/cockpit?part=needs", headers=_auth())
    assert full.status_code == 200
    loaded = full.get_json()
    assert loaded["partial"] is False
    assert isinstance(loaded["needs"], list)
    assert isinstance(loaded["week"]["cards"], list)
    assert calls["tickets"] >= 1
    assert calls["freshness"] == 0


def test_cockpit_needs_skips_git_freshness(client, monkeypatch):
    calls = {"freshness": 0}

    def counting_fresh(specs):
        calls["freshness"] += 1
        return {}

    monkeypatch.setattr("bigas.cockpit_freshness.lookup_deploy_freshness", counting_fresh)

    resp = client.get("/api/cockpit?part=needs", headers=_auth())
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["partial"] is False
    assert isinstance(body["needs"], list)
    for row in body["ship"]:
        assert row.get("ahead") is None
    assert calls["freshness"] == 0


def test_cockpit_freshness_runs_git_without_board_scan(client, monkeypatch):
    calls = {"tickets": 0, "freshness": 0}

    from bigas.tickets.service import TicketService

    original = TicketService.list_tickets

    def counting(self, *args, **kwargs):
        calls["tickets"] += 1
        return original(self, *args, **kwargs)

    def counting_fresh(specs):
        calls["freshness"] += 1
        out = {}
        for spec in specs:
            key = (spec.get("key") or "").upper()
            if not key:
                continue
            out[key] = {
                "ahead": True,
                "latest": None,
                "pending": [{"key": "", "title": f"{key}-1: Fast path", "url": ""}],
                "pending_count": 1,
            }
        return out

    monkeypatch.setattr(TicketService, "list_tickets", counting)
    monkeypatch.setattr("bigas.cockpit_freshness.lookup_deploy_freshness", counting_fresh)

    resp = client.get("/api/cockpit?part=freshness", headers=_auth())
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["needs"] is None
    assert calls["tickets"] == 0
    assert calls["freshness"] == 1
    assert isinstance(body["ship"], list)
    ahead_rows = [row for row in body["ship"] if row.get("ahead") is True]
    assert ahead_rows
    assert ahead_rows[0]["pending_count"] >= 1


def test_cockpit_spa_route_is_served(client, monkeypatch):
    monkeypatch.setitem(client.application.config, "BIGAS_ACCESS_MODE", "restricted")
    monkeypatch.setitem(client.application.config, "BIGAS_ACCESS_KEYS", {"secret-key"})
    monkeypatch.setitem(client.application.config, "BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key")
    assert client.get("/cockpit").status_code != 403
    assert client.get("/chat").status_code != 403
    assert client.get("/api/cockpit", headers=_auth()).status_code == 200


def test_sign_off_closes_final_approval_cards_with_one_note(client, monkeypatch):
    import bigas.chat.activity as activity

    notes = []
    monkeypatch.setattr(activity, "post_to_agent_thread", lambda agent, text, **kw: notes.append((agent, text)))
    monkeypatch.setattr(activity, "mirror_to_activity_feed", lambda *a, **kw: None)

    boards = client.get("/api/boards", headers=_auth()).get_json()["boards"]
    board = next(b for b in boards if b.get("project_key"))
    ids = []
    for title, status in (
        ("Shipped A", "Final approval (manual)"),
        ("Shipped B", "Final approval (manual)"),
        ("Still planning", "Design approval (manual)"),
    ):
        resp = client.post(
            f"/api/boards/{board['board_id']}/tickets",
            headers=_auth(),
            data=json.dumps({"title": title, "status": status}),
        )
        ids.append(resp.get_json()["ticket"]["ticket_id"])

    body = client.get("/api/cockpit", headers=_auth()).get_json()
    assert body["counts"]["signoff"] == 2
    assert all(i["ticket"]["title"] != "Shipped A" for i in body["needs"])

    resp = client.post("/api/cockpit/sign-off", headers=_auth(), data=json.dumps({"ticket_ids": ids}))
    assert resp.status_code == 200
    result = resp.get_json()
    assert len(result["closed"]) == 2
    assert [s["reason"] for s in result["skipped"]] == ["in Design approval (manual)"]

    for ticket_id in ids[:2]:
        ticket = client.get(f"/api/tickets/{ticket_id}", headers=_auth()).get_json()["ticket"]
        assert ticket["status"] == "Done"
    # One summary note for the batch, none per card.
    product_notes = [text for agent, text in notes if agent == "product"]
    assert len(product_notes) == 1
    assert "Marked 2 shipped cards done" in product_notes[0]
    assert client.get("/api/cockpit", headers=_auth()).get_json()["counts"]["signoff"] == 0


def test_sign_off_validates_input(client):
    for payload in ({}, {"ticket_ids": []}, {"ticket_ids": "abc"}, {"ticket_ids": [1]}):
        resp = client.post("/api/cockpit/sign-off", headers=_auth(), data=json.dumps(payload))
        assert resp.status_code == 400
    assert client.post("/api/cockpit/sign-off", data=json.dumps({"ticket_ids": ["x"]})).status_code == 401


def test_old_ai_cards_and_pipelines_are_stuck_not_working():
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    recent = (now - timedelta(hours=2)).isoformat()
    old = (now - timedelta(days=52)).isoformat()
    payload = build_cockpit(
        boards=[BOARD],
        tickets_by_board={
            "b1": [
                _ticket("1", "In Progress (AI)", updated_at=recent),
                _ticket("2", "Design and plan (AI)", updated_at=old),
            ]
        },
        threads=[
            {
                "thread_id": "t9",
                "agent_id": "devops",
                "pending_prepare_poll": {"project_key": "VFA", "phase": "autofix", "started_at": (now - timedelta(hours=8)).isoformat()},
            }
        ],
        now=now,
    )
    assert [i["ticket"]["key"] for i in payload["working"]] == ["VFA-1"]
    stuck = {i.get("ticket", {}).get("key") or i["project_key"]: i for i in payload["stuck"]}
    assert set(stuck) == {"VFA-2", "VFA"}
    assert all(i["stuck"] for i in payload["stuck"])
    assert payload["counts"]["stuck"] == 2


def test_build_cockpit_treats_naive_now_as_utc():
    now = datetime(2026, 11, 11, 12)
    recent = datetime(2026, 11, 11, 10, tzinfo=timezone.utc).isoformat()
    old = datetime(2026, 11, 9, 11, tzinfo=timezone.utc).isoformat()
    payload = build_cockpit(
        boards=[BOARD],
        tickets_by_board={
            "b1": [
                _ticket("1", "In Progress (AI)", updated_at=recent),
                _ticket("2", "Design and plan (AI)", updated_at=old),
                _ticket("3", "Done", updated_at=recent),
            ]
        },
        threads=[],
        now=now,
    )
    assert [i["ticket"]["key"] for i in payload["working"]] == ["VFA-1"]
    assert [i["ticket"]["key"] for i in payload["stuck"]] == ["VFA-2"]
    assert payload["week"]["shipped"] == 1


def test_week_stats_count_recently_shipped_cards_and_releases():
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    payload = build_cockpit(
        boards=[BOARD],
        tickets_by_board={
            "b1": [
                _ticket("1", "Done", updated_at=(now - timedelta(days=1)).isoformat()),
                _ticket("2", "Final approval (manual)", updated_at=(now - timedelta(days=3)).isoformat()),
                _ticket("3", "Done", updated_at=(now - timedelta(days=30)).isoformat()),
                _ticket("4", "In Progress (AI)", updated_at=(now - timedelta(hours=1)).isoformat()),
                _ticket("5", "Done", issue_type="Epic", updated_at=(now - timedelta(days=1)).isoformat()),
            ]
        },
        threads=[],
        releases_by_project={
            "VFA": [
                {"name": "0.2.3", "released": True, "released_at": (now - timedelta(days=2)).isoformat()},
                {"name": "0.2.2", "released": True, "released_at": (now - timedelta(days=20)).isoformat()},
                {"name": "0.2.4"},
            ]
        },
        now=now,
    )
    released_at = (now - timedelta(days=2)).isoformat()
    assert payload["week"]["shipped"] == 2
    assert payload["week"]["shipped_by_project"] == {"VFA": 2}
    assert payload["week"]["releases"] == [
        {"project_key": "VFA", "name": "0.2.3", "released_at": released_at, "issues": []},
    ]
    assert [(card["key"], card["status"], card["title"]) for card in payload["week"]["cards"]] == [
        ("VFA-1", "Done", "Ticket 1"),
        ("VFA-2", "Final approval (manual)", "Ticket 2"),
    ]


def test_week_release_lists_cards_tagged_with_that_version():
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    released_at = (now - timedelta(days=1)).isoformat()
    payload = build_cockpit(
        boards=[BOARD],
        tickets_by_board={
            "b1": [
                _ticket("12", "Done", fix_version="0.115.0", title="Open the release"),
                _ticket("4", "In Progress (AI)", fix_version="v0.115.0", title="Still open"),
                _ticket("9", "Done", fix_version="0.115.0", issue_type="Epic", title="The epic"),
                _ticket("3", "Done", fix_version="0.114.0", title="Previous cut"),
                _ticket("8", "Done", title="No version"),
            ]
        },
        threads=[],
        releases_by_project={
            "VFA": [
                {"name": "0.115.0", "released": True, "released_at": released_at},
            ]
        },
        now=now,
    )
    release = payload["week"]["releases"][0]
    assert [(card["key"], card["title"], card["status"]) for card in release["issues"]] == [
        ("VFA-12", "Open the release", "Done"),
        ("VFA-4", "Still open", "In Progress (AI)"),
    ]


def test_week_release_counts_a_card_once_when_it_sits_on_two_boards():
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    released_at = (now - timedelta(days=1)).isoformat()
    shared = _ticket("12", "Done", fix_version="0.115.0", title="Open the release")
    payload = build_cockpit(
        boards=[
            {**BOARD, "name": "Scrum"},
            {**BOARD, "board_id": "b2", "name": "Kanban"},
        ],
        tickets_by_board={
            "b1": [
                shared,
                _ticket("4", "In Progress (AI)", fix_version="0.115.0", title="Only scrum"),
            ],
            "b2": [
                dict(shared),
                _ticket("7", "Done", fix_version="0.115.0", title="Only kanban"),
            ],
        },
        threads=[],
        releases_by_project={
            "VFA": [
                {"name": "0.115.0", "released": True, "released_at": released_at},
            ]
        },
        now=now,
    )
    release = payload["week"]["releases"][0]
    assert [(card["key"], card["title"]) for card in release["issues"]] == [
        ("VFA-12", "Open the release"),
        ("VFA-7", "Only kanban"),
        ("VFA-4", "Only scrum"),
    ]


def test_week_shell_leaves_release_cards_unloaded():
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    payload = build_cockpit(
        boards=[BOARD],
        tickets_by_board={
            "b1": [_ticket("1", "Done", fix_version="0.115.0")],
        },
        threads=[],
        releases_by_project={
            "VFA": [
                {"name": "0.115.0", "released": True, "released_at": (now - timedelta(days=1)).isoformat()},
            ]
        },
        now=now,
        tickets_loaded=False,
    )
    assert payload["partial"] is True
    assert payload["week"]["cards"] is None
    assert payload["week"]["releases"][0]["issues"] is None
    assert payload["week"]["releases"][0]["name"] == "0.115.0"


def test_ship_rows_carry_their_step():
    payload = build_cockpit(
        boards=[BOARD],
        tickets_by_board={"b1": []},
        threads=[
            {"thread_id": "t1", "agent_id": "devops", "pending_prepare_poll": {"project_key": "VFA", "phase": "wait_merge"}},
        ],
        projects=[{"key": "VFA", "name": "VC Field Assistant"}],
        releases_by_project={"VFA": [{"name": "0.2.4", "is_default": True}]},
        now=datetime(2026, 11, 11, tzinfo=timezone.utc),
    )
    assert payload["ship_steps"] == ["Review", "Build", "Confirm", "Deploy", "Done"]
    assert payload["ship"][0]["step"] == 1


def test_preparing_prepare_poll_shows_on_ship_and_ai_working():
    payload = build_cockpit(
        boards=[BOARD],
        tickets_by_board={"b1": []},
        threads=[
            {
                "thread_id": "t-prep",
                "agent_id": "devops",
                "pending_prepare_poll": {
                    "project_key": "AURA",
                    "phase": "preparing",
                    "version": "0.7.0",
                },
            },
        ],
        projects=[{"key": "AURA", "name": "AuraLearn"}],
        releases_by_project={"AURA": [{"name": "0.7.0", "is_default": True}]},
        now=datetime(2026, 11, 22, tzinfo=timezone.utc),
    )
    ship = {row["key"]: row for row in payload["ship"]}
    assert ship["AURA"]["state"] == "running"
    assert ship["AURA"]["detail"] == "Preparing the release"
    assert ship["AURA"]["step"] == 0
    assert ship["AURA"]["thread_id"] == "t-prep"
    assert ship["AURA"]["repo"] == "mckort/auralearn"
    assert ship["AURA"]["repo_url"] == "https://github.com/mckort/auralearn"
    working = [item for item in payload["working"] if item.get("type") == "pipeline"]
    assert working and working[0]["project_key"] == "AURA"
    assert working[0]["stage"] == "Preparing the release"


def test_ship_card_prepare_pre_check_is_confirm_step():
    payload = build_cockpit(
        boards=[BOARD],
        tickets_by_board={"b1": []},
        threads=[
            {
                "thread_id": "t-precheck",
                "agent_id": "devops",
                "pending_prepare_poll": {
                    "project_key": "VFA",
                    "phase": "pre_check",
                    "version": "0.153.0",
                },
            },
        ],
        projects=[{"key": "VFA", "name": "VC Field Assistant"}],
        releases_by_project={"VFA": [{"name": "0.153.0", "is_default": True}]},
        now=datetime(2026, 12, 10, tzinfo=timezone.utc),
    )
    ship = {row["key"]: row for row in payload["ship"]}
    assert ship["VFA"]["state"] == "running"
    assert ship["VFA"]["detail"] == "Running the production pre-check"
    assert ship["VFA"]["step"] == 2  # Confirm


def test_ship_card_exposes_repo_and_prepare_review_fix_links():
    payload = build_cockpit(
        boards=[BOARD],
        tickets_by_board={"b1": []},
        threads=[
            {
                "thread_id": "t-fix",
                "agent_id": "devops",
                "pending_prepare_poll": {
                    "project_key": "MYL",
                    "phase": "autofix",
                    "version": "0.2.0",
                    "pr_url": "https://github.com/mckort/mylifesdeed/pull/12",
                    "agent_id": "bc-ship",
                    "agent_url": "https://cursor.com/agents/bc-ship",
                },
            },
            {
                "thread_id": "t-run",
                "agent_id": "devops",
                "pending_deploy_poll": {
                    "kind": "gpw",
                    "phase": "prepare_staging",
                    "project_key": "GPW-PROD",
                    "triggered": [{"html_url": "https://github.com/Green-Promo-Wear-Global/GPW/actions/runs/9"}],
                    "started_at": "2026-11-22T12:05:00+00:00",
                },
            },
        ],
        projects=[{"key": "MYL", "name": "My Life's Deed"}],
        command_groups=[
            {
                "key": "GPW-PROD",
                "name": "Green Promo Wear",
                "commands": [{"label": "Prepare staging", "prompt": "prepare staging GPW-PROD"}],
            }
        ],
        releases_by_project={"MYL": [{"name": "0.2.0", "is_default": True}]},
        now=datetime(2026, 11, 22, tzinfo=timezone.utc),
    )
    ship = {row["key"]: row for row in payload["ship"]}
    assert ship["MYL"]["state"] == "running"
    assert ship["MYL"]["detail"] == "Autofix running"
    assert ship["MYL"]["repo"] == "mckort/mylifesdeed"
    assert ship["MYL"]["repo_url"] == "https://github.com/mckort/mylifesdeed"
    assert ship["MYL"]["pr_url"] == "https://github.com/mckort/mylifesdeed/pull/12"
    assert ship["MYL"]["agent_url"] == "https://cursor.com/agents/bc-ship"
    assert ship["GPW-PROD"]["state"] == "running"
    assert ship["GPW-PROD"]["repo"] == "Green-Promo-Wear-Global/GPW"
    assert ship["GPW-PROD"]["run_url"] == "https://github.com/Green-Promo-Wear-Global/GPW/actions/runs/9"
    assert ship["GPW-PROD"]["pr_url"] == ""
    working = {item["project_key"]: item for item in payload["working"] if item.get("type") == "pipeline"}
    assert working["MYL"]["pr_url"] == "https://github.com/mckort/mylifesdeed/pull/12"
    assert working["MYL"]["agent_url"] == "https://cursor.com/agents/bc-ship"
    assert working["GPW-PROD"]["run_url"] == "https://github.com/Green-Promo-Wear-Global/GPW/actions/runs/9"


def test_ship_card_reconstructs_agent_url_from_agent_id():
    payload = build_cockpit(
        boards=[],
        tickets_by_board={},
        threads=[
            {
                "thread_id": "t-legacy",
                "agent_id": "devops",
                "pending_prepare_poll": {
                    "project_key": "VFA",
                    "phase": "autofix",
                    "version": "0.3.0",
                    "pr_url": "https://github.com/mckort/vcfieldassistant/pull/99",
                    "agent_id": "bc-legacy",
                },
            },
        ],
        projects=[{"key": "VFA", "name": "VC Field Assistant"}],
        releases_by_project={"VFA": [{"name": "0.3.0", "is_default": True}]},
        now=datetime(2026, 11, 22, tzinfo=timezone.utc),
    )
    ship = payload["ship"][0]
    assert ship["agent_url"] == "https://cursor.com/agents/bc-legacy"
    assert ship["pr_url"] == "https://github.com/mckort/vcfieldassistant/pull/99"


def test_ship_card_post_confirm_deploy_poll_is_deploy_step_not_review():
    """After yes on prepare deploy, Actions poll must land on Deploy — not Review."""
    payload = build_cockpit(
        boards=[],
        tickets_by_board={},
        threads=[
            {
                "thread_id": "t-deploy",
                "agent_id": "devops",
                "pending_deploy_poll": {
                    "phase": "deploying",
                    "project_key": "MYL",
                    "triggered": [
                        {"html_url": "https://github.com/mckort/mylifesdeed/actions/runs/42"}
                    ],
                    "started_at": "2026-12-04T09:00:00+00:00",
                },
            },
        ],
        projects=[{"key": "MYL", "name": "My Life's Deed"}],
        releases_by_project={"MYL": [{"name": "0.3.0", "is_default": True}]},
        now=datetime(2026, 12, 4, 9, 20, tzinfo=timezone.utc),
    )
    ship = payload["ship"][0]
    assert ship["state"] == "running"
    assert ship["step"] == 3  # Deploy
    assert "Deploying" in ship["detail"]
    assert ship["run_url"] == "https://github.com/mckort/mylifesdeed/actions/runs/42"


def test_ship_card_legacy_deploy_poll_without_phase_still_counts_as_deploy():
    payload = build_cockpit(
        boards=[],
        tickets_by_board={},
        threads=[
            {
                "thread_id": "t-legacy-deploy",
                "agent_id": "devops",
                "pending_deploy_poll": {
                    "project_key": "MYL",
                    "triggered": [
                        {"html_url": "https://github.com/mckort/mylifesdeed/actions/runs/7"}
                    ],
                    "started_at": "2026-12-04T09:00:00+00:00",
                },
            },
        ],
        projects=[{"key": "MYL", "name": "My Life's Deed"}],
        releases_by_project={"MYL": [{"name": "0.3.0", "is_default": True}]},
        now=datetime(2026, 12, 4, 9, 20, tzinfo=timezone.utc),
    )
    ship = payload["ship"][0]
    assert ship["step"] == 3
    assert ship["detail"] == "Deploying — waiting for GitHub Actions"


def test_money_summary_cache_ttl_is_one_day():
    from bigas import cockpit_money

    assert cockpit_money.CACHE_SECONDS == 24 * 60 * 60


def test_money_summary_reports_each_source_and_caches(monkeypatch):
    from bigas import cockpit_money

    cockpit_money.reset_cache_for_tests()
    monkeypatch.setenv("ACCOUNTED_API_KEY", "k")
    monkeypatch.setenv("ACCOUNTED_CFO_COMPANIES", "Green Promo Wear:uuid-1\nScaleup Advisor:uuid-2")
    monkeypatch.setenv("BIGAS_USAGE_PROVIDERS", "cursor")
    calls = {"books": 0}

    def fake_books(company_id, *, api_key, today):
        calls["books"] += 1
        if company_id == "uuid-2":
            raise RuntimeError("401 from Accounted")
        return {
            "month_start": today.replace(day=1),
            "current": {
                "nettoomsattning": 50000,
                "net_result": 18400.4,
                "total_expenses": 31600,
                "expense_sections": [
                    {
                        "title": "External costs",
                        "subtotal": 20000,
                        "rows": [
                            {"account_number": "4531", "account_name": "Cloud", "amount": 12000},
                            {"account_number": "6570", "account_name": "Bank fees", "amount": 8000},
                        ],
                    }
                ],
            },
            "previous": {"nettoomsattning": 40000, "total_expenses": 28000, "net_result": 9000},
            "year": {"nettoomsattning": 90000, "total_expenses": 40000, "net_result": 50000},
            "cash_now": 120000,
            "receivables": 4000,
            "payables": 1500,
            "unbooked": 3,
            "inbox": 1,
        }

    monkeypatch.setattr("bigas.resources.cto.usage.accounted_books.fetch_company_books", fake_books)
    monkeypatch.setattr(
        "bigas.resources.cto.usage.service.fetch_ai_usage",
        lambda days=7: {"totals": {"est_cost_usd": 138.0, "by_provider": {"cursor": 100.0, "llm_logs": 38.0}}},
    )
    monkeypatch.setattr(
        "bigas.resources.cto.usage.service.enrich_with_prior_period",
        lambda report: {**report, "prior_period": {"totals": {"est_cost_usd": 100.0}}},
    )
    out = cockpit_money.money_summary()
    gpw, scaleup = out["books"]["companies"]
    assert gpw["label"] == "Green Promo Wear" and gpw["result"] == 18400.4 and gpw["unbooked"] == 3
    assert gpw["cost_lines"][0] == {"account": "4531", "name": "Cloud", "amount": 12000.0}
    assert gpw["receivables"] == 4000.0 and gpw["payables"] == 1500.0 and gpw["year_result"] == 50000.0
    assert "401" in scaleup["error"]
    assert out["ai"]["week"] == 138.0 and out["ai"]["change_pct"] == 38
    assert out["ai"]["top"][0] == {"name": "cursor", "amount": 100.0}
    assert out["ai"]["breakdown"]["providers"][0] == {"name": "cursor", "label": "Cursor", "amount": 100.0}
    assert out["ai"]["breakdown"]["providers"][1]["name"] == "llm_logs"

    cockpit_money.money_summary()
    assert calls["books"] == 2  # cached: no second fetch
    cockpit_money.money_summary(refresh=True)
    assert calls["books"] == 4
    cockpit_money.reset_cache_for_tests()


def test_money_summary_persisted_cache_survives_l1_cold_start(monkeypatch):
    from bigas import cockpit_money

    cockpit_money.reset_cache_for_tests()
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("ACCOUNTED_API_KEY", "k")
    monkeypatch.setenv("ACCOUNTED_CFO_COMPANIES", "Green Promo Wear:uuid-1")
    monkeypatch.setenv("BIGAS_USAGE_PROVIDERS", "cursor")
    calls = {"books": 0, "ai": 0}

    def fake_books(company_id, *, api_key, today):
        calls["books"] += 1
        return {
            "month_start": today.replace(day=1),
            "current": {"nettoomsattning": 10, "net_result": 2, "total_expenses": 8},
            "previous": {"nettoomsattning": 5, "total_expenses": 4, "net_result": 1},
            "cash_now": 100,
            "receivables": 0,
            "payables": 0,
            "unbooked": 0,
            "inbox": 0,
        }

    def fake_ai(days=7):
        calls["ai"] += 1
        return {"totals": {"est_cost_usd": 12.0, "by_provider": {"cursor": 12.0}}}

    monkeypatch.setattr("bigas.resources.cto.usage.accounted_books.fetch_company_books", fake_books)
    monkeypatch.setattr("bigas.resources.cto.usage.service.fetch_ai_usage", fake_ai)
    monkeypatch.setattr(
        "bigas.resources.cto.usage.service.enrich_with_prior_period",
        lambda report: {**report, "prior_period": {"totals": {"est_cost_usd": 10.0}}},
    )

    first = cockpit_money.money_summary()
    assert first["ai"]["week"] == 12.0
    assert calls["books"] == 1 and calls["ai"] == 1

    cockpit_money.clear_l1_for_tests()
    second = cockpit_money.money_summary()
    assert second["ai"]["week"] == 12.0
    assert second["fetched_at"] == first["fetched_at"]
    assert calls["books"] == 1 and calls["ai"] == 1  # served from L2, no re-fetch

    cockpit_money.money_summary(refresh=True)
    assert calls["books"] == 2 and calls["ai"] == 2
    cockpit_money.reset_cache_for_tests()


def test_money_summary_rebuilds_cache_missing_spend_dashboard_fields(monkeypatch):
    """Pre-BIG-271 snapshots lack projects/areas/series — do not serve them as-is."""
    import time

    from bigas import cockpit_money

    cockpit_money.reset_cache_for_tests()
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("BIGAS_USAGE_PROVIDERS", "cursor")
    monkeypatch.delenv("ACCOUNTED_CFO_COMPANIES", raising=False)
    calls = {"ai": 0}

    def fake_ai(days=7):
        calls["ai"] += 1
        return {
            "totals": {
                "est_cost_usd": 12.0,
                "by_provider": {"cursor": 12.0},
                "by_feature": {"cto_pr_review": 12.0},
                "by_project": {"BIG": 12.0},
            },
            "events": [
                {
                    "provider": "cursor",
                    "feature": "cto_pr_review",
                    "started_at": "2026-12-01T10:00:00Z",
                    "est_cost_usd": 12.0,
                    "cost_estimate": True,
                    "meta": {"app": "bigas"},
                }
            ],
        }

    monkeypatch.setattr("bigas.resources.cto.usage.service.fetch_ai_usage", fake_ai)
    monkeypatch.setattr(
        "bigas.resources.cto.usage.service.enrich_with_prior_period",
        lambda report: {**report, "prior_period": {"totals": {"est_cost_usd": 10.0}}},
    )

    stale = {
        "books": {"configured": False, "companies": []},
        "ai": {
            "configured": True,
            "week": 12.0,
            "breakdown": {
                "providers": [{"name": "cursor", "label": "Cursor", "amount": 12.0}],
                "features": [{"name": "cto_pr_review", "label": "PR review", "amount": 12.0}],
            },
        },
        "fetched_at": "2026-12-07T00:00:00+00:00",
    }
    cockpit_money.get_money_cache_store().save(at=time.time(), value=stale)

    out = cockpit_money.money_summary()
    assert calls["ai"] == 1
    assert out["ai"]["breakdown"]["projects"]
    assert out["ai"]["breakdown"]["areas"]
    assert out["ai"]["breakdown"]["series"]["days"]
    cockpit_money.reset_cache_for_tests()


def test_firestore_money_cache_save_converts_dates_and_load_roundtrips(monkeypatch):
    from datetime import date

    from bigas import cockpit_money

    stored: dict = {}

    class _Snap:
        def __init__(self, data):
            self.exists = data is not None
            self._data = data

        def to_dict(self):
            return self._data

    class _Doc:
        def get(self):
            return _Snap(stored.get("doc"))

        def set(self, payload):
            stored["doc"] = payload

    class _Col:
        def document(self, doc_id):
            stored["doc_id"] = doc_id
            return _Doc()

    class _Client:
        def __init__(self, project=None):
            stored["project"] = project

        def collection(self, name):
            stored["collection"] = name
            return _Col()

    monkeypatch.setattr("google.cloud.firestore.Client", _Client)
    store = cockpit_money.FirestoreMoneyCacheStore("demo-proj")
    day = date(2026, 12, 1)
    moment = datetime(2026, 12, 1, 15, 4, tzinfo=timezone.utc)
    value = {
        "books": {"companies": [{"month_start": day, "windows": (day,)}]},
        "fetched_at": moment,
    }
    store.save(at=123.5, value=value)

    assert stored["project"] == "demo-proj"
    assert stored["collection"] == "bigas_cockpit_money"
    assert stored["doc_id"] == "latest"
    saved = stored["doc"]["value"]
    assert saved["books"]["companies"][0]["month_start"] == "2026-12-01"
    assert saved["books"]["companies"][0]["windows"] == ["2026-12-01"]
    assert saved["fetched_at"] == "2026-12-01T15:04:00+00:00"
    assert value["books"]["companies"][0]["month_start"] is day

    loaded = store.load()
    assert loaded["at"] == 123.5
    assert loaded["value"]["books"]["companies"][0]["month_start"] == "2026-12-01"
    assert isinstance(loaded["updated_at"], str)

    stored["doc"] = None
    assert store.load() is None
    stored["doc"] = {"at": "nope", "value": []}
    assert store.load() is None


def test_money_cache_store_uses_cloud_run_project_and_reset_rereads_env(monkeypatch):
    from bigas import cockpit_money

    seen = {}

    class _Client:
        def __init__(self, project=None):
            seen["project"] = project

        def collection(self, name):
            seen["collection"] = name
            return object()

    monkeypatch.setattr("google.cloud.firestore.Client", _Client)
    for key in (
        "CHAT_STORAGE_MODE",
        "FIREBASE_PROJECT_ID",
        "GOOGLE_PROJECT_ID",
        "GOOGLE_CLOUD_PROJECT",
        "GCP_PROJECT",
    ):
        monkeypatch.delenv(key, raising=False)

    cockpit_money.reset_cache_for_tests()
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "run-proj")
    store = cockpit_money.get_money_cache_store()
    assert isinstance(store, cockpit_money.FirestoreMoneyCacheStore)
    assert seen["project"] == "run-proj"
    assert seen["collection"] == "bigas_cockpit_money"

    cockpit_money.reset_cache_for_tests()
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.setenv("GCP_PROJECT", "legacy-proj")
    store = cockpit_money.get_money_cache_store()
    assert isinstance(store, cockpit_money.FirestoreMoneyCacheStore)
    assert seen["project"] == "legacy-proj"

    cockpit_money.reset_cache_for_tests()
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    store = cockpit_money.get_money_cache_store()
    assert isinstance(store, cockpit_money.MemoryMoneyCacheStore)
    cockpit_money.reset_cache_for_tests()
    from bigas import cockpit_money

    cockpit_money.reset_cache_for_tests()
    monkeypatch.setenv("ACCOUNTED_API_KEY", "k")
    monkeypatch.setenv("ACCOUNTED_CFO_COMPANIES", "Empty Co:uuid-1\nString Month:uuid-2")
    monkeypatch.setenv("BIGAS_USAGE_PROVIDERS", "cursor")

    def fake_books(company_id, *, api_key, today):
        if company_id == "uuid-1":
            return None
        return {
            "month_start": "2026-11-01",
            "current": {"nettoomsattning": 10, "net_result": 2, "total_expenses": 8},
            "previous": {"total_expenses": 4, "net_result": 1},
            "cash_now": 3,
            "unbooked": 0,
            "inbox": 1,
        }

    monkeypatch.setattr("bigas.resources.cto.usage.accounted_books.fetch_company_books", fake_books)
    monkeypatch.setattr("bigas.resources.cto.usage.service.fetch_ai_usage", lambda days=7: {})
    monkeypatch.setattr(
        "bigas.resources.cto.usage.service.enrich_with_prior_period",
        lambda report: {
            "totals": {
                "est_cost_usd": 5,
                "by_provider": {"cursor": None, "llm_logs": "nope", "tavily": 3},
            },
            "errors": ["cursor blew up", {"provider": "llm_logs"}],
        },
    )
    out = cockpit_money.money_summary()
    empty, string_month = out["books"]["companies"]
    assert "empty" in empty["error"]
    assert string_month["month"] == "2026-11" and string_month["result"] == 2.0
    assert out["ai"]["week"] == 5.0
    assert out["ai"]["top"][0] == {"name": "tavily", "amount": 3.0}
    assert out["ai"]["breakdown"]["providers"] == [{"name": "tavily", "label": "Tavily", "amount": 3.0}]
    assert out["ai"]["breakdown"]["invoice"]["amount"] is None
    assert out["ai"]["breakdown"]["invoice"]["lines"] == []
    assert out["ai"]["breakdown"]["invoice"]["projects"] == []
    assert out["ai"]["breakdown"]["invoice"]["gcp_projects"] == []
    assert "shared_vm_monitored" in out["ai"]["breakdown"]["invoice"]
    assert out["ai"]["errors"] == ["cursor blew up", "llm_logs"]
    cockpit_money.reset_cache_for_tests()


def test_money_summary_keeps_cloud_invoice_out_of_the_list_price_breakdown(monkeypatch):
    from bigas import cockpit_money

    cockpit_money.reset_cache_for_tests()
    monkeypatch.setenv("BIGAS_USAGE_PROVIDERS", "cursor,gcp_billing")
    monkeypatch.delenv("ACCOUNTED_CFO_COMPANIES", raising=False)
    report = {
        "totals": {
            "est_cost_usd": 18,
            "invoice_cost_usd": 40,
            "by_provider": {"cursor": 18, "gcp_billing": 40},
            "by_feature": {"cto_pr_review": 18, "gcp.cloud_run": 40},
            "by_app": {"bigas": 58},
            "activity_by_feature": {"cto_pr_review": 3},
        },
        "top_prs": [{"pr_url": "https://github.com/mckort/bigas/pull/12", "est_cost_usd": 4.5}],
        "events": [
            {
                "provider": "cursor",
                "feature": "cto_pr_review",
                "est_cost_usd": 18,
                "cost_estimate": True,
                "meta": {
                    "app": "bigas",
                    "pr_url": "https://github.com/mckort/bigas/pull/12",
                    "model_tier": "judgment",
                },
            },
            {
                "provider": "gcp_billing",
                "feature": "gcp.cloud_run",
                "est_cost_usd": 40,
                "cost_estimate": False,
                "meta": {
                    "cost_kind": "invoice",
                    "gcp_sku": "Cloud Run",
                    "gcp_project": "bigas",
                    "gcp_service": "Cloud Run",
                    "app": "bigas",
                },
            },
        ],
    }
    monkeypatch.setattr("bigas.resources.cto.usage.service.fetch_ai_usage", lambda days=7: report)
    monkeypatch.setattr(
        "bigas.resources.cto.usage.service.enrich_with_prior_period",
        lambda item: {**item, "prior_period": {"totals": {"est_cost_usd": 20}}},
    )
    out = cockpit_money.money_summary()
    breakdown = out["ai"]["breakdown"]
    assert out["ai"]["week"] == 18.0
    assert breakdown["providers"] == [{"name": "cursor", "label": "Cursor", "amount": 18.0}]
    assert breakdown["features"] == [{"name": "cto_pr_review", "label": "PR review", "amount": 18.0, "calls": 3}]
    assert breakdown["apps"] == [{"name": "bigas", "label": "Bigas", "amount": 18.0}]
    assert breakdown["projects"][0]["name"] == "BIG"
    assert breakdown["projects"][0]["amount"] == 18.0
    assert breakdown["areas"] == [
        {"name": "Engineering (PR + autofix)", "label": "Engineering (PR + autofix)", "amount": 18.0}
    ]
    assert breakdown["model_tiers"] == [{"name": "judgment", "label": "Pro", "amount": 18.0}]
    assert breakdown["invoice"]["amount"] == 40.0
    assert breakdown["invoice"]["lines"] == [
        {"name": "Cloud Run", "label": "Cloud Run", "project": "bigas", "amount": 40.0}
    ]
    assert breakdown["pull_requests"] == [
        {"url": "https://github.com/mckort/bigas/pull/12", "amount": 4.5}
    ]
    # Events in this fixture omit started_at, so the time series stays empty.
    assert breakdown["series"] == {"days": []}
    agents = {row["id"]: row for row in out["ai"]["agents"]}
    assert agents["pr_review"]["cost_usd"] == 18.0
    assert agents["pr_review"]["calls"] == 3
    assert agents["pr_review"]["cost_per_call"] == 6.0
    assert agents["implement"]["cost_usd"] is None
    cockpit_money.reset_cache_for_tests()


def test_money_summary_builds_daily_series_for_spend_dashboard(monkeypatch):
    from bigas import cockpit_money

    cockpit_money.reset_cache_for_tests()
    monkeypatch.setenv("BIGAS_USAGE_PROVIDERS", "llm_logs,gcp_billing")
    monkeypatch.setenv("BIGAS_GCP_BILLING_PROJECTS", "")
    monkeypatch.delenv("ACCOUNTED_CFO_COMPANIES", raising=False)
    report = {
        "days": 7,
        "start": "2026-11-30T00:00:00+00:00",
        "end": "2026-12-07T00:00:00+00:00",
        "totals": {
            "est_cost_usd": 10.0,
            "invoice_cost_usd": 7.0,
            "by_provider": {"llm_logs": 10.0, "gcp_billing": 7.0},
            "by_feature": {"cto_pr_review": 6.0, "llm.living_analysis": 4.0},
            "by_app": {"bigas": 6.0, "vcfieldassistant": 4.0},
            "by_project": {"BIG": 6.0, "VFA": 4.0, "SHARED_VM": 3.0},
            "list_price_by_provider": {"llm_logs": 10.0},
            "list_price_by_feature": {"cto_pr_review": 6.0, "llm.living_analysis": 4.0},
            "list_price_by_app": {"bigas": 6.0, "vcfieldassistant": 4.0},
            "list_price_by_project": {"BIG": 6.0, "VFA": 4.0},
            "list_price_by_area": {
                "Engineering (PR + autofix)": 6.0,
                "Product analysis": 4.0,
            },
            "invoice_by_project": {"VFA": 4.0, "SHARED_VM": 3.0},
            "invoice_by_gcp_project": {
                "vcfieldassistant": 4.0,
                "multiple-websites-491407": 3.0,
            },
            "daily": [
                {
                    "date": "2026-12-01",
                    "list_price": 6.0,
                    "invoice": 0.0,
                    "by_project": {"BIG": 6.0},
                    "by_area": {"Engineering (PR + autofix)": 6.0},
                    "by_feature": {"cto_pr_review": 6.0},
                    "by_app": {"bigas": 6.0},
                    "invoice_by_project": {},
                },
                {
                    "date": "2026-12-02",
                    "list_price": 4.0,
                    "invoice": 7.0,
                    "by_project": {"VFA": 4.0},
                    "by_area": {"Product analysis": 4.0},
                    "by_feature": {"llm.living_analysis": 4.0},
                    "by_app": {"vcfieldassistant": 4.0},
                    "invoice_by_project": {"VFA": 4.0, "SHARED_VM": 3.0},
                },
            ],
            "activity_by_feature": {"cto_pr_review": 2, "llm.living_analysis": 1},
            "activity_by_project": {"BIG": 2, "VFA": 1, "SHARED_VM": 1},
        },
        "events": [
            {
                "provider": "gcp_billing",
                "feature": "gcp.gemini_invoice",
                "started_at": "2026-12-02T12:00:00Z",
                "est_cost_usd": 4.0,
                "cost_estimate": False,
                "meta": {
                    "cost_kind": "invoice",
                    "gcp_sku": "Gemini output",
                    "gcp_project": "vcfieldassistant",
                    "app": "vcfieldassistant",
                },
            },
            {
                "provider": "gcp_billing",
                "feature": "gcp.compute",
                "started_at": "2026-12-02T12:00:00Z",
                "est_cost_usd": 3.0,
                "cost_estimate": False,
                "meta": {
                    "cost_kind": "invoice",
                    "gcp_sku": "VM instance",
                    "gcp_project": "multiple-websites-491407",
                    "gcp_service": "Compute Engine",
                    "app": "bigas",
                },
            },
        ],
        "top_prs": [],
    }
    monkeypatch.setattr("bigas.resources.cto.usage.service.fetch_ai_usage", lambda days=7: report)
    monkeypatch.setattr(
        "bigas.resources.cto.usage.service.enrich_with_prior_period",
        lambda item: {**item, "prior_period": {"totals": {"est_cost_usd": 5}}},
    )
    out = cockpit_money.money_summary()
    ai = out["ai"]
    assert ai["days"] == 7
    assert ai["week"] == 10.0
    assert {row["name"]: row["amount"] for row in ai["breakdown"]["projects"]} == {"BIG": 6.0, "VFA": 4.0}
    assert {row["name"]: row["amount"] for row in ai["breakdown"]["areas"]} == {
        "Engineering (PR + autofix)": 6.0,
        "Product analysis": 4.0,
    }
    days = {row["date"]: row for row in ai["breakdown"]["series"]["days"]}
    assert days["2026-12-01"]["list_price"] == 6.0
    assert days["2026-12-01"]["invoice"] == 0.0
    assert days["2026-12-01"]["by_project"] == {"BIG": 6.0}
    assert days["2026-12-02"]["list_price"] == 4.0
    assert days["2026-12-02"]["invoice"] == 7.0
    assert days["2026-12-02"]["by_area"]["Product analysis"] == 4.0
    assert days["2026-12-02"]["invoice_by_project"] == {"VFA": 4.0, "SHARED_VM": 3.0}
    assert {row["name"]: row["amount"] for row in ai["breakdown"]["invoice"]["projects"]} == {
        "VFA": 4.0,
        "SHARED_VM": 3.0,
    }
    assert all("calls" not in row for row in ai["breakdown"]["invoice"]["projects"])
    assert ai["breakdown"]["invoice"]["shared_vm_monitored"] is True
    assert {row["name"]: row["amount"] for row in ai["breakdown"]["invoice"]["gcp_projects"]} == {
        "vcfieldassistant": 4.0,
        "multiple-websites-491407": 3.0,
    }
    assert ai["breakdown"]["invoice"]["projects"][0]["label"] in {
        "VFA",
        "VC Field Assistant",
        "Shared VM (multi-site)",
    }
    cockpit_money.reset_cache_for_tests()


def test_daily_series_adds_tail_spend_to_existing_other_feature():
    """A top-ranked feature named other must keep its cost when tails roll up."""
    from bigas import cockpit_money

    limit = cockpit_money._SERIES_FEATURE_LIMIT
    events = []
    for index in range(max(limit - 1, 0)):
        events.append(
            {
                "provider": "llm_logs",
                "feature": f"feat_{index}",
                "started_at": "2026-12-03T10:00:00Z",
                "est_cost_usd": 20 - index,
                "cost_estimate": True,
                "meta": {"app": "bigas"},
            }
        )
    events.extend(
        [
            {
                "provider": "llm_logs",
                "feature": "other",
                "started_at": "2026-12-03T10:00:00Z",
                "est_cost_usd": 5,
                "cost_estimate": True,
                "meta": {"app": "bigas"},
            },
            {
                "provider": "llm_logs",
                "feature": "tail_a",
                "started_at": "2026-12-03T10:00:00Z",
                "est_cost_usd": 1.5,
                "cost_estimate": True,
                "meta": {"app": "bigas"},
            },
            {
                "provider": "llm_logs",
                "feature": "tail_b",
                "started_at": "2026-12-03T10:00:00Z",
                "est_cost_usd": 0.5,
                "cost_estimate": True,
                "meta": {"app": "bigas"},
            },
        ]
    )
    day = cockpit_money._daily_series(events)["days"][0]
    assert day["by_feature"]["other"] == 7.0
    assert "tail_a" not in day["by_feature"]
    assert "tail_b" not in day["by_feature"]
    assert round(sum(day["by_feature"].values()), 2) == day["list_price"]


def test_invoice_project_rows_do_not_use_ai_call_counts():
    """Invoice board rows are cloud dollars, not llm_logs call counts."""
    from bigas.cockpit_money import _spend_breakdown

    out = _spend_breakdown(
        {
            "totals": {
                "list_price_by_provider": {"llm_logs": 2.0},
                "list_price_by_project": {"VFA": 2.0},
                "invoice_by_project": {"VFA": 4.0, "SHARED_VM": 3.0},
                "invoice_cost_usd": 7.0,
                "activity_by_project": {"VFA": 9, "SHARED_VM": 8},
            },
            "events": [],
        }
    )
    assert all("calls" not in row for row in out["invoice"]["projects"])
    assert out["projects"][0]["calls"] == 9


def test_invoice_rows_from_events_ignore_activity_call_counts():
    from bigas.cockpit_money import _spend_breakdown

    out = _spend_breakdown(
        {
            "totals": {"activity_by_project": {"SHARED_VM": 4, "VFA": 2}},
            "events": [
                {
                    "provider": "gcp_billing",
                    "feature": "gcp.compute",
                    "started_at": "2026-12-02T12:00:00Z",
                    "est_cost_usd": 3.0,
                    "cost_estimate": False,
                    "meta": {
                        "cost_kind": "invoice",
                        "gcp_project": "multiple-websites-491407",
                    },
                }
            ],
        }
    )
    assert out["invoice"]["projects"]
    assert all("calls" not in row for row in out["invoice"]["projects"])


def test_spend_breakdown_shared_vm_flag_follows_billing_projects(monkeypatch):
    from bigas.cockpit_money import _spend_breakdown

    monkeypatch.setenv("BIGAS_GCP_BILLING_PROJECTS", "demo-proj")
    out = _spend_breakdown({"totals": {"invoice_cost_usd": 1.0}, "events": []})
    assert out["invoice"]["shared_vm_monitored"] is False

    monkeypatch.setenv("BIGAS_GCP_BILLING_PROJECTS", "")
    out = _spend_breakdown({"totals": {"invoice_cost_usd": 1.0}, "events": []})
    assert out["invoice"]["shared_vm_monitored"] is True


def test_spend_breakdown_invoice_gcp_projects_from_events_when_totals_omit_them():
    """Event-only reports still group invoice cost by meta.gcp_project."""
    from bigas.cockpit_money import _spend_breakdown

    out = _spend_breakdown(
        {
            "events": [
                {
                    "provider": "gcp_billing",
                    "feature": "gcp.compute",
                    "started_at": "2026-12-02T12:00:00Z",
                    "est_cost_usd": 3.0,
                    "cost_estimate": False,
                    "meta": {
                        "cost_kind": "invoice",
                        "gcp_project": "multiple-websites-491407",
                        "gcp_sku": "VM instance",
                    },
                },
                {
                    "provider": "gcp_billing",
                    "feature": "gcp.cloud_run",
                    "started_at": "2026-12-02T12:00:00Z",
                    "est_cost_usd": 1.5,
                    "cost_estimate": False,
                    "meta": {
                        "cost_kind": "invoice",
                        "gcp_project": "multiple-websites-491407",
                        "gcp_sku": "Cloud Run",
                    },
                },
                {
                    "provider": "gcp_billing",
                    "feature": "gcp.firestore",
                    "started_at": "2026-12-02T12:00:00Z",
                    "est_cost_usd": 4.0,
                    "cost_estimate": False,
                    "meta": {
                        "cost_kind": "invoice",
                        "gcp_project": "vcfieldassistant",
                    },
                },
                {
                    "provider": "llm_logs",
                    "feature": "cto_pr_review",
                    "started_at": "2026-12-02T12:00:00Z",
                    "est_cost_usd": 9.0,
                    "cost_estimate": True,
                    "meta": {"gcp_project": "bigas-503008"},
                },
            ],
        }
    )
    assert {row["name"]: row["amount"] for row in out["invoice"]["gcp_projects"]} == {
        "multiple-websites-491407": 4.5,
        "vcfieldassistant": 4.0,
    }
    assert "bigas-503008" not in {
        row["name"] for row in out["invoice"]["gcp_projects"]
    }


def test_spend_breakdown_skips_non_dict_feature_totals():
    from bigas.cockpit_money import _spend_breakdown

    out = _spend_breakdown(
        {
            "totals": {
                "by_feature": ["not-a-map"],
                "by_provider": {},
                "invoice_cost_usd": None,
            },
            "events": [],
        }
    )
    assert out["areas"] == []
    assert out["features"] == []
    assert out["series"] == {"days": []}


def test_spend_breakdown_partial_list_price_totals_do_not_raise():
    """Missing or non-dict list-price maps must not break the dashboard payload."""
    from bigas.cockpit_money import _spend_breakdown

    out = _spend_breakdown(
        {
            "totals": {
                "list_price_by_provider": {"cursor": 3.0},
                "list_price_by_app": None,
                "list_price_by_model_tier": ["not-a-map"],
                "invoice_cost_usd": None,
            },
            "events": [],
        }
    )
    assert out["providers"] == [{"name": "cursor", "label": "Cursor", "amount": 3.0}]
    assert out["apps"] == []
    assert out["model_tiers"] == []
    assert out["projects"] == []
    assert out["areas"] == []
    assert out["features"] == []


def test_money_agent_status_uses_full_feature_totals(monkeypatch):
    """Implement cost must come from totals.by_feature, not the top-N drawer."""
    from bigas import cockpit_money

    cockpit_money.reset_cache_for_tests()
    monkeypatch.setenv("BIGAS_USAGE_PROVIDERS", "cursor,llm_logs")
    monkeypatch.delenv("ACCOUNTED_CFO_COMPANIES", raising=False)
    report = {
        "totals": {
            "est_cost_usd": 30.5,
            "by_provider": {"cursor": 12.0, "llm_logs": 18.5},
            "by_feature": {
                "cto_pr_review": 18.0,
                "cto_implement": 12.0,
                "jira_research": 0.27,
                "jira_design": 0.23,
            },
            "activity_by_feature": {
                "cto_pr_review": 3,
                "cto_implement": 2,
                "jira_research": 5,
                "jira_design": 4,
            },
        },
        "events": [
            {
                "provider": "llm_logs",
                "feature": "cto_pr_review",
                "est_cost_usd": 18,
                "cost_estimate": True,
                "meta": {"app": "bigas"},
            },
        ],
        "top_prs": [],
    }
    monkeypatch.setattr("bigas.resources.cto.usage.service.fetch_ai_usage", lambda days=7: report)
    monkeypatch.setattr(
        "bigas.resources.cto.usage.service.enrich_with_prior_period",
        lambda item: {**item, "prior_period": {"totals": {"est_cost_usd": 10}}},
    )
    out = cockpit_money.money_summary()
    agents = {row["id"]: row for row in out["ai"]["agents"]}
    assert agents["implement"]["cost_usd"] == 12.0
    assert agents["implement"]["calls"] == 2
    assert agents["implement"]["cost_per_call"] == 6.0
    assert agents["research"]["cost_usd"] == 0.27
    assert agents["design"]["cost_usd"] == 0.23
    cockpit_money.reset_cache_for_tests()


def test_ship_card_is_blue_only_when_something_new_can_deploy():
    from bigas.cockpit import latest_released_deploy

    released = latest_released_deploy(
        [
            {"name": "0.9.0", "released": True, "released_at": "2026-01-01T00:00:00+00:00"},
            {"name": "0.8.0", "released": True, "released_at": "2026-11-12T10:15:00+00:00"},
            {"name": "1.0.0", "is_default": True},
        ]
    )
    assert released == {"version": "v0.8.0", "released_at": "2026-11-12T10:15:00+00:00"}

    payload = build_cockpit(
        boards=[BOARD, {"board_id": "b2", "project_key": "BIG", "name": "Bigas"}],
        tickets_by_board={
            "b1": [_ticket("1", "Done", fix_version="0.2.4")],
            "b2": [],
        },
        threads=[],
        projects=[
            {"key": "VFA", "name": "VC Field Assistant"},
            {"key": "BIG", "name": "Bigas"},
            {"key": "AURA", "name": "Aura"},
            {"key": "FRI", "name": "Friman"},
            {"key": "POF", "name": "Pass or Fund"},
        ],
        command_groups=[{"key": "GPW-PROD", "name": "Store", "commands": []}],
        releases_by_project={
            "VFA": [
                {"name": "0.2.3", "released": True, "released_at": "2026-11-01T15:04:00+00:00"},
                {"name": "0.2.4", "is_default": True},
            ],
            "BIG": [
                {"name": "1.8.0", "released": True, "released_at": "2026-10-02T08:00:00+00:00"},
            ],
            "FRI": [
                {"name": "0.3.0", "released": True, "released_at": "2026-09-01T08:00:00+00:00"},
                {"name": "0.4.0", "is_default": True},
            ],
            "POF": [
                {"name": "0.1.0", "released": True, "released_at": "2026-08-01T08:00:00+00:00"},
            ],
        },
        release_modes={
            "VFA": "production",
            "BIG": "development",
            "AURA": "development",
            "FRI": "production",
            "POF": "production",
        },
        deploy_freshness={
            "VFA": {"ahead": False},
            "BIG": {"ahead": False},
            "AURA": {
                "ahead": True,
                "latest": {"version": "v0.4.1", "released_at": "2026-11-10T09:30:00+00:00"},
            },
            "FRI": {"ahead": False},
            "POF": {"ahead": True},
            "GPW-PROD": {
                "ahead": True,
                "latest": {"version": "v2.0.0", "released_at": "2026-11-08T12:00:00+00:00"},
            },
        },
    )
    ship = {row["key"]: row for row in payload["ship"]}
    assert ship["VFA"]["deploy_ready"] is True
    assert ship["VFA"]["latest_deploy"]["version"] == "v0.2.3"
    assert ship["BIG"]["deploy_ready"] is False
    assert ship["BIG"]["latest_deploy"]["version"] == "v1.8.0"
    assert ship["AURA"]["deploy_ready"] is True
    assert ship["AURA"]["latest_deploy"]["version"] == "v0.4.1"
    assert ship["FRI"]["deploy_ready"] is False
    assert ship["POF"]["deploy_ready"] is False
    assert ship["POF"]["latest_deploy"]["version"] == "v0.1.0"
    assert ship["GPW-PROD"]["deploy_ready"] is True
    assert ship["GPW-PROD"]["latest_deploy"]["version"] == "v2.0.0"


def test_deploy_freshness_compares_the_production_branch_to_the_last_success(monkeypatch):
    from types import SimpleNamespace

    from bigas.cockpit_freshness import fetch_deploy_freshness, reset_cache_for_tests

    reset_cache_for_tests()

    class Git:
        def __init__(self):
            self.branch = "sha-now"
            self.runs = [
                {"conclusion": "failure", "head_sha": "sha-failed", "updated_at": "2026-11-12T12:00:00Z"},
                {"conclusion": "success", "head_sha": "sha-now", "updated_at": "2026-11-12T09:00:00Z"},
            ]

        def list_workflow_runs(self, owner, name, workflow, branch=None, limit=10):
            return list(self.runs)

        def get_ref_sha(self, owner, name, ref):
            return self.branch

        def list_releases(self, owner, name, limit=20):
            return [
                {
                    "tag_name": "deploy-backend-20261112",
                    "prerelease": True,
                    "draft": False,
                    "published_at": "2026-11-12T09:00:00Z",
                },
                {
                    "tag_name": "v1.4.0",
                    "draft": False,
                    "prerelease": False,
                    "published_at": "2026-11-02T08:00:00Z",
                },
            ]

        def branch_exists(self, owner, name, branch):
            return branch == "staging-0.4.0"

        def compare_refs(self, owner, name, base, head):
            if base == "sha-now" and head == "main":
                return {
                    "ahead_by": 1,
                    "total_commits": 1,
                    "commits": [
                        {
                            "sha": "ccc",
                            "html_url": "https://github.com/mckort/bigas/commit/ccc",
                            "commit": {"message": "BIG-171: Do not wait on the review job"},
                        }
                    ],
                }
            if head != "staging-0.4.0":
                return {"ahead_by": 0, "commits": []}
            return {
                "ahead_by": 2,
                "total_commits": 2,
                "commits": [
                    {
                        "sha": "aaa",
                        "html_url": "https://github.com/mckort/app/commit/aaa",
                        "commit": {"message": "older change"},
                    },
                    {
                        "sha": "bbb",
                        "html_url": "https://github.com/mckort/app/commit/bbb",
                        "commit": {"message": "VFA-9: newest change\n\nDetails."},
                    },
                ],
            }

    target = SimpleNamespace(repo="mckort/bigas", dispatch_repo="mckort/bigas", workflows=["deploy.yml", "eas-preview-ios.yml"])
    monkeypatch.setattr("bigas.resources.devops.config.resolve_deploy_target", lambda **kwargs: target)

    class Cfg:
        def base_branch_for_repo(self, repo):
            return "main"

    monkeypatch.setattr(
        "bigas.resources.product.jira_automation.config.JiraAutomationConfig.from_env",
        lambda: Cfg(),
    )

    git = Git()
    same = fetch_deploy_freshness(
        git,
        {
            "key": "BIG",
            "mode": "versioned",
            "release_mode": "development",
            "version": "",
            "need_latest": True,
        },
    )
    assert same["ahead"] is False
    assert same["pending"] == []
    assert same["latest"] == {
        "version": "v1.4.0",
        "tag": "v1.4.0",
        "released_at": "2026-11-02T08:00:00Z",
    }

    git.branch = "sha-new"
    moved = fetch_deploy_freshness(
        git,
        {
            "key": "BIG",
            "mode": "versioned",
            "release_mode": "development",
            "version": "",
            "need_latest": False,
        },
    )
    assert moved["ahead"] is True
    assert moved["latest"] is None
    assert moved["pending"] == [
        {
            "key": "",
            "title": "BIG-171: Do not wait on the review job",
            "url": "https://github.com/mckort/bigas/commit/ccc",
        }
    ]
    assert moved["pending_count"] == 1

    git.branch = "sha-now"
    cut = fetch_deploy_freshness(
        git,
        {
            "key": "VFA",
            "mode": "versioned",
            "release_mode": "production",
            "version": "0.4.0",
            "release_prefix": "staging",
            "need_latest": False,
        },
    )
    assert cut["ahead"] is True
    assert [item["title"] for item in cut["pending"]] == ["VFA-9: newest change", "older change"]
    assert cut["pending_count"] == 2


def test_versioned_production_lists_master_commits_not_yet_deployed(monkeypatch):
    """Direct master commits stay visible when the version branch is not ahead."""
    from types import SimpleNamespace

    from bigas.cockpit_freshness import fetch_deploy_freshness, reset_cache_for_tests
    from bigas.deploy_baseline_store import reset_deploy_baseline_store_for_tests

    reset_cache_for_tests()
    reset_deploy_baseline_store_for_tests()

    class Git:
        def __init__(self):
            self.bases = []

        def latest_release_with_prefix(self, owner, name, prefix):
            assert prefix == "deploy-app-"
            return None

        def list_releases(self, owner, name, limit=20):
            return []

        def list_commits(self, owner, name, sha=None, limit=20):
            return [
                {
                    "sha": "fb77fa9",
                    "html_url": "https://github.com/mckort/fulfillyourdreamadventure/commit/fb77fa9",
                    "commit": {"message": "Uppdaterat kap 5-7"},
                },
                {
                    "sha": "50d154b",
                    "html_url": "https://github.com/mckort/fulfillyourdreamadventure/commit/50d154b",
                    "commit": {"message": "Updated chapters"},
                },
            ]

        def branch_exists(self, owner, name, branch):
            return branch == "staging-0.2.0"

        def compare_refs(self, owner, name, base, head):
            self.bases.append((base, head))
            return {"ahead_by": 0, "commits": []}

    target = SimpleNamespace(
        repo="mckort/fulfillyourdreamadventure",
        dispatch_repo="mckort/gcp-single-vm-webstack",
        workflows=["deploy.yml"],
    )
    monkeypatch.setattr("bigas.resources.devops.config.resolve_deploy_target", lambda **kwargs: target)

    class Cfg:
        def base_branch_for_repo(self, repo):
            return "master"

    monkeypatch.setattr(
        "bigas.resources.product.jira_automation.config.JiraAutomationConfig.from_env",
        lambda: Cfg(),
    )

    git = Git()
    result = fetch_deploy_freshness(
        git,
        {
            "key": "FYDA",
            "mode": "versioned",
            "release_mode": "production",
            "version": "0.2.0",
            "release_prefix": "staging",
            "need_latest": False,
        },
    )
    assert result["ahead"] is True
    assert [item["title"] for item in result["pending"]] == [
        "Uppdaterat kap 5-7",
        "Updated chapters",
    ]
    assert result["pending_count"] == 2
    assert git.bases == []
    reset_cache_for_tests()
    reset_deploy_baseline_store_for_tests()


def test_versioned_production_prefers_undeployed_main_over_staging(monkeypatch):
    from types import SimpleNamespace

    from bigas.cockpit_freshness import fetch_deploy_freshness, reset_cache_for_tests
    from bigas.deploy_baseline_store import (
        record_deploy_baseline,
        reset_deploy_baseline_store_for_tests,
    )

    reset_cache_for_tests()
    reset_deploy_baseline_store_for_tests()
    record_deploy_baseline("VFA", "sha-deployed", repo="mckort/vcfieldassistant")

    class Git:
        def get_ref_sha(self, owner, name, ref):
            return "sha-main"

        def compare_refs(self, owner, name, base, head):
            if base == "sha-deployed" and head == "main":
                return {
                    "ahead_by": 1,
                    "commits": [
                        {
                            "sha": "merged",
                            "html_url": "https://github.com/mckort/vcfieldassistant/commit/merged",
                            "commit": {"message": "VFA-406: reuse the saved website"},
                        }
                    ],
                }
            if head == "staging-0.160.0":
                return {
                    "ahead_by": 1,
                    "commits": [
                        {
                            "sha": "cut",
                            "html_url": "https://github.com/mckort/vcfieldassistant/commit/cut",
                            "commit": {"message": "VFA-500: still on staging"},
                        }
                    ],
                }
            return {"ahead_by": 0, "commits": []}

        def branch_exists(self, owner, name, branch):
            return branch == "staging-0.160.0"

        def list_workflow_runs(self, owner, name, workflow, branch=None, limit=10):
            raise AssertionError("stored baseline should be enough")

    target = SimpleNamespace(
        repo="mckort/vcfieldassistant",
        dispatch_repo="mckort/vcfieldassistant",
        workflows=["deploy-web.yml"],
    )
    monkeypatch.setattr("bigas.resources.devops.config.resolve_deploy_target", lambda **kwargs: target)

    class Cfg:
        def base_branch_for_repo(self, repo):
            return "main"

    monkeypatch.setattr(
        "bigas.resources.product.jira_automation.config.JiraAutomationConfig.from_env",
        lambda: Cfg(),
    )

    result = fetch_deploy_freshness(
        Git(),
        {
            "key": "VFA",
            "mode": "versioned",
            "release_mode": "production",
            "version": "0.160.0",
            "release_prefix": "staging",
            "need_latest": False,
        },
    )
    assert result["ahead"] is True
    assert [item["title"] for item in result["pending"]] == ["VFA-406: reuse the saved website"]
    reset_cache_for_tests()
    reset_deploy_baseline_store_for_tests()


def test_newest_successful_sha_keeps_the_successful_run_timestamp():
    from bigas.cockpit_freshness import newest_successful_sha

    sha, at = newest_successful_sha(
        [
            {"conclusion": "failure", "head_sha": "abc", "updated_at": "2026-11-12T15:00:00Z"},
            {"conclusion": "success", "head_sha": "abc", "updated_at": "2026-11-12T08:00:00Z"},
        ]
    )
    assert (sha, at) == ("abc", "2026-11-12T08:00:00Z")
    assert newest_successful_sha([]) == ("", "")
    sha, at = newest_successful_sha(
        [
            {
                "conclusion": "success",
                "head_sha": "other",
                "head_branch": "feature",
                "updated_at": "2026-11-12T16:00:00Z",
            },
            {
                "conclusion": "success",
                "head_sha": "main-sha",
                "head_branch": "main",
                "updated_at": "2026-11-12T08:00:00Z",
            },
        ],
        production="main",
    )
    assert (sha, at) == ("main-sha", "2026-11-12T08:00:00Z")
    # schedule/release without head_branch must not count as production.
    assert newest_successful_sha(
        [
            {
                "conclusion": "success",
                "head_sha": "sched",
                "event": "schedule",
                "updated_at": "2026-11-12T17:00:00Z",
            }
        ],
        production="main",
    ) == ("", "")
    # workflow_dispatch without head_branch still counts (manual deploy payloads).
    assert newest_successful_sha(
        [
            {
                "conclusion": "success",
                "head_sha": "dispatch",
                "event": "workflow_dispatch",
                "updated_at": "2026-11-12T17:00:00Z",
            }
        ],
        production="main",
    ) == ("dispatch", "2026-11-12T17:00:00Z")


def test_workflow_ahead_ignores_github_branch_filter_omitting_latest_dispatch(monkeypatch):
    """GitHub branch=main can hide the newest workflow_dispatch deploy on main."""
    from types import SimpleNamespace

    from bigas.cockpit_freshness import fetch_deploy_freshness, reset_cache_for_tests

    reset_cache_for_tests()

    class Git:
        def __init__(self):
            self.branch_calls = 0
            self.compared = []

        def list_workflow_runs(self, owner, name, workflow, branch=None, limit=10):
            # Reproduce the API quirk: branch=main drops the newest success.
            if branch:
                self.branch_calls += 1
                return [
                    {
                        "conclusion": "success",
                        "head_sha": "sha-morning",
                        "head_branch": "main",
                        "updated_at": "2026-12-02T07:20:00Z",
                    }
                ]
            return [
                {
                    "conclusion": "success",
                    "head_sha": "sha-now",
                    "head_branch": "main",
                    "updated_at": "2026-12-02T17:47:00Z",
                },
                {
                    "conclusion": "success",
                    "head_sha": "sha-feature",
                    "head_branch": "cursor/other",
                    "updated_at": "2026-12-02T16:00:00Z",
                },
                {
                    "conclusion": "success",
                    "head_sha": "sha-morning",
                    "head_branch": "main",
                    "updated_at": "2026-12-02T07:20:00Z",
                },
            ]

        def get_ref_sha(self, owner, name, ref):
            return "sha-now"

        def compare_refs(self, owner, name, base, head):
            self.compared.append((base, head))
            return {
                "ahead_by": 3,
                "total_commits": 3,
                "commits": [
                    {
                        "sha": "aaa",
                        "html_url": "https://github.com/mckort/bigas/commit/aaa",
                        "commit": {"message": "BIG-258: already deployed"},
                    }
                ],
            }

    target = SimpleNamespace(
        repo="mckort/bigas",
        dispatch_repo="mckort/bigas",
        workflows=["deploy.yml"],
    )
    monkeypatch.setattr("bigas.resources.devops.config.resolve_deploy_target", lambda **kwargs: target)

    class Cfg:
        def base_branch_for_repo(self, repo):
            return "main"

    monkeypatch.setattr(
        "bigas.resources.product.jira_automation.config.JiraAutomationConfig.from_env",
        lambda: Cfg(),
    )

    git = Git()
    result = fetch_deploy_freshness(
        git,
        {
            "key": "BIG",
            "mode": "versioned",
            "release_mode": "development",
            "version": "",
            "need_latest": False,
        },
    )
    assert git.branch_calls == 0
    assert git.compared == []
    assert result["ahead"] is False
    assert result["pending"] == []
    assert result["pending_count"] == 0


def test_workflow_ahead_falls_back_to_branch_filter_when_unfiltered_has_no_production(
    monkeypatch,
):
    """Feature-branch noise can fill the unfiltered page; still find a production deploy."""
    from types import SimpleNamespace

    from bigas.cockpit_freshness import fetch_deploy_freshness, reset_cache_for_tests

    reset_cache_for_tests()

    class Git:
        def __init__(self):
            self.branch_calls = 0

        def list_workflow_runs(self, owner, name, workflow, branch=None, limit=10):
            if branch == "main":
                self.branch_calls += 1
                return [
                    {
                        "conclusion": "success",
                        "head_sha": "sha-prod",
                        "head_branch": "main",
                        "updated_at": "2026-12-02T07:20:00Z",
                    }
                ]
            return [
                {
                    "conclusion": "success",
                    "head_sha": f"sha-feature-{i}",
                    "head_branch": f"cursor/feature-{i}",
                    "updated_at": f"2026-12-02T16:{i:02d}:00Z",
                }
                for i in range(20)
            ]

        def get_ref_sha(self, owner, name, ref):
            return "sha-prod"

        def compare_refs(self, owner, name, base, head):
            raise AssertionError("should not compare when tip matches deploy sha")

    target = SimpleNamespace(
        repo="mckort/bigas",
        dispatch_repo="mckort/bigas",
        workflows=["deploy.yml"],
    )
    monkeypatch.setattr("bigas.resources.devops.config.resolve_deploy_target", lambda **kwargs: target)

    class Cfg:
        def base_branch_for_repo(self, repo):
            return "main"

    monkeypatch.setattr(
        "bigas.resources.product.jira_automation.config.JiraAutomationConfig.from_env",
        lambda: Cfg(),
    )

    git = Git()
    result = fetch_deploy_freshness(
        git,
        {
            "key": "BIG",
            "mode": "versioned",
            "release_mode": "development",
            "version": "",
            "need_latest": False,
        },
    )
    assert git.branch_calls == 1
    assert result["ahead"] is False
    assert result["pending"] == []


def test_workflow_ahead_ignores_a_failed_run_on_the_same_sha(monkeypatch):
    from types import SimpleNamespace

    from bigas.cockpit_freshness import fetch_deploy_freshness, reset_cache_for_tests

    reset_cache_for_tests()

    class Git:
        def list_workflow_runs(self, owner, name, workflow, branch=None, limit=10):
            if workflow == "api.yml":
                return [
                    {
                        "conclusion": "success",
                        "head_sha": "sha-api",
                        "updated_at": "2026-11-12T10:00:00Z",
                    }
                ]
            return [
                {
                    "conclusion": "failure",
                    "head_sha": "sha-web",
                    "updated_at": "2026-11-12T15:00:00Z",
                },
                {
                    "conclusion": "success",
                    "head_sha": "sha-web",
                    "updated_at": "2026-11-12T08:00:00Z",
                },
            ]

        def get_ref_sha(self, owner, name, ref):
            return "sha-api"

    target = SimpleNamespace(
        repo="mckort/app",
        dispatch_repo="mckort/app",
        workflows=["web.yml", "api.yml"],
    )
    monkeypatch.setattr("bigas.resources.devops.config.resolve_deploy_target", lambda **kwargs: target)

    class Cfg:
        def base_branch_for_repo(self, repo):
            return "main"

    monkeypatch.setattr(
        "bigas.resources.product.jira_automation.config.JiraAutomationConfig.from_env",
        lambda: Cfg(),
    )

    result = fetch_deploy_freshness(
        Git(),
        {
            "key": "APP",
            "mode": "versioned",
            "release_mode": "development",
            "version": "",
            "need_latest": False,
        },
    )
    assert result["ahead"] is False


def test_workflow_ahead_prefers_stored_deploy_baseline(monkeypatch):
    from types import SimpleNamespace

    from bigas.cockpit_freshness import fetch_deploy_freshness, reset_cache_for_tests
    from bigas.deploy_baseline_store import (
        record_deploy_baseline,
        reset_deploy_baseline_store_for_tests,
    )

    reset_cache_for_tests()
    reset_deploy_baseline_store_for_tests()
    record_deploy_baseline("BIG", "sha-stored", repo="mckort/bigas")

    class Git:
        def list_workflow_runs(self, *args, **kwargs):
            raise AssertionError("stored baseline should skip workflow run lists")

        def get_ref_sha(self, owner, name, ref):
            return "sha-tip"

        def compare_refs(self, owner, name, base, head):
            assert base == "sha-stored"
            assert head == "main"
            return {
                "ahead_by": 1,
                "total_commits": 1,
                "commits": [
                    {
                        "sha": "ccc",
                        "html_url": "https://github.com/mckort/bigas/commit/ccc",
                        "commit": {"message": "BIG-328: Faster Next deploy"},
                    }
                ],
            }

    target = SimpleNamespace(
        repo="mckort/bigas",
        dispatch_repo="mckort/bigas",
        workflows=["deploy.yml"],
    )
    monkeypatch.setattr("bigas.resources.devops.config.resolve_deploy_target", lambda **kwargs: target)

    class Cfg:
        def base_branch_for_repo(self, repo):
            return "main"

    monkeypatch.setattr(
        "bigas.resources.product.jira_automation.config.JiraAutomationConfig.from_env",
        lambda: Cfg(),
    )

    result = fetch_deploy_freshness(
        Git(),
        {
            "key": "BIG",
            "mode": "versioned",
            "release_mode": "development",
            "version": "",
            "need_latest": False,
        },
    )
    assert result["ahead"] is True
    assert result["pending"][0]["title"] == "BIG-328: Faster Next deploy"


def _patch_big_deploy_target(monkeypatch, *, production="main"):
    from types import SimpleNamespace

    target = SimpleNamespace(
        repo="mckort/bigas",
        dispatch_repo="mckort/bigas",
        workflows=["deploy.yml"],
    )
    monkeypatch.setattr("bigas.resources.devops.config.resolve_deploy_target", lambda **kwargs: target)

    class Cfg:
        def base_branch_for_repo(self, repo):
            return production

    monkeypatch.setattr(
        "bigas.resources.product.jira_automation.config.JiraAutomationConfig.from_env",
        lambda: Cfg(),
    )


def _development_spec(key="BIG"):
    return {
        "key": key,
        "mode": "versioned",
        "release_mode": "development",
        "version": "",
        "need_latest": False,
    }


def test_compare_to_production_is_not_ahead_when_branch_is_behind_baseline():
    from bigas.cockpit_freshness import _compare_to_production

    class Git:
        def get_ref_sha(self, owner, name, ref):
            return "sha-tip"

        def compare_refs(self, owner, name, base, head):
            return {"ahead_by": 0, "behind_by": 4, "total_commits": 0, "commits": []}

    ahead, pending, count = _compare_to_production(Git(), "acme", "app", "sha-base", "main")
    assert ahead is False
    assert pending == []
    assert count == 0


def test_compare_to_production_workflow_error_still_reports_ahead():
    from bigas.cockpit_freshness import _compare_to_production

    class Git:
        def get_ref_sha(self, owner, name, ref):
            return "sha-tip"

        def compare_refs(self, owner, name, base, head):
            raise RuntimeError("404")

    ahead, pending, count = _compare_to_production(Git(), "acme", "app", "sha-run", "main")
    assert ahead is True
    assert pending == []
    assert count == 0
    unknown, _, _ = _compare_to_production(
        Git(),
        "acme",
        "app",
        "sha-run",
        "main",
        uncertain_on_compare_error=True,
    )
    assert unknown is None


def test_workflow_ahead_stored_baseline_not_ahead_when_production_reset(monkeypatch):
    from bigas.cockpit_freshness import fetch_deploy_freshness, reset_cache_for_tests
    from bigas.deploy_baseline_store import (
        record_deploy_baseline,
        reset_deploy_baseline_store_for_tests,
    )

    reset_cache_for_tests()
    reset_deploy_baseline_store_for_tests()
    record_deploy_baseline("BIG", "sha-stored", repo="mckort/bigas")

    class Git:
        def list_workflow_runs(self, *args, **kwargs):
            raise AssertionError("a reset production branch is not ahead of the baseline")

        def get_ref_sha(self, owner, name, ref):
            return "sha-tip"

        def compare_refs(self, owner, name, base, head):
            assert base == "sha-stored"
            return {"ahead_by": 0, "behind_by": 2, "total_commits": 0, "commits": []}

    _patch_big_deploy_target(monkeypatch)
    result = fetch_deploy_freshness(Git(), _development_spec())
    assert result["ahead"] is False
    assert result["pending"] == []
    assert result["pending_count"] == 0


def test_workflow_ahead_falls_back_when_stored_baseline_compare_fails(monkeypatch):
    from bigas.cockpit_freshness import fetch_deploy_freshness, reset_cache_for_tests
    from bigas.deploy_baseline_store import (
        record_deploy_baseline,
        reset_deploy_baseline_store_for_tests,
    )

    reset_cache_for_tests()
    reset_deploy_baseline_store_for_tests()
    record_deploy_baseline("BIG", "sha-gone", repo="mckort/bigas")

    class Git:
        def list_workflow_runs(self, owner, name, workflow, branch=None, limit=10):
            return [
                {
                    "conclusion": "success",
                    "head_sha": "sha-run",
                    "head_branch": "main",
                    "updated_at": "2026-12-11T12:00:00Z",
                }
            ]

        def get_ref_sha(self, owner, name, ref):
            return "sha-tip"

        def compare_refs(self, owner, name, base, head):
            if base == "sha-gone":
                raise RuntimeError("404")
            assert base == "sha-run"
            return {
                "ahead_by": 1,
                "total_commits": 1,
                "commits": [
                    {
                        "sha": "ddd",
                        "html_url": "https://github.com/mckort/bigas/commit/ddd",
                        "commit": {"message": "BIG-328: From workflow runs"},
                    }
                ],
            }

    _patch_big_deploy_target(monkeypatch)
    result = fetch_deploy_freshness(Git(), _development_spec())
    assert result["ahead"] is True
    assert result["pending"][0]["title"] == "BIG-328: From workflow runs"


def test_workflow_ahead_ignores_baseline_stored_for_another_repo(monkeypatch):
    from bigas.cockpit_freshness import fetch_deploy_freshness, reset_cache_for_tests
    from bigas.deploy_baseline_store import (
        record_deploy_baseline,
        reset_deploy_baseline_store_for_tests,
    )

    reset_cache_for_tests()
    reset_deploy_baseline_store_for_tests()
    record_deploy_baseline("BIG", "sha-other", repo="mckort/other")

    class Git:
        def list_workflow_runs(self, owner, name, workflow, branch=None, limit=10):
            return [
                {
                    "conclusion": "success",
                    "head_sha": "sha-run",
                    "head_branch": "main",
                    "updated_at": "2026-12-11T12:00:00Z",
                }
            ]

        def get_ref_sha(self, owner, name, ref):
            return "sha-tip"

        def compare_refs(self, owner, name, base, head):
            assert base == "sha-run"
            return {"ahead_by": 0, "total_commits": 0, "commits": []}

    _patch_big_deploy_target(monkeypatch)
    result = fetch_deploy_freshness(Git(), _development_spec())
    assert result["ahead"] is False


def test_tag_ahead_compares_the_raw_git_tag(monkeypatch):
    from types import SimpleNamespace

    from bigas.cockpit_freshness import fetch_deploy_freshness, reset_cache_for_tests

    reset_cache_for_tests()

    class Git:
        def __init__(self):
            self.bases = []

        def latest_release_with_prefix(self, owner, name, prefix):
            return None

        def list_releases(self, owner, name, limit=20):
            return [
                {
                    "tag_name": "1.2.3",
                    "draft": False,
                    "prerelease": False,
                    "published_at": "2026-11-02T08:00:00Z",
                }
            ]

        def compare_refs(self, owner, name, base, head):
            self.bases.append((base, head))
            return {
                "ahead_by": 2,
                "commits": [
                    {
                        "sha": "abc",
                        "html_url": "https://github.com/acme/mobile/commit/abc",
                        "commit": {"message": "Merge pull request #4 from acme/ios\n\nShip the iOS build"},
                    }
                ],
            }

    target = SimpleNamespace(
        repo="acme/mobile",
        dispatch_repo="acme/deploy",
        workflows=["deploy.yml"],
    )
    monkeypatch.setattr("bigas.resources.devops.config.resolve_deploy_target", lambda **kwargs: target)

    class Cfg:
        def base_branch_for_repo(self, repo):
            return "main"

    monkeypatch.setattr(
        "bigas.resources.product.jira_automation.config.JiraAutomationConfig.from_env",
        lambda: Cfg(),
    )

    git = Git()
    result = fetch_deploy_freshness(
        git,
        {
            "key": "APP",
            "mode": "versioned",
            "release_mode": "development",
            "version": "",
            "need_latest": True,
        },
    )
    assert git.bases == [("1.2.3", "main")]
    assert result["ahead"] is True
    assert result["pending"] == [
        {
            "key": "",
            "title": "Ship the iOS build",
            "url": "https://github.com/acme/mobile/commit/abc",
        }
    ]
    assert result["pending_count"] == 2
    assert result["latest"] == {
        "version": "v1.2.3",
        "tag": "1.2.3",
        "released_at": "2026-11-02T08:00:00Z",
    }


def test_tag_ahead_prefers_deploy_app_marker_over_semver(monkeypatch):
    from types import SimpleNamespace

    from bigas.cockpit_freshness import fetch_deploy_freshness, reset_cache_for_tests

    reset_cache_for_tests()

    class Git:
        def __init__(self):
            self.bases = []

        def latest_release_with_prefix(self, owner, name, prefix):
            assert prefix == "deploy-app-"
            return {"tag_name": "deploy-app-20261204-091500-abc1234"}

        def list_releases(self, owner, name, limit=20):
            raise AssertionError("semver fallback should not run when a deploy-app marker exists")

        def compare_refs(self, owner, name, base, head):
            self.bases.append((base, head))
            return {
                "ahead_by": 1,
                "commits": [
                    {
                        "sha": "def",
                        "html_url": "https://github.com/acme/mobile/commit/def",
                        "commit": {"message": "MYL-11: fix schedule stop"},
                    }
                ],
            }

    target = SimpleNamespace(
        repo="acme/mobile",
        dispatch_repo="acme/deploy",
        workflows=["deploy.yml"],
    )
    monkeypatch.setattr("bigas.resources.devops.config.resolve_deploy_target", lambda **kwargs: target)

    class Cfg:
        def base_branch_for_repo(self, repo):
            return "main"

    monkeypatch.setattr(
        "bigas.resources.product.jira_automation.config.JiraAutomationConfig.from_env",
        lambda: Cfg(),
    )

    git = Git()
    result = fetch_deploy_freshness(
        git,
        {
            "key": "MYL",
            "mode": "versioned",
            "release_mode": "development",
            "version": "",
            "need_latest": False,
        },
    )
    assert git.bases == [("deploy-app-20261204-091500-abc1234", "main")]
    assert result["ahead"] is True
    assert result["pending"] == [
        {
            "key": "",
            "title": "MYL-11: fix schedule stop",
            "url": "https://github.com/acme/mobile/commit/def",
        }
    ]


def test_tag_ahead_lists_branch_commits_when_no_baseline(monkeypatch):
    from types import SimpleNamespace

    from bigas.cockpit_freshness import fetch_deploy_freshness, reset_cache_for_tests

    reset_cache_for_tests()

    class Git:
        def latest_release_with_prefix(self, owner, name, prefix):
            return None

        def list_releases(self, owner, name, limit=20):
            return []

        def list_commits(self, owner, name, *, sha, limit=20):
            assert sha == "main"
            return [
                {
                    "sha": "e4bc",
                    "html_url": "https://github.com/acme/mobile/commit/e4bc",
                    "commit": {
                        "message": "MYL-11: Stopping a recurring schedule removes it from Active schedules (#10)"
                    },
                },
                {
                    "sha": "153f",
                    "html_url": "https://github.com/acme/mobile/commit/153f",
                    "commit": {"message": "MYL-10: Manage recurring deed schedules in Journal (#9)"},
                },
            ]

        def compare_refs(self, owner, name, base, head):
            raise AssertionError("no baseline — should list branch commits")

    target = SimpleNamespace(
        repo="acme/mobile",
        dispatch_repo="acme/deploy",
        workflows=["deploy.yml"],
    )
    monkeypatch.setattr("bigas.resources.devops.config.resolve_deploy_target", lambda **kwargs: target)

    class Cfg:
        def base_branch_for_repo(self, repo):
            return "main"

    monkeypatch.setattr(
        "bigas.resources.product.jira_automation.config.JiraAutomationConfig.from_env",
        lambda: Cfg(),
    )

    result = fetch_deploy_freshness(
        Git(),
        {
            "key": "MYL",
            "mode": "versioned",
            "release_mode": "development",
            "version": "",
            "need_latest": False,
        },
    )
    assert result["ahead"] is True
    assert result["pending_count"] == 2
    assert result["pending"][0]["title"].startswith("MYL-11:")
    assert result["pending"][1]["title"].startswith("MYL-10:")


def test_tag_ahead_unset_when_commit_list_fails():
    from bigas.cockpit_freshness import _tag_ahead

    class Git:
        def latest_release_with_prefix(self, owner, name, prefix):
            return None

        def list_releases(self, owner, name, limit=20):
            return []

        def list_commits(self, owner, name, *, sha, limit=20):
            raise TimeoutError("timed out")

    ahead, pending, count = _tag_ahead(Git(), "acme", "mobile", "main")
    assert ahead is None
    assert pending == []
    assert count == 0


def test_tag_ahead_not_ahead_when_branch_has_no_commits():
    from bigas.cockpit_freshness import _tag_ahead

    class Git:
        def latest_release_with_prefix(self, owner, name, prefix):
            return None

        def list_releases(self, owner, name, limit=20):
            return []

        def list_commits(self, owner, name, *, sha, limit=20):
            return []

    ahead, pending, count = _tag_ahead(Git(), "acme", "mobile", "main")
    assert ahead is False
    assert pending == []
    assert count == 0


def test_workflow_ahead_lists_branch_commits_when_no_successful_deploy(monkeypatch):
    from types import SimpleNamespace

    from bigas.cockpit_freshness import fetch_deploy_freshness, reset_cache_for_tests

    reset_cache_for_tests()

    class Git:
        def list_workflow_runs(self, owner, name, workflow, branch=None, limit=10):
            return [
                {
                    "conclusion": "failure",
                    "head_sha": "sha-fail",
                    "head_branch": "main",
                    "updated_at": "2026-12-02T17:00:00Z",
                }
            ]

        def list_commits(self, owner, name, *, sha, limit=20):
            return [
                {
                    "sha": "aaa",
                    "html_url": "https://github.com/mckort/bigas/commit/aaa",
                    "commit": {"message": "BIG-1: first ship"},
                }
            ]

        def get_ref_sha(self, owner, name, ref):
            raise AssertionError("no successful deploy — should not compare SHAs")

    target = SimpleNamespace(
        repo="mckort/bigas",
        dispatch_repo="mckort/bigas",
        workflows=["deploy.yml"],
    )
    monkeypatch.setattr("bigas.resources.devops.config.resolve_deploy_target", lambda **kwargs: target)

    class Cfg:
        def base_branch_for_repo(self, repo):
            return "main"

    monkeypatch.setattr(
        "bigas.resources.product.jira_automation.config.JiraAutomationConfig.from_env",
        lambda: Cfg(),
    )

    result = fetch_deploy_freshness(
        Git(),
        {
            "key": "BIG",
            "mode": "versioned",
            "release_mode": "development",
            "version": "",
            "need_latest": False,
        },
    )
    assert result["ahead"] is True
    assert result["pending"] == [
        {
            "key": "",
            "title": "BIG-1: first ship",
            "url": "https://github.com/mckort/bigas/commit/aaa",
        }
    ]


def test_lookup_deploy_freshness_does_not_wait_out_a_hung_worker(monkeypatch):
    from bigas.cockpit_freshness import lookup_deploy_freshness, reset_cache_for_tests

    reset_cache_for_tests()
    started = threading.Event()
    release = threading.Event()

    def fetch(client, spec):
        if spec.get("key") == "SLOW":
            started.set()
            release.wait(20)
            return {"ahead": True, "latest": None}
        return {"ahead": False, "latest": None}

    monkeypatch.setattr("bigas.cockpit_freshness.fetch_deploy_freshness", fetch)
    monkeypatch.setattr("bigas.cockpit_freshness._client", lambda: object())

    specs = [
        {"key": "FAST", "mode": "versioned", "release_mode": "development", "version": ""},
        {"key": "SLOW", "mode": "versioned", "release_mode": "development", "version": ""},
    ]
    try:
        t0 = time.monotonic()
        out = lookup_deploy_freshness(specs)
        elapsed = time.monotonic() - t0
    finally:
        release.set()
    assert elapsed < 14, elapsed
    assert started.is_set()
    assert out["FAST"]["ahead"] is False
    assert out["SLOW"] == {"ahead": None, "latest": None, "pending": [], "pending_count": 0}
    reset_cache_for_tests()


def test_lookup_deploy_freshness_error_payload_includes_an_empty_pending_list(monkeypatch):
    from bigas.cockpit_freshness import lookup_deploy_freshness, reset_cache_for_tests

    reset_cache_for_tests()

    def fetch(client, spec):
        if spec.get("key") == "BAD":
            return "nope"
        raise RuntimeError("github down")

    monkeypatch.setattr("bigas.cockpit_freshness.fetch_deploy_freshness", fetch)
    monkeypatch.setattr("bigas.cockpit_freshness._client", lambda: object())
    empty = {"ahead": None, "latest": None, "pending": [], "pending_count": 0}
    out = lookup_deploy_freshness(
        [
            {"key": "DOWN", "mode": "versioned", "release_mode": "development", "version": ""},
            {"key": "BAD", "mode": "versioned", "release_mode": "development", "version": ""},
        ]
    )
    assert out["DOWN"] == empty
    assert out["BAD"] == empty
    reset_cache_for_tests()


def test_money_summary_without_config(monkeypatch):
    from bigas import cockpit_money

    cockpit_money.reset_cache_for_tests()
    for name in ("ACCOUNTED_API_KEY", "ACCOUNTED_CFO_COMPANIES", "BIGAS_USAGE_PROVIDERS"):
        monkeypatch.delenv(name, raising=False)
    out = cockpit_money.money_summary()
    assert out["books"] == {"configured": False, "companies": []}
    assert out["ai"] == {"configured": False}
    cockpit_money.reset_cache_for_tests()
