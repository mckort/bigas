"""Versioned prepare-deploy chat flow."""
from __future__ import annotations

import os
from unittest.mock import patch

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")
os.environ.setdefault("GITHUB_TOKEN", "test-github-token")
os.environ.setdefault("BIGAS_JIRA_PROJECT_REPO_MAP", "VFA:mckort/vcfieldassistant")
os.environ.setdefault("PROJECT_BRANCH_MAPPING", "VFA:staging,DEFAULT:main")
os.environ.setdefault("BIGAS_DEPLOY_WORKFLOW_MAP", "VFA:deploy-backend.yml,deploy-web.yml")

from bigas.chat.db import get_chat_store
from bigas.resources.devops.pipeline import (
    is_deploy_start,
    run_chat_deploy_pipeline,
    should_run_deploy_pipeline,
)
from bigas.resources.devops.prepare import (
    _branch_pair,
    _enrich_commits_with_pr_keys,
    _launch_autofix_and_poll,
    compare_ahead_count,
    ensure_release_on_main,
    format_git_reconcile_report,
    format_main_ship_report,
    format_version_ticket_report,
    is_prepare_start,
    parse_prepare_command,
    release_commit_title,
    release_pr_body,
    release_pr_title,
    poll_prepare_followup,
    review_and_merge_release_pr,
    run_prepare_deploy,
)
from bigas.tickets.release_store import get_release_store, reset_release_store_for_tests
from bigas.tickets.releases import create_release
from bigas.tickets.store import get_ticket_store
from bigas.tickets import store as ticket_store_module

_github_locks: list = []
_lock_patcher = None


def _record_github_lock(**kwargs):
    _github_locks.append(kwargs)
    return {"locked": True}


def setup_function():
    global _lock_patcher
    ticket_store_module._store = None
    reset_release_store_for_tests()
    _github_locks.clear()
    _lock_patcher = patch(
        "bigas.resources.product.release_branches.lock_released_feature_branch",
        _record_github_lock,
    )
    _lock_patcher.start()


def teardown_function():
    global _lock_patcher
    if _lock_patcher is not None:
        _lock_patcher.stop()
        _lock_patcher = None
    ticket_store_module._store = None
    reset_release_store_for_tests()


def test_prepare_validation_keeps_other_project_progress():
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    thread_id = thread["thread_id"]
    other = store.add_message(
        thread_id,
        role="assistant",
        content="⏳ Autofix agent running...",
        metadata={
            "agent_id": "devops",
            "pipeline": True,
            "status": "in_progress",
            "project_key": "BIG",
        },
    )

    missing = run_prepare_deploy(thread_id=thread_id, user_message="prepare deploy VFA")
    assert missing["status"] == "complete"
    assert "Version not specified" in missing["summary"]
    asked = [
        message
        for message in store.list_messages(thread_id)
        if "Which release" in (message.get("content") or "")
    ]
    assert asked and asked[-1]["metadata"].get("project_key") == "VFA"

    invalid = run_prepare_deploy(
        thread_id=thread_id,
        user_message="prepare deploy VFA",
        version="latest",
    )
    assert invalid["status"] == "complete"
    assert "Invalid version" in invalid["summary"]
    noted = [
        message
        for message in store.list_messages(thread_id)
        if "Invalid version" in (message.get("content") or "")
    ]
    assert noted and noted[-1]["metadata"].get("project_key") == "VFA"

    kept = next(
        message
        for message in store.list_messages(thread_id)
        if message["message_id"] == other["message_id"]
    )
    assert kept["metadata"]["status"] == "in_progress"
    assert kept["metadata"]["project_key"] == "BIG"


def test_branch_pair_uses_versioned_staging():
    feature, production = _branch_pair("VFA", "mckort/vcfieldassistant", "0.2.3")
    assert feature == "staging-0.2.3"
    assert production == "main"
    feature_plain, _prod = _branch_pair("VFA", "mckort/vcfieldassistant")
    assert feature_plain == "staging"


def test_parse_prepare_command():
    assert is_prepare_start("prepare deploy VFA 0.1.0")
    assert is_prepare_start("Please prepare deploy 0.1.0")
    assert not is_deploy_start("prepare deploy VFA 0.1.0")
    parsed = parse_prepare_command("prepare deploy VFA v0.1.0")
    assert parsed == {"project_key": "VFA", "version": "0.1.0"}
    assert should_run_deploy_pipeline("prepare deploy VFA 0.1.0") is True


def test_feature_report_warns_on_open_tickets():
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    store.create_ticket(
        board["board_id"],
        title="Shipped feature",
        user_id="dev-user",
        key="VFA-1",
        fix_version="0.1.0",
        status="Done",
    )
    store.create_ticket(
        board["board_id"],
        title="Still open",
        user_id="dev-user",
        key="VFA-2",
        fix_version="0.1.0",
        status="To Do",
    )
    text, in_cut, open_tickets = format_version_ticket_report("VFA", "0.1.0")
    assert len(in_cut) == 1
    assert len(open_tickets) == 1
    assert "VFA-1" in text
    assert "VFA-2" in text
    assert "Open tickets" in text


def test_feature_report_includes_final_approval():
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    store.create_ticket(
        board["board_id"],
        title="Show last API activity per organization in admin",
        user_id="dev-user",
        key="VFA-48",
        fix_version="0.1.0",
        status="Final approval (manual)",
    )
    text, in_cut, open_tickets = format_version_ticket_report("VFA", "0.1.0")
    assert len(in_cut) == 1
    assert open_tickets == []
    assert "VFA-48" in text
    assert "Final approval" in text
    assert "not in this cut" not in text


def test_git_reconcile_matches_cut_and_flags_extras():
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    cut = store.create_ticket(
        board["board_id"],
        title="Show last API activity",
        user_id="dev-user",
        key="VFA-48",
        fix_version="0.1.0",
        status="Final approval (manual)",
    )
    store.create_ticket(
        board["board_id"],
        title="Next cut work",
        user_id="dev-user",
        key="VFA-99",
        fix_version="0.2.0",
        status="Done",
    )
    report = format_git_reconcile_report(
        project_key="VFA",
        version="0.1.0",
        in_cut=[cut],
        compared=["deploy-backend-abc → staging"],
        commits=[
            {
                "sha": "aaa1111bbbb",
                "message": "VFA-48: Show last API activity per organization in admin",
                "subject": "VFA-48: Show last API activity per organization in admin",
            },
            {
                "sha": "ccc2222dddd",
                "message": "chore: bump eslint",
                "subject": "chore: bump eslint",
            },
            {
                "sha": "eee3333ffff",
                "message": "VFA-99: work for the next cut",
                "subject": "VFA-99: work for the next cut",
            },
        ],
    )
    assert report["needs_confirm"] is True
    assert [row["key"] for row in report["matched"]] == ["VFA-48"]
    assert report["missing_from_git"] == []
    extras = [row["subject"] for row in report["extra_commits"]]
    assert "chore: bump eslint" in extras
    assert any("VFA-99" in row["reason"] for row in report["extra_commits"])
    assert "VFA-48" in report["text"]
    assert "Also shipping" in report["text"]


def test_git_reconcile_matches_cut_ticket_via_sha_in_description():
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    cut = store.create_ticket(
        board["board_id"],
        title="Add cherry-pick hotfix workflow for staging → main",
        user_id="dev-user",
        key="VFA-55",
        fix_version="0.2.2",
        status="Final approval (manual)",
        description="Already on staging (commit 2b45d00).",
    )
    report = format_git_reconcile_report(
        project_key="VFA",
        version="0.2.2",
        in_cut=[cut],
        compared=["deploy-backend-abc → staging"],
        commits=[
            {
                "sha": "2b45d003ea32204b73c935efa4d8cd5ad92bb1e6",
                "message": "Add cherry-pick hotfix workflow so Bigas can land staging fixes on main.",
                "subject": "Add cherry-pick hotfix workflow so Bigas can land staging fixes on main.",
            }
        ],
    )
    assert [row["key"] for row in report["matched"]] == ["VFA-55"]
    assert report["missing_from_git"] == []
    assert report["extra_commits"] == []


def test_git_reconcile_matches_unkeyed_commit_via_pr_keys():
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    cut = store.create_ticket(
        board["board_id"],
        title="Text in IOS still hard to read (headline)",
        user_id="dev-user",
        key="VFA-53",
        fix_version="0.2.2",
        status="Final approval (manual)",
    )
    report = format_git_reconcile_report(
        project_key="VFA",
        version="0.2.2",
        in_cut=[cut],
        compared=["deploy-web-abc → staging"],
        commits=[
            {
                "sha": "93b84ea11111111111111111111111111111111",
                "message": "[bigas-autofix] Use span wrappers for Gmail-safe HTML inside email headings",
                "subject": "[bigas-autofix] Use span wrappers for Gmail-safe HTML inside email headings",
                "pr_keys": ["VFA-53"],
            }
        ],
    )
    assert [row["key"] for row in report["matched"]] == ["VFA-53"]
    assert report["missing_from_git"] == []
    assert report["extra_commits"] == []


def test_enrich_commits_attaches_pr_keys(monkeypatch):
    class FakeClient:
        def list_pulls_for_commit(self, owner, repo, sha):
            assert owner == "mckort"
            assert repo == "vcfieldassistant"
            return [
                {
                    "title": "VFA-53: Fix meeting notes email headline contrast",
                    "body": "",
                    "head": {"ref": "fix/vfa-53-ios-headline"},
                }
            ]

    monkeypatch.setattr(
        "bigas.resources.devops.prepare._github_client",
        lambda: FakeClient(),
    )
    commits = [
        {
            "sha": "93b84ea11111111111111111111111111111111",
            "message": "[bigas-autofix] Use span wrappers",
            "subject": "[bigas-autofix] Use span wrappers",
        },
        {
            "sha": "46c103b11111111111111111111111111111111",
            "message": "VFA-53: Fix meeting notes email headline contrast",
            "subject": "VFA-53: Fix meeting notes email headline contrast",
        },
    ]
    enriched = _enrich_commits_with_pr_keys(
        project_key="VFA",
        repo="mckort/vcfieldassistant",
        commits=commits,
    )
    assert enriched[0]["pr_keys"] == ["VFA-53"]
    assert enriched[1]["pr_keys"] == ["VFA-53"]


def test_enrich_commits_keeps_every_pr_key(monkeypatch):
    class FakeClient:
        def list_pulls_for_commit(self, owner, repo, sha):
            return [
                {
                    "title": "Release 0.75.0: merge staging-0.75.0 into main (VFA-215, VFA-216)",
                    "body": "Cut tickets: VFA-215 and VFA-216.",
                    "head": {"ref": "staging-0.75.0"},
                }
            ]

    monkeypatch.setattr(
        "bigas.resources.devops.prepare._github_client",
        lambda: FakeClient(),
    )
    enriched = _enrich_commits_with_pr_keys(
        project_key="VFA",
        repo="mckort/vcfieldassistant",
        commits=[
            {
                "sha": "73f074b178e7c5c88512673196903696248ff15a",
                "message": "Release 0.75.0: merge staging-0.75.0 into main (VFA-215)",
                "subject": "Release 0.75.0: merge staging-0.75.0 into main (VFA-215)",
            }
        ],
    )
    assert enriched[0]["pr_keys"] == ["VFA-215", "VFA-216"]


def test_enrich_commits_looks_up_keyless_messages_first(monkeypatch):
    seen = []

    class FakeClient:
        def list_pulls_for_commit(self, owner, repo, sha):
            seen.append(sha)
            body = "Fixes VFA-99" if sha == "keyless-late" else ""
            return [{"title": "pull", "body": body, "head": {"ref": "main"}}]

    monkeypatch.setattr(
        "bigas.resources.devops.prepare._github_client",
        lambda: FakeClient(),
    )
    keyed = [
        {
            "sha": f"keyed{index:02d}",
            "message": "VFA-1: already named",
            "subject": "VFA-1: already named",
        }
        for index in range(20)
    ]
    keyless = {
        "sha": "keyless-late",
        "message": "[bigas-autofix] no ticket in the message",
        "subject": "[bigas-autofix] no ticket in the message",
    }
    original = keyed + [keyless]
    enriched = _enrich_commits_with_pr_keys(
        project_key="VFA",
        repo="mckort/vcfieldassistant",
        commits=original,
        max_lookups=20,
    )
    assert seen[0] == "keyless-late"
    assert len(seen) == 20
    assert [row["sha"] for row in enriched] == [row["sha"] for row in original]
    assert enriched[-1]["pr_keys"] == ["VFA-99"]


def test_enrich_commits_reuses_pulls_for_duplicate_sha(monkeypatch):
    calls = []

    class FakeClient:
        def list_pulls_for_commit(self, owner, repo, sha):
            calls.append(sha)
            return [
                {
                    "title": "VFA-53: Fix headline",
                    "body": "",
                    "head": {"ref": "fix/vfa-53"},
                }
            ]

    monkeypatch.setattr(
        "bigas.resources.devops.prepare._github_client",
        lambda: FakeClient(),
    )
    commit = {
        "sha": "abc123def456",
        "message": "[bigas-autofix] no key",
        "subject": "[bigas-autofix] no key",
    }
    enriched = _enrich_commits_with_pr_keys(
        project_key="VFA",
        repo="mckort/vcfieldassistant",
        commits=[dict(commit), dict(commit)],
        max_lookups=1,
    )
    assert calls == ["abc123def456"]
    assert enriched[0]["pr_keys"] == ["VFA-53"]
    assert enriched[1]["pr_keys"] == ["VFA-53"]


def test_git_reconcile_matches_both_keys_beside_deploy_tag():
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    first = store.create_ticket(
        board["board_id"],
        title="Move the board card when a pull request merges",
        user_id="dev-user",
        key="VFA-215",
        fix_version="0.75.0",
        status="Final approval (manual)",
    )
    second = store.create_ticket(
        board["board_id"],
        title="Keep living analysis progress visible",
        user_id="dev-user",
        key="VFA-216",
        fix_version="0.75.0",
        status="Final approval (manual)",
    )
    message = (
        "Release 0.75.0: merge staging-0.75.0 into main (VFA-215, VFA-216)\n\n"
        "Record that the reusable workflow SHA is mckort/bigas tag "
        "deploy-app-20261014-123106-8fcab1a."
    )
    report = format_git_reconcile_report(
        project_key="VFA",
        version="0.75.0",
        in_cut=[first, second],
        compared=["deploy-backend-abc → main"],
        commits=[
            {
                "sha": "73f074b178e7c5c88512673196903696248ff15a",
                "message": message,
                "subject": message.split("\n", 1)[0],
            }
        ],
    )
    assert [row["key"] for row in report["matched"]] == ["VFA-215", "VFA-216"]
    assert report["missing_from_git"] == []


def test_git_reconcile_flags_cut_ticket_missing_from_git():
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    cut = store.create_ticket(
        board["board_id"],
        title="Not actually merged",
        user_id="dev-user",
        key="VFA-48",
        fix_version="0.1.0",
        status="Final approval (manual)",
    )
    report = format_git_reconcile_report(
        project_key="VFA",
        version="0.1.0",
        in_cut=[cut],
        compared=["deploy-web-abc → staging"],
        commits=[
            {
                "sha": "fff4444aaaa",
                "message": "docs: update readme",
                "subject": "docs: update readme",
            }
        ],
    )
    assert report["needs_confirm"] is True
    assert [t.get("key") for t in report["missing_from_git"]] == ["VFA-48"]
    assert "not in git" in report["text"]


def test_git_reconcile_skips_match_when_compare_fails():
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    cut = store.create_ticket(
        board["board_id"],
        title="Show last API activity",
        user_id="dev-user",
        key="VFA-48",
        fix_version="0.1.0",
        status="Final approval (manual)",
    )
    report = format_git_reconcile_report(
        project_key="VFA",
        version="0.1.0",
        in_cut=[cut],
        commits=[],
        errors=["GitHub auth failed"],
    )
    assert report["needs_confirm"] is True
    assert report["missing_from_git"] == []
    assert "Skipping ticket" in report["text"]


def _low_risk(**kwargs):
    return {
        "status": "ok",
        "summary": "Compared prod → main. No risky files.",
        "risk_level": "low",
        "findings": {},
        "repo": "mckort/vcfieldassistant",
        "head_ref": "main",
        "total_files_changed": 0,
        "site_urls": ["https://vcfieldassistant.com"],
    }


def _high_risk(**kwargs):
    return {
        **_low_risk(),
        "risk_level": "high",
        "summary": "Compared prod → main. Warnings: 1 database migration.",
        "findings": {"database_migration": ["db/migrations/002.sql"]},
    }


def test_prepare_asks_when_open_tickets_even_if_low_risk(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    store.create_ticket(
        board["board_id"],
        title="Open work",
        user_id="dev-user",
        key="VFA-9",
        fix_version="0.1.0",
        status="To Do",
    )
    create_release("VFA", name="0.1.0")

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    triggered = {"called": False}

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _low_risk)
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: triggered.update(called=True) or {},
    )

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.1.0",
    )
    assert triggered["called"] is False
    assert result["status"] == "complete"
    pending = chat.get_thread(thread["thread_id"]).get("pending_deploy")
    assert pending and pending.get("kind") == "prepare"
    assert pending.get("version") == "0.1.0"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "VFA-9" in blob
    assert "yes" in blob.lower()


def test_prepare_promotes_open_ticket_already_in_git(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    shipped = store.create_ticket(
        board["board_id"],
        title="Keep a dismissed forecast alert",
        user_id="dev-user",
        key="VFA-211",
        fix_version="0.1.0",
        status="To Do",
    )
    create_release("VFA", name="0.1.0")

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _low_risk)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.list_shipping_commits",
        lambda **kwargs: {
            "repo": "mckort/vcfieldassistant",
            "commits": [
                {
                    "sha": "abc1234deadbeef",
                    "message": "VFA-211: Keep a dismissed forecast alert until the variance changes",
                    "subject": "VFA-211: Keep a dismissed forecast alert until the variance changes",
                }
            ],
            "compared": ["deploy-backend-old → main"],
            "truncated": False,
            "errors": [],
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: {},
    )

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.1.0",
    )
    assert result["status"] == "complete"
    updated = store.get_ticket(shipped["ticket_id"])
    assert updated["status"] == "Final approval (manual)"
    assert updated["fix_version"] == "0.1.0"
    pending = chat.get_thread(thread["thread_id"]).get("pending_deploy")
    assert pending.get("open_ticket_keys") == []
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "Moved **VFA-211** to Final approval" in blob
    assert "would be left out" not in blob


def test_prepare_asks_on_medium_risk(monkeypatch):
    create_release("VFA", name="0.1.0")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    triggered = {"called": False}

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _high_risk)
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: triggered.update(called=True) or {},
    )

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.1.0",
    )
    assert triggered["called"] is False
    assert result["status"] == "complete"
    pending = chat.get_thread(thread["thread_id"]).get("pending_deploy")
    assert pending and pending["risk_level"] == "high"
    assert isinstance(pending.get("risk"), dict)
    assert pending["risk"]["risk_level"] == "high"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "high" in blob.lower()
    assert (
        "risk level is **high** because this deploy changes the database "
        "(`db/migrations/002.sql`)"
        in blob
    )


def test_prepare_keeps_rationale_sentence_out_of_reason_join(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    store.create_ticket(
        board["board_id"],
        title="Open work",
        user_id="dev-user",
        key="VFA-9",
        fix_version="0.1.0",
        status="To Do",
    )
    create_release("VFA", name="0.1.0")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")

    def _rationale_risk(**kwargs):
        return {
            **_high_risk(),
            "risk_rationale": "UI path heuristic.",
        }

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.check_deployment_risk",
        _rationale_risk,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: {},
    )

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.1.0",
    )
    assert result["status"] == "complete"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert (
        "Prepare is ready, but risk level is **high**. UI path heuristic. "
        "**1 open ticket(s)** would be left out. Reply **yes** to deploy `main`, "
        "or **no** to cancel."
        in blob
    )
    assert "heuristic. and" not in blob
    assert "heuristic.." not in blob


def test_prepare_asks_when_final_approval_matches_git(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    store.create_ticket(
        board["board_id"],
        title="Show last API activity",
        user_id="dev-user",
        key="VFA-48",
        fix_version="0.1.0",
        status="Final approval (manual)",
    )
    create_release("VFA", name="0.1.0")

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    triggered = {"called": False}

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _low_risk)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.list_shipping_commits",
        lambda **kwargs: {
            "commits": [
                {
                    "sha": "abc1234deadbeef",
                    "message": "VFA-48: Show last API activity per organization in admin",
                    "subject": "VFA-48: Show last API activity per organization in admin",
                }
            ],
            "compared": ["deploy-backend-old → staging"],
            "truncated": False,
            "errors": [],
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: triggered.update(called=True, ref=kwargs.get("ref"))
        or {
            "status": "ok",
            "summary": "Triggered 1 workflow(s).",
            "repo": "mckort/vcfieldassistant",
            "ref": "main",
            "triggered": [
                {"workflow": "deploy-backend.yml", "run_id": 46, "html_url": "https://x"}
            ],
            "errors": [],
            "site_urls": ["https://vcfieldassistant.com"],
        },
    )

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.1.0",
    )
    assert triggered["called"] is False
    assert result["status"] == "complete"
    pending = chat.get_thread(thread["thread_id"]).get("pending_deploy")
    assert pending and pending.get("kind") == "prepare"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "VFA-48" in blob
    assert "In this cut and in git" in blob
    assert "yes" in blob.lower()
    assert "Starting deploy" not in blob


def test_prepare_asks_when_extra_commits_lack_tickets(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    store.create_ticket(
        board["board_id"],
        title="Show last API activity",
        user_id="dev-user",
        key="VFA-48",
        fix_version="0.1.0",
        status="Final approval (manual)",
    )
    create_release("VFA", name="0.1.0")

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    triggered = {"called": False}

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _low_risk)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.list_shipping_commits",
        lambda **kwargs: {
            "commits": [
                {
                    "sha": "abc1234deadbeef",
                    "message": "VFA-48: Show last API activity",
                    "subject": "VFA-48: Show last API activity",
                },
                {
                    "sha": "fff9999cafebabe",
                    "message": "chore: leftover from another branch",
                    "subject": "chore: leftover from another branch",
                },
            ],
            "compared": ["deploy-web-old → staging"],
            "truncated": False,
            "errors": [],
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: triggered.update(called=True) or {},
    )

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.1.0",
    )
    assert triggered["called"] is False
    assert result["status"] == "complete"
    pending = chat.get_thread(thread["thread_id"]).get("pending_deploy")
    assert pending and pending.get("extra_commit_count") == 1
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "chore: leftover" in blob
    assert "yes" in blob.lower()


def test_prepare_asks_when_git_compare_fails(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    store.create_ticket(
        board["board_id"],
        title="Show last API activity",
        user_id="dev-user",
        key="VFA-48",
        fix_version="0.1.0",
        status="Final approval (manual)",
    )
    create_release("VFA", name="0.1.0")

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    triggered = {"called": False}

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _low_risk)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.list_shipping_commits",
        lambda **kwargs: (_ for _ in ()).throw(RuntimeError("GitHub auth failed")),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: triggered.update(called=True) or {},
    )

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.1.0",
    )
    assert triggered["called"] is False
    assert result["status"] == "complete"
    pending = chat.get_thread(thread["thread_id"]).get("pending_deploy")
    assert pending and pending.get("kind") == "prepare"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "Skipping ticket" in blob
    assert "yes" in blob.lower()


def test_git_reconcile_truncates_missing_list():
    in_cut = [
        {
            "key": f"VFA-{idx}",
            "title": f"Ticket {idx}",
            "status": "Done",
        }
        for idx in range(25)
    ]
    report = format_git_reconcile_report(
        project_key="VFA",
        version="0.1.0",
        in_cut=in_cut,
        compared=["deploy-web-abc → staging"],
        commits=[],
    )
    assert report["needs_confirm"] is True
    assert len(report["missing_from_git"]) == 25
    assert "…and 5 more" in report["text"]


def test_prepare_asks_on_low_risk_without_open_tickets(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    store.create_ticket(
        board["board_id"],
        title="Done feature",
        user_id="dev-user",
        key="VFA-10",
        fix_version="0.1.0",
        status="Done",
    )
    create_release("VFA", name="0.1.0")

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    triggered = {"called": False, "ref": None}

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _low_risk)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.list_shipping_commits",
        lambda **kwargs: {
            "commits": [
                {
                    "sha": "abc1234deadbeef",
                    "message": "VFA-10: Done feature",
                    "subject": "VFA-10: Done feature",
                }
            ],
            "compared": ["deploy-backend-old → staging"],
            "truncated": False,
            "errors": [],
        },
    )

    def _trigger(**kwargs):
        triggered["called"] = True
        triggered["ref"] = kwargs.get("ref")
        return {
            "status": "ok",
            "summary": "Triggered 1 workflow(s).",
            "repo": "mckort/vcfieldassistant",
            "ref": "main",
            "triggered": [
                {"workflow": "deploy-backend.yml", "run_id": 44, "html_url": "https://x"}
            ],
            "errors": [],
            "site_urls": ["https://vcfieldassistant.com"],
        }

    monkeypatch.setattr("bigas.resources.devops.pipeline.trigger_deployment", _trigger)

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.1.0",
    )
    assert triggered["called"] is False
    assert result["status"] == "complete"
    pending = chat.get_thread(thread["thread_id"]).get("pending_deploy")
    assert pending and pending.get("kind") == "prepare"
    assert pending.get("version") == "0.1.0"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "yes" in blob.lower()
    assert "Starting deploy" not in blob


def test_prepare_confirm_deploys_main(monkeypatch):
    create_release("VFA", name="0.1.0")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    risk_calls = {"n": 0}
    stored_risk = _low_risk()
    stored_risk["head_ref"] = "main"

    def _count_risk(**kwargs):
        risk_calls["n"] += 1
        return stored_risk

    chat.patch_thread(
        thread["thread_id"],
        pending_deploy={
            "kind": "prepare",
            "project_key": "VFA",
            "version": "0.1.0",
            "risk_level": "high",
            "repo": "mckort/vcfieldassistant",
            "head_ref": "main",
            "risk": stored_risk,
            "open_ticket_keys": ["VFA-9"],
        },
    )

    monkeypatch.setattr("bigas.resources.devops.pipeline.check_deployment_risk", _count_risk)

    def _trigger(**kwargs):
        return {
            "status": "ok",
            "summary": "Triggered 1 workflow(s).",
            "repo": "mckort/vcfieldassistant",
            "ref": kwargs.get("ref") or "main",
            "triggered": [
                {"workflow": "deploy-backend.yml", "run_id": 55, "html_url": "https://x"}
            ],
            "errors": [],
            "site_urls": [],
        }

    monkeypatch.setattr("bigas.resources.devops.pipeline.trigger_deployment", _trigger)

    assert should_run_deploy_pipeline("ja", thread["thread_id"]) is True
    result = run_chat_deploy_pipeline(thread_id=thread["thread_id"], user_message="ja")
    assert result["status"] == "in_progress"
    assert risk_calls["n"] == 0
    poll = chat.get_thread(thread["thread_id"]).get("pending_deploy_poll")
    assert poll and poll.get("release_version") == "0.1.0"
    assert poll.get("ref") == "main"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "Deploy VFA 0.1.0" in blob
    assert "deploy-backend.yml #55" in blob
    assert "🔎 **Pre-check:**" not in blob


def test_prepare_yes_wins_over_leftover_release_notes(monkeypatch):
    create_release("VFA", name="0.2.0")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    chat.patch_thread(
        thread["thread_id"],
        pending_deploy={
            "kind": "prepare",
            "project_key": "VFA",
            "version": "0.2.0",
            "risk_level": "low",
            "repo": "mckort/vcfieldassistant",
        },
        pending_release_notes={
            "project_key": "VFA",
            "version": "0.1.0",
            "social": {"x": "Release 0.1.0 is here!"},
            "blog_markdown": "Old 0.1.0 blog",
        },
    )
    x_called = {"called": False}

    class _FakeX:
        def generate(self, **kwargs):
            x_called["called"] = True
            return {"posts": []}

    monkeypatch.setattr("bigas.resources.devops.pipeline.check_deployment_risk", _low_risk)
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: {
            "status": "ok",
            "summary": "Triggered 1 workflow(s).",
            "repo": "mckort/vcfieldassistant",
            "ref": "main",
            "triggered": [
                {
                    "workflow": "deploy-backend.yml",
                    "run_id": 77,
                    "html_url": "https://github.com/mckort/vcfieldassistant/actions/runs/77",
                }
            ],
            "errors": [],
            "site_urls": ["https://vcfieldassistant.com"],
        },
    )
    monkeypatch.setattr("bigas.resources.product.x_posts.service.XPostsService", _FakeX)

    result = run_chat_deploy_pipeline(thread_id=thread["thread_id"], user_message="yes")
    assert result["status"] == "in_progress"
    assert x_called["called"] is False
    state = chat.get_thread(thread["thread_id"])
    assert state.get("pending_release_notes") is None
    poll = state.get("pending_deploy_poll")
    assert poll and poll.get("release_version") == "0.2.0"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "Deploy VFA 0.2.0" in blob
    assert "Release 0.1.0 is here" not in blob
    assert "New X post drafts" not in blob


def test_prepare_start_clears_leftover_release_notes(monkeypatch):
    create_release("VFA", name="0.2.0")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    chat.patch_thread(
        thread["thread_id"],
        pending_release_notes={
            "project_key": "VFA",
            "version": "0.1.0",
            "social": {"x": "Release 0.1.0 is here!"},
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _low_risk)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.list_shipping_commits",
        lambda **kwargs: {"commits": [], "compared": [], "truncated": False, "errors": []},
    )

    run_prepare_deploy(thread_id=thread["thread_id"], user_message="prepare deploy VFA 0.2.0")
    state = chat.get_thread(thread["thread_id"])
    assert state.get("pending_release_notes") is None
    pending = state.get("pending_deploy")
    assert pending and pending.get("version") == "0.2.0"


def test_list_shortcut_projects_only_deploy_targets(monkeypatch):
    monkeypatch.setenv("JIRA_PROJECT_KEYS", "VFA,WAYW,BIG")
    monkeypatch.setenv(
        "BIGAS_DEPLOY_WORKFLOW_MAP",
        "VFA:deploy-backend.yml,deploy-web.yml|BIG:deploy.yml",
    )
    monkeypatch.setenv(
        "BIGAS_JIRA_PROJECT_REPO_MAP",
        "VFA:mckort/vcfieldassistant,WAYW:mckort/roadpal,BIG:mckort/bigas",
    )
    from bigas.resources.devops.prepare import list_shortcut_projects

    keys = [item["key"] for item in list_shortcut_projects()]
    assert keys == ["VFA", "BIG"]
    assert "WAYW" not in keys


def test_release_review_launches_autofix_for_leftover_nits(monkeypatch):
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    merged = {"called": False}

    class _FakeGH:
        def get_pull_request(self, owner, repo, pr_number):
            return {
                "html_url": "https://github.com/mckort/vcfieldassistant/pull/210",
                "merged": False,
                "draft": False,
            }

        def get_pr_diff(self, owner, repo, pr_number):
            return "diff --git a/x b/x\n+"

        def post_or_update_pr_comment(self, **kwargs):
            return {"html_url": "https://github.com/mckort/vcfieldassistant/pull/210#issuecomment-1"}

        def list_pr_commit_messages(self, owner, repo, pr_number):
            return []

        def merge_pull_request(self, *args, **kwargs):
            merged["called"] = True

    class _FakeReview:
        def review(self, **kwargs):
            from bigas.llm.usage import TokenUsage
            from bigas.resources.cto.pr_review.service import PRReviewResult

            return PRReviewResult(
                text=(
                    "### Blockers\nNone.\n\n### Important\nNone.\n\n"
                    "### Minor\n- Leftover nit.\n\nReady to merge.\n"
                ),
                model="test",
                usage=TokenUsage(prompt_tokens=1, candidates_tokens=1, total_tokens=2),
            )

    class _FakeAutofix:
        def run(self, **kwargs):
            return {
                "launched": True,
                "agent_id": "bc-1",
                "agent_url": "https://cursor.com/agents/bc-1",
                "run_id": "run-1",
            }

    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.github_client.GitHubPRCommentClient",
        lambda *args, **kwargs: _FakeGH(),
    )
    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.service.PRReviewService",
        lambda *args, **kwargs: _FakeReview(),
    )
    monkeypatch.setattr(
        "bigas.resources.cto.autofix.service.AutofixService",
        lambda *args, **kwargs: _FakeAutofix(),
    )

    result = review_and_merge_release_pr(
        repo="mckort/vcfieldassistant",
        pr_number=210,
        thread_id=thread["thread_id"],
        project_key="VFA",
        version="0.3.0",
    )
    assert result["status"] == "polling"
    assert merged["called"] is False
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "leftover minor findings" in blob.lower()
    assert "autofix agent running" in blob.lower()
    poll = chat.get_thread(thread["thread_id"]).get("pending_prepare_poll") or {}
    assert poll.get("phase") == "autofix"
    assert poll.get("pr_url") == "https://github.com/mckort/vcfieldassistant/pull/210"
    assert poll.get("agent_url") == "https://cursor.com/agents/bc-1"
    assert poll.get("agent_id") == "bc-1"


def test_release_review_merges_leftover_nits_after_two_minor_autofix_rounds(monkeypatch):
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    merged = {"called": False}
    nit_review = (
        "### Blockers\nNone.\n\n### Important\nNone.\n\n"
        "### Minor\n- Leftover nit.\n\nReady to merge.\n"
    )

    class _FakeGH:
        def get_pull_request(self, owner, repo, pr_number):
            return {
                "html_url": "https://github.com/mckort/vcfieldassistant/pull/212",
                "merged": False,
                "draft": False,
            }

        def get_pr_diff(self, owner, repo, pr_number):
            return "diff --git a/x b/x\n+"

        def post_or_update_pr_comment(self, **kwargs):
            return {"html_url": "https://github.com/mckort/vcfieldassistant/pull/212#issuecomment-1"}

        def get_marked_comment_body(self, **kwargs):
            return nit_review

        def count_autofix_rounds(self, owner, repo, pr_number):
            return 2, 2

        def merge_pull_request(self, *args, **kwargs):
            merged["called"] = True

    class _FakeReview:
        def review(self, **kwargs):
            from bigas.llm.usage import TokenUsage
            from bigas.resources.cto.pr_review.service import PRReviewResult

            return PRReviewResult(
                text=nit_review,
                model="test",
                usage=TokenUsage(prompt_tokens=1, candidates_tokens=1, total_tokens=2),
            )

    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.github_client.GitHubPRCommentClient",
        lambda *args, **kwargs: _FakeGH(),
    )
    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.service.PRReviewService",
        lambda *args, **kwargs: _FakeReview(),
    )
    result = review_and_merge_release_pr(
        repo="mckort/vcfieldassistant",
        pr_number=212,
        thread_id=thread["thread_id"],
        project_key="VFA",
        version="0.3.0",
        cut_keys=["VFA-1"],
    )
    assert result["status"] == "merged"
    assert merged["called"] is True
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "merged release pr" in blob.lower()


def test_release_review_merges_when_review_is_clean(monkeypatch):
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    merged = {"called": False}
    clean_review = (
        "### Blockers\nNone.\n\n### Important\nNone.\n\n"
        "### Minor\nNone.\n\nReady to merge.\n"
    )

    class _FakeGH:
        def get_pull_request(self, owner, repo, pr_number):
            return {
                "html_url": "https://github.com/mckort/vcfieldassistant/pull/211",
                "merged": False,
                "draft": False,
            }

        def get_pr_diff(self, owner, repo, pr_number):
            return "diff --git a/x b/x\n+"

        def post_or_update_pr_comment(self, **kwargs):
            return {"html_url": "https://github.com/mckort/vcfieldassistant/pull/211#issuecomment-1"}

        def get_marked_comment_body(self, **kwargs):
            return clean_review

        def merge_pull_request(self, *args, **kwargs):
            merged["called"] = True

    class _FakeReview:
        def review(self, **kwargs):
            from bigas.llm.usage import TokenUsage
            from bigas.resources.cto.pr_review.service import PRReviewResult

            return PRReviewResult(
                text=clean_review,
                model="test",
                usage=TokenUsage(prompt_tokens=1, candidates_tokens=1, total_tokens=2),
            )

    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.github_client.GitHubPRCommentClient",
        lambda *args, **kwargs: _FakeGH(),
    )
    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.service.PRReviewService",
        lambda *args, **kwargs: _FakeReview(),
    )

    result = review_and_merge_release_pr(
        repo="mckort/vcfieldassistant",
        pr_number=211,
        thread_id=thread["thread_id"],
        project_key="VFA",
        version="0.3.0",
        cut_keys=["VFA-1"],
    )
    assert result["status"] == "merged"
    assert merged["called"] is True
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "not ready to merge" not in blob.lower()
    assert "merged release pr" in blob.lower()


def test_compare_ahead_count_uses_commits_and_files():
    assert compare_ahead_count({"ahead_by": 3}) == 3
    assert compare_ahead_count({"ahead_by": 0, "total_commits": 7}) == 7
    assert compare_ahead_count({"ahead_by": 0, "commits": [{}, {}]}) == 2
    assert compare_ahead_count({"ahead_by": 0, "files": [{"filename": "a.py"}]}) == 1
    assert compare_ahead_count({}) == 0


def test_release_pr_copy_includes_cut_keys():
    keys = ["VFA-56", "VFA-53"]
    title = release_pr_title("0.2.3", "staging", "main", keys)
    assert title.startswith("Release 0.2.3: merge staging into main")
    assert "VFA-56" in title
    body = release_pr_body("VFA", "0.2.3", "staging", "main", keys)
    assert "VFA-56" in body
    assert "VFA-53" in body
    assert release_commit_title("0.2.3", keys) == (
        "Release 0.2.3: merge into main (VFA-56, VFA-53)"
    )


def test_autofix_skip_when_pr_already_merged_continues(monkeypatch):
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    continued = {}

    class _FakeAutofix:
        def run(self, **kwargs):
            return {
                "skipped": True,
                "reason": "pr_already_merged",
                "pr_url": "https://github.com/mckort/vcfieldassistant/pull/200",
            }

    monkeypatch.setattr(
        "bigas.resources.cto.autofix.service.AutofixService",
        _FakeAutofix,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.review_and_merge_release_pr",
        lambda **kwargs: continued.update(kwargs) or {"status": "merged", **kwargs},
    )

    result = _launch_autofix_and_poll(
        repo="mckort/vcfieldassistant",
        pr_number=200,
        pr_url="https://github.com/mckort/vcfieldassistant/pull/200",
        review_body="needs a small fix",
        thread_id=thread["thread_id"],
        project_key="VFA",
        version="0.2.3",
        reason="review needs fixes",
        cut_keys=["VFA-56"],
    )
    assert result["status"] == "merged"
    assert continued["pr_number"] == 200
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "Handle the release PR manually" not in blob


def test_autofix_skip_when_merged_with_findings_does_not_continue(monkeypatch):
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    continued = {"called": False}

    class _FakeAutofix:
        def run(self, **kwargs):
            return {
                "skipped": True,
                "reason": "pr_already_merged",
                "pr_url": "https://github.com/mckort/vcfieldassistant/pull/200",
            }

    monkeypatch.setattr(
        "bigas.resources.cto.autofix.service.AutofixService",
        _FakeAutofix,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.review_and_merge_release_pr",
        lambda **kwargs: continued.update(called=True) or {"status": "merged"},
    )

    result = _launch_autofix_and_poll(
        repo="mckort/vcfieldassistant",
        pr_number=200,
        pr_url="https://github.com/mckort/vcfieldassistant/pull/200",
        review_body=(
            "### Blockers\nNone.\n\n"
            "### Important\n- False-positive shareholder match.\n\n"
            "### Minor\nNone.\n"
        ),
        thread_id=thread["thread_id"],
        project_key="VFA",
        version="0.60.0",
        reason="actionable findings in review",
        cut_keys=["VFA-184"],
    )
    assert result["status"] == "failed"
    assert continued["called"] is False
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "will not treat that as a clean review" in blob.lower()


def test_release_merge_waits_while_actions_review_is_running(monkeypatch):
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    merged = {"called": False}

    class _FakeGH:
        def get_pull_request(self, owner, repo, pr_number):
            return {
                "html_url": "https://github.com/mckort/vcfieldassistant/pull/407",
                "merged": False,
                "draft": False,
                "head": {"sha": "abc123", "ref": "staging-0.60.0"},
            }

        def get_pr_diff(self, owner, repo, pr_number):
            return "diff --git a/x b/x\n+"

        def post_or_update_pr_comment(self, **kwargs):
            return {"html_url": "https://github.com/mckort/vcfieldassistant/pull/407#issuecomment-1"}

        def pull_request_review_workflow_running(self, owner, repo, pr_number):
            return True

        def merge_pull_request(self, *args, **kwargs):
            merged["called"] = True

    class _FakeReview:
        def review(self, **kwargs):
            from bigas.llm.usage import TokenUsage
            from bigas.resources.cto.pr_review.service import PRReviewResult

            return PRReviewResult(
                text=(
                    "### Blockers\nNone.\n\n### Important\nNone.\n\n"
                    "### Minor\nNone.\n\nReady to merge.\n"
                ),
                model="test",
                usage=TokenUsage(prompt_tokens=1, candidates_tokens=1, total_tokens=2),
            )

    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.github_client.GitHubPRCommentClient",
        lambda *args, **kwargs: _FakeGH(),
    )
    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.service.PRReviewService",
        lambda *args, **kwargs: _FakeReview(),
    )

    result = review_and_merge_release_pr(
        repo="mckort/vcfieldassistant",
        pr_number=407,
        thread_id=thread["thread_id"],
        project_key="VFA",
        version="0.60.0",
        cut_keys=["VFA-184"],
    )
    assert result["status"] == "polling"
    assert merged["called"] is False


def test_wait_merge_cancels_auto_merge_when_actions_review_still_running(monkeypatch):
    from datetime import datetime, timezone

    from bigas.resources.devops.prepare import set_prepare_poll

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    disabled = {"called": False}

    class _FakeGH:
        def get_pull_request(self, owner, repo, pr_number):
            return {
                "html_url": "https://github.com/mckort/vcfieldassistant/pull/682",
                "merged": False,
                "draft": False,
                "head": {"sha": "abc123", "ref": "staging-0.141.0"},
            }

        def pull_request_review_workflow_running(self, owner, repo, pr_number):
            return True

        def disable_pull_request_auto_merge(self, owner, repo, pr_number):
            disabled["called"] = True
            return {"disabled": True}

        def get_marked_comment_body(self, **kwargs):
            return (
                "### Blockers\nNone.\n\n### Important\nNone.\n\n"
                "### Minor\nNone.\n\nReady to merge.\n"
            )

    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.github_client.GitHubPRCommentClient",
        lambda *args, **kwargs: _FakeGH(),
    )

    set_prepare_poll(
        thread["thread_id"],
        {
            "phase": "wait_merge",
            "repo": "mckort/vcfieldassistant",
            "pr_number": 682,
            "pr_url": "https://github.com/mckort/vcfieldassistant/pull/682",
            "project_key": "VFA",
            "version": "0.141.0",
            "cut_keys": ["VFA-374"],
            "started_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    result = poll_prepare_followup(thread["thread_id"], project_key="VFA")
    assert result["status"] == "polling"
    assert disabled["called"] is True
    poll = chat.get_thread(thread["thread_id"]).get("pending_prepare_poll") or {}
    assert poll.get("phase") == "wait_review_workflow"


def test_wait_merge_cancels_auto_merge_and_autofixes_when_comment_gets_important(
    monkeypatch,
):
    from datetime import datetime, timezone

    from bigas.resources.devops.prepare import set_prepare_poll

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    disabled = {"called": False}
    important = (
        "### Blockers\nNone.\n\n"
        "### Important\n- Race: auto-merge before Actions review.\n\n"
        "### Minor\nNone.\n"
    )

    class _FakeGH:
        def get_pull_request(self, owner, repo, pr_number):
            return {
                "html_url": "https://github.com/mckort/vcfieldassistant/pull/682",
                "merged": False,
                "draft": False,
            }

        def pull_request_review_workflow_running(self, owner, repo, pr_number):
            return False

        def disable_pull_request_auto_merge(self, owner, repo, pr_number):
            disabled["called"] = True
            return {"disabled": True}

        def get_marked_comment_body(self, **kwargs):
            return important

    class _FakeAutofix:
        def run(self, **kwargs):
            return {
                "launched": True,
                "agent_id": "bc-race",
                "agent_url": "https://cursor.com/agents/bc-race",
                "run_id": "run-race",
            }

    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.github_client.GitHubPRCommentClient",
        lambda *args, **kwargs: _FakeGH(),
    )
    monkeypatch.setattr(
        "bigas.resources.cto.autofix.service.AutofixService",
        lambda *args, **kwargs: _FakeAutofix(),
    )

    set_prepare_poll(
        thread["thread_id"],
        {
            "phase": "wait_merge",
            "repo": "mckort/vcfieldassistant",
            "pr_number": 682,
            "pr_url": "https://github.com/mckort/vcfieldassistant/pull/682",
            "project_key": "VFA",
            "version": "0.141.0",
            "cut_keys": ["VFA-374"],
            "started_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    result = poll_prepare_followup(thread["thread_id"], project_key="VFA")
    assert result["status"] == "in_progress"
    assert result["active"] is True
    assert disabled["called"] is True
    poll = chat.get_thread(thread["thread_id"]).get("pending_prepare_poll") or {}
    assert poll.get("phase") == "autofix"
    assert poll.get("agent_id") == "bc-race"


def test_wait_merge_merged_with_important_findings_is_not_clean(monkeypatch):
    from datetime import datetime, timezone

    from bigas.resources.devops.prepare import set_prepare_poll

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    continued = {"called": False}
    important = (
        "### Blockers\nNone.\n\n"
        "### Important\n- False-positive shareholder match.\n\n"
        "### Minor\nNone.\n"
    )

    class _FakeGH:
        def get_pull_request(self, owner, repo, pr_number):
            return {
                "html_url": "https://github.com/mckort/vcfieldassistant/pull/682",
                "merged": True,
            }

        def get_marked_comment_body(self, **kwargs):
            return important

    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.github_client.GitHubPRCommentClient",
        lambda *args, **kwargs: _FakeGH(),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.continue_after_main_ready",
        lambda **kwargs: continued.update(called=True) or {"status": "complete"},
    )

    set_prepare_poll(
        thread["thread_id"],
        {
            "phase": "wait_merge",
            "repo": "mckort/vcfieldassistant",
            "pr_number": 682,
            "pr_url": "https://github.com/mckort/vcfieldassistant/pull/682",
            "project_key": "VFA",
            "version": "0.141.0",
            "cut_keys": ["VFA-374"],
            "started_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    result = poll_prepare_followup(thread["thread_id"], project_key="VFA")
    assert result["active"] is False
    assert continued["called"] is False
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "will not treat that as a clean review" in blob.lower()
    assert not chat.get_thread(thread["thread_id"]).get("pending_prepare_poll")


def test_wait_merge_without_comment_does_not_arm_merge(monkeypatch):
    """A missing marked comment must not be treated as an armed auto-merge."""
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    merged = {"called": False}
    clean = (
        "### Blockers\nNone.\n\n### Important\nNone.\n\n"
        "### Minor\nNone.\n\nReady to merge.\n"
    )

    class _FakeGH:
        def get_pull_request(self, owner, repo, pr_number):
            return {
                "html_url": "https://github.com/mckort/vcfieldassistant/pull/683",
                "merged": False,
                "draft": False,
                "head": {"sha": "abc123", "ref": "staging-0.142.0"},
            }

        def get_pr_diff(self, owner, repo, pr_number):
            return "diff --git a/x b/x\n+"

        def post_or_update_pr_comment(self, **kwargs):
            return {"html_url": "https://github.com/mckort/vcfieldassistant/pull/683#issuecomment-1"}

        def get_marked_comment_body(self, **kwargs):
            return ""

        def pull_request_review_workflow_running(self, owner, repo, pr_number):
            return False

        def merge_pull_request(self, *args, **kwargs):
            merged["called"] = True

    class _FakeReview:
        def review(self, **kwargs):
            from bigas.llm.usage import TokenUsage
            from bigas.resources.cto.pr_review.service import PRReviewResult

            return PRReviewResult(
                text=clean,
                model="test",
                usage=TokenUsage(prompt_tokens=1, candidates_tokens=1, total_tokens=2),
            )

    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.github_client.GitHubPRCommentClient",
        lambda *args, **kwargs: _FakeGH(),
    )
    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.service.PRReviewService",
        lambda *args, **kwargs: _FakeReview(),
    )

    result = review_and_merge_release_pr(
        repo="mckort/vcfieldassistant",
        pr_number=683,
        thread_id=thread["thread_id"],
        project_key="VFA",
        version="0.142.0",
    )
    assert result["status"] == "polling"
    assert merged["called"] is False
    poll = chat.get_thread(thread["thread_id"]).get("pending_prepare_poll") or {}
    assert poll.get("phase") == "wait_merge"
    assert poll.get("auto_merge_armed") is False


def test_wait_merge_arms_merge_when_review_comment_arrives(monkeypatch):
    from datetime import datetime, timezone

    from bigas.resources.cto.pr_review.github_client import GitHubMergeNotReadyError
    from bigas.resources.devops.prepare import set_prepare_poll

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    enabled = {"called": 0}
    clean = (
        "### Blockers\nNone.\n\n### Important\nNone.\n\n"
        "### Minor\nNone.\n\nReady to merge.\n"
    )

    class _FakeGH:
        def get_pull_request(self, owner, repo, pr_number):
            return {
                "html_url": "https://github.com/mckort/vcfieldassistant/pull/683",
                "merged": False,
                "draft": False,
                "head": {"sha": "abc123", "ref": "staging-0.142.0"},
            }

        def pull_request_review_workflow_running(self, owner, repo, pr_number):
            return False

        def get_marked_comment_body(self, **kwargs):
            return clean

        def count_autofix_rounds(self, owner, repo, pr_number):
            return 0, 0

        def merge_pull_request(self, *args, **kwargs):
            raise GitHubMergeNotReadyError("required checks pending")

        def enable_pull_request_auto_merge(self, owner, repo, pr_number, merge_method="squash"):
            enabled["called"] += 1
            enabled["method"] = merge_method
            return {"enabled": True}

    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.github_client.GitHubPRCommentClient",
        lambda *args, **kwargs: _FakeGH(),
    )

    started = datetime.now(timezone.utc).isoformat()
    set_prepare_poll(
        thread["thread_id"],
        {
            "phase": "wait_merge",
            "repo": "mckort/vcfieldassistant",
            "pr_number": 683,
            "pr_url": "https://github.com/mckort/vcfieldassistant/pull/683",
            "project_key": "VFA",
            "version": "0.142.0",
            "cut_keys": ["VFA-375"],
            "auto_merge_armed": False,
            "started_at": started,
        },
    )
    result = poll_prepare_followup(thread["thread_id"], project_key="VFA")
    assert result["status"] == "in_progress"
    assert result["active"] is True
    assert enabled["called"] == 1
    assert enabled["method"] == "squash"
    poll = chat.get_thread(thread["thread_id"]).get("pending_prepare_poll") or {}
    assert poll.get("phase") == "wait_merge"
    assert poll.get("auto_merge_armed") is True
    armed_at = poll.get("started_at")

    again = poll_prepare_followup(thread["thread_id"], project_key="VFA")
    assert again["status"] == "in_progress"
    assert again["active"] is True
    assert enabled["called"] == 1
    poll = chat.get_thread(thread["thread_id"]).get("pending_prepare_poll") or {}
    assert poll.get("started_at") == armed_at


def test_wait_merge_already_armed_keeps_waiting(monkeypatch):
    from datetime import datetime, timezone

    from bigas.resources.devops.prepare import set_prepare_poll

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    called = {"merge": False, "enable": False}
    clean = (
        "### Blockers\nNone.\n\n### Important\nNone.\n\n"
        "### Minor\nNone.\n\nReady to merge.\n"
    )

    class _FakeGH:
        def get_pull_request(self, owner, repo, pr_number):
            return {
                "html_url": "https://github.com/mckort/vcfieldassistant/pull/684",
                "merged": False,
                "draft": False,
                "auto_merge": {"merge_method": "squash"},
            }

        def pull_request_review_workflow_running(self, owner, repo, pr_number):
            return False

        def get_marked_comment_body(self, **kwargs):
            return clean

        def count_autofix_rounds(self, owner, repo, pr_number):
            return 0, 0

        def merge_pull_request(self, *args, **kwargs):
            called["merge"] = True

        def enable_pull_request_auto_merge(self, *args, **kwargs):
            called["enable"] = True

    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.github_client.GitHubPRCommentClient",
        lambda *args, **kwargs: _FakeGH(),
    )

    set_prepare_poll(
        thread["thread_id"],
        {
            "phase": "wait_merge",
            "repo": "mckort/vcfieldassistant",
            "pr_number": 684,
            "pr_url": "https://github.com/mckort/vcfieldassistant/pull/684",
            "project_key": "VFA",
            "version": "0.142.0",
            "cut_keys": ["VFA-376"],
            "auto_merge_armed": True,
            "started_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    result = poll_prepare_followup(thread["thread_id"], project_key="VFA")
    assert result["status"] == "in_progress"
    assert result["active"] is True
    assert called["merge"] is False
    assert called["enable"] is False


def test_wait_merge_merged_leftover_nits_after_minor_rounds_continues(monkeypatch):
    from datetime import datetime, timezone

    from bigas.resources.devops.prepare import set_prepare_poll

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    continued = {"called": False}
    nits = (
        "### Blockers\nNone.\n\n### Important\nNone.\n\n"
        "### Minor\n- Leftover nit.\n\nReady to merge.\n"
    )

    class _FakeGH:
        def get_pull_request(self, owner, repo, pr_number):
            return {
                "html_url": "https://github.com/mckort/vcfieldassistant/pull/685",
                "merged": True,
            }

        def get_marked_comment_body(self, **kwargs):
            return nits

        def count_autofix_rounds(self, owner, repo, pr_number):
            return 2, 2

    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.github_client.GitHubPRCommentClient",
        lambda *args, **kwargs: _FakeGH(),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.continue_after_main_ready",
        lambda **kwargs: continued.update(called=True) or {"status": "complete"},
    )

    set_prepare_poll(
        thread["thread_id"],
        {
            "phase": "wait_merge",
            "repo": "mckort/vcfieldassistant",
            "pr_number": 685,
            "pr_url": "https://github.com/mckort/vcfieldassistant/pull/685",
            "project_key": "VFA",
            "version": "0.142.0",
            "cut_keys": ["VFA-377"],
            "started_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    result = poll_prepare_followup(thread["thread_id"], project_key="VFA")
    assert continued["called"] is True
    assert result["status"] == "complete"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "will not treat that as a clean review" not in blob.lower()


def test_wait_merge_merged_leftover_nits_before_minor_rounds_fails(monkeypatch):
    from datetime import datetime, timezone

    from bigas.resources.devops.prepare import set_prepare_poll

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    continued = {"called": False}
    nits = (
        "### Blockers\nNone.\n\n### Important\nNone.\n\n"
        "### Minor\n- Leftover nit.\n\nReady to merge.\n"
    )

    class _FakeGH:
        def get_pull_request(self, owner, repo, pr_number):
            return {
                "html_url": "https://github.com/mckort/vcfieldassistant/pull/686",
                "merged": True,
            }

        def get_marked_comment_body(self, **kwargs):
            return nits

        def count_autofix_rounds(self, owner, repo, pr_number):
            return 1, 1

    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.github_client.GitHubPRCommentClient",
        lambda *args, **kwargs: _FakeGH(),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.continue_after_main_ready",
        lambda **kwargs: continued.update(called=True) or {"status": "complete"},
    )

    set_prepare_poll(
        thread["thread_id"],
        {
            "phase": "wait_merge",
            "repo": "mckort/vcfieldassistant",
            "pr_number": 686,
            "pr_url": "https://github.com/mckort/vcfieldassistant/pull/686",
            "project_key": "VFA",
            "version": "0.142.0",
            "cut_keys": ["VFA-378"],
            "started_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    result = poll_prepare_followup(thread["thread_id"], project_key="VFA")
    assert result["active"] is False
    assert continued["called"] is False
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "will not treat that as a clean review" in blob.lower()


def test_format_main_ship_report_lists_commits():
    text = format_main_ship_report(
        commits=[
            {
                "sha": "abc1234deadbeef",
                "subject": "Release 0.2.3: merge into main (VFA-56)",
            }
        ],
        compared=["deploy-backend-old → main"],
        files_changed=4,
    )
    assert "yes deploys this" in text
    assert "VFA-56" in text
    assert "4 file(s) changed" in text


def test_format_main_ship_report_uses_production_branch_name():
    text = format_main_ship_report(
        commits=[],
        compared=[],
        files_changed=0,
        branch="master",
    )
    assert "On `master` now" in text
    assert "No commits on `master`" in text
    assert "On `main` now" not in text


class _FakeGitHub:
    def __init__(self, *, ahead_by=7, staging_ahead=7, created=None):
        self.ahead_by = ahead_by
        self.staging_ahead = staging_ahead
        self.created = created or {
            "number": 200,
            "html_url": "https://github.com/mckort/vcfieldassistant/pull/200",
        }
        self.created_prs = []
        self.compared = []

    def compare_refs(self, owner, repo, base, head):
        self.compared.append((base, head))
        ahead = (
            self.staging_ahead
            if head == "staging" or str(head).startswith("staging-")
            else self.ahead_by
        )
        return {"ahead_by": ahead, "total_commits": ahead, "commits": [{}] * ahead}

    def find_open_pull_request(self, owner, repo, *, head, base):
        return None

    def create_pull_request(self, owner, repo, *, title, body, head, base):
        self.created_prs.append(
            {"title": title, "body": body, "head": head, "base": base}
        )
        return self.created


def test_ensure_release_opens_pr_with_cut_keys(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    store.create_ticket(
        board["board_id"],
        title="Meeting notes email still cramped",
        user_id="dev-user",
        key="VFA-56",
        fix_version="0.2.3",
        status="Final approval (manual)",
    )
    create_release("VFA", name="0.2.3")
    fake = _FakeGitHub()
    merged = {}

    monkeypatch.setattr(
        "bigas.resources.devops.prepare._project_repo",
        lambda project_key: "mckort/vcfieldassistant",
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare._branch_pair",
        lambda project_key, repo, version="": ("staging", "main"),
    )
    monkeypatch.setattr("bigas.resources.devops.prepare._github_client", lambda: fake)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.review_and_merge_release_pr",
        lambda **kwargs: merged.update(kwargs) or {"status": "merged", **kwargs},
    )

    result = ensure_release_on_main(project_key="VFA", version="0.2.3")
    assert result["status"] == "merged"
    assert fake.created_prs
    pr = fake.created_prs[0]
    assert pr["head"] == "staging"
    assert pr["base"] == "main"
    assert "VFA-56" in pr["title"]
    assert "VFA-56" in pr["body"]
    assert merged["cut_keys"] == ["VFA-56"]


def test_ensure_release_falls_back_to_staging_when_mapped_to_main(monkeypatch):
    create_release("VFA", name="0.2.3")
    fake = _FakeGitHub(ahead_by=0, staging_ahead=4)
    opened = {}

    monkeypatch.setattr(
        "bigas.resources.devops.prepare._project_repo",
        lambda project_key: "mckort/vcfieldassistant",
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare._branch_pair",
        lambda project_key, repo, version="": ("main", "main"),
    )
    monkeypatch.setattr("bigas.resources.devops.prepare._github_client", lambda: fake)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.review_and_merge_release_pr",
        lambda **kwargs: opened.update(kwargs) or {"status": "merged", **kwargs},
    )

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    result = ensure_release_on_main(
        project_key="VFA", version="0.2.3", thread_id=thread["thread_id"]
    )
    assert result["status"] == "merged"
    assert fake.created_prs[0]["head"] == "staging-0.2.3"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "staging-0.2.3" in blob
    assert "ahead" in blob


def test_ensure_release_posts_when_already_on_main(monkeypatch):
    create_release("VFA", name="0.2.3")
    fake = _FakeGitHub(ahead_by=0, staging_ahead=0)

    monkeypatch.setattr(
        "bigas.resources.devops.prepare._project_repo",
        lambda project_key: "mckort/vcfieldassistant",
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare._branch_pair",
        lambda project_key, repo, version="": ("staging", "main"),
    )
    monkeypatch.setattr("bigas.resources.devops.prepare._github_client", lambda: fake)

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    result = ensure_release_on_main(
        project_key="VFA", version="0.2.3", thread_id=thread["thread_id"]
    )
    assert result["status"] == "already_on_main"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "not ahead" in blob
    assert "staging" in blob


def test_prepare_stops_when_merge_skipped_and_cut_missing(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    store.create_ticket(
        board["board_id"],
        title="Meeting notes email still cramped",
        user_id="dev-user",
        key="VFA-56",
        fix_version="0.2.3",
        status="Final approval (manual)",
    )
    create_release("VFA", name="0.2.3")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _low_risk)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.list_shipping_commits",
        lambda **kwargs: {
            "commits": [],
            "compared": ["deploy-backend-old → main"],
            "truncated": False,
            "errors": [],
        },
    )

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.2.3",
    )
    assert result["status"] == "complete"
    state = chat.get_thread(thread["thread_id"])
    assert state.get("pending_deploy") is None
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "will not ask to deploy" in blob
    assert "On `main` now" in blob
    assert "Reply **yes**" not in blob


def test_prepare_asks_when_main_ahead_and_prior_cut_ticket_missing_from_git(monkeypatch):
    """Leftover cut ticket from a prior release must not block deploy when main ships commits."""
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    store.create_ticket(
        board["board_id"],
        title="Already shipped in prior release",
        user_id="dev-user",
        key="VFA-102",
        fix_version="0.15.0",
        status="Final approval (manual)",
    )
    store.create_ticket(
        board["board_id"],
        title="New work for this release",
        user_id="dev-user",
        key="VFA-104",
        fix_version="0.15.0",
        status="Final approval (manual)",
    )
    create_release("VFA", name="0.15.0")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _low_risk)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.list_shipping_commits",
        lambda **kwargs: {
            "commits": [
                {
                    "sha": "abc1234deadbeef",
                    "message": "VFA-104: New feature (#265)",
                    "subject": "VFA-104: New feature (#265)",
                }
            ],
            "compared": ["deploy-backend-old → main"],
            "truncated": False,
            "errors": [],
        },
    )

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.15.0",
    )
    assert result["status"] == "complete"
    pending = chat.get_thread(thread["thread_id"]).get("pending_deploy")
    assert pending and pending.get("kind") == "prepare"
    assert "VFA-102" in (pending.get("missing_from_git") or [])
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "will not ask to deploy" not in blob
    assert "cut ticket(s)** were not found in git" in blob
    assert "Reply **yes**" in blob


def test_prepare_after_merge_locks_cut_for_new_prs(monkeypatch):
    create_release("VFA", name="0.7.0", is_default=True)
    create_release("VFA", name="0.8.0")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "merged", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _low_risk)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.list_shipping_commits",
        lambda **kwargs: {
            "commits": [],
            "compared": ["deploy-web-old → main"],
            "truncated": False,
            "errors": [],
        },
    )

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.7.0",
    )
    assert result["status"] == "complete"
    item = get_release_store().get_release_by_name("VFA", "0.7.0")
    assert item["pr_locked"] is True
    assert item["released"] is False
    eight = get_release_store().get_release_by_name("VFA", "0.8.0")
    assert eight["is_default"] is True
    assert _github_locks and _github_locks[0]["version"] == "0.7.0"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "locked for new PRs (prepare started)" in blob
    assert "Only review fixes" in blob
    assert "0.8.0" in blob
    # Soft-lock already posted at start; post-merge message is skipped when already locked.
    assert "is on `main`. Locked this cut for new PRs" not in blob


def test_prepare_start_soft_locks_before_review_poll(monkeypatch):
    """New tickets must leave the cut as soon as prepare starts, before merge."""
    create_release("VFA", name="0.7.0", is_default=True)
    create_release("VFA", name="0.8.0")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {
            "status": "polling",
            "repo": "mckort/vcfieldassistant",
            "pr_number": 42,
        },
    )

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.7.0",
    )
    assert result["status"] == "in_progress"
    item = get_release_store().get_release_by_name("VFA", "0.7.0")
    assert item["pr_locked"] is True
    assert item["released"] is False
    eight = get_release_store().get_release_by_name("VFA", "0.8.0")
    assert eight["is_default"] is True
    # GitHub ruleset waits until the cut is on main so release-PR autofix can push.
    assert _github_locks == []
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "locked for new PRs (prepare started)" in blob
    assert "0.8.0" in blob


def test_prepare_already_on_main_locks_cut_for_new_prs(monkeypatch):
    create_release("VFA", name="0.7.0", is_default=True)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _low_risk)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.list_shipping_commits",
        lambda **kwargs: {
            "commits": [],
            "compared": ["deploy-web-old → main"],
            "truncated": False,
            "errors": [],
        },
    )
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.7.0",
    )
    item = get_release_store().get_release_by_name("VFA", "0.7.0")
    assert item["pr_locked"] is True
    assert _github_locks and _github_locks[0]["version"] == "0.7.0"
    nxt = get_release_store().get_release_by_name("VFA", "0.8.0")
    assert nxt and nxt["is_default"] is True
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "locked for new PRs (prepare started)" in blob


def test_prepare_compare_failed_omits_zero_file_count(monkeypatch):
    create_release("VFA", name="0.2.3")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.check_deployment_risk",
        lambda **kwargs: {
            **_low_risk(),
            "compare_failed": True,
            "total_files_changed": 0,
            "summary": "Could not diff against production; deploy workflows will still run.",
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.list_shipping_commits",
        lambda **kwargs: {
            "commits": [],
            "compared": ["deploy-web-old → main"],
            "truncated": False,
            "errors": [],
        },
    )

    run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.2.3",
    )
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "Could not diff against production" in blob
    assert "0 file(s) changed" not in blob
    assert "file(s) changed vs production" not in blob


def test_prepare_after_merge_shows_main_commits(monkeypatch):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA Board", project_key="VFA")
    store.create_ticket(
        board["board_id"],
        title="Meeting notes email still cramped",
        user_id="dev-user",
        key="VFA-56",
        fix_version="0.2.3",
        status="Final approval (manual)",
    )
    create_release("VFA", name="0.2.3")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "merged", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.check_deployment_risk",
        lambda **kwargs: {**_low_risk(), "total_files_changed": 6},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.list_shipping_commits",
        lambda **kwargs: {
            "commits": [
                {
                    "sha": "cafe1234deadbeef",
                    "message": "Release 0.2.3: merge into main (VFA-56)",
                    "subject": "Release 0.2.3: merge into main (VFA-56)",
                }
            ],
            "compared": ["deploy-web-old → main"],
            "truncated": False,
            "errors": [],
        },
    )

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.2.3",
    )
    assert result["status"] == "complete"
    pending = chat.get_thread(thread["thread_id"]).get("pending_deploy")
    assert pending and pending.get("kind") == "prepare"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "On `main` now" in blob
    assert "VFA-56" in blob
    assert "6 file(s) changed" in blob
    assert "yes" in blob.lower()


def test_prepare_requires_project_and_version():
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    result = run_prepare_deploy(thread_id=thread["thread_id"], user_message="prepare deploy")
    assert result["status"] == "complete"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "project" in blob.lower() or "VFA" in blob


def test_prepare_registers_poll_before_release_pr_wait(monkeypatch):
    create_release("VFA", name="0.1.0")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    seen = {}

    def _ensure(**kwargs):
        poll = chat.get_thread(kwargs["thread_id"]).get("pending_prepare_poll")
        seen["poll"] = dict(poll or {})
        return {"status": "already_on_main", "repo": "mckort/vcfieldassistant"}

    monkeypatch.setattr("bigas.resources.devops.prepare.ensure_release_on_main", _ensure)
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _low_risk)

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.1.0",
    )
    assert result["status"] == "complete"
    assert seen["poll"].get("phase") == "preparing"
    assert seen["poll"].get("project_key") == "VFA"
    assert seen["poll"].get("version") == "0.1.0"
    # After the cut is ready to confirm, the early marker is cleared.
    assert not chat.get_thread(thread["thread_id"]).get("pending_prepare_poll")
    assert not chat.get_thread(thread["thread_id"]).get("pending_prepare_polls")


def test_prepare_keeps_poll_active_during_pre_check(monkeypatch):
    """Cockpit needs deploy_poll_active until the yes prompt, or it shows Finished."""
    create_release("VFA", name="0.1.0")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    during_risk = {}

    def _ensure(**kwargs):
        return {"status": "already_on_main", "repo": "mckort/vcfieldassistant"}

    def _risk(**kwargs):
        poll = chat.get_thread(thread["thread_id"]).get("pending_prepare_poll") or {}
        during_risk["poll"] = dict(poll)
        from bigas.resources.devops.pipeline import thread_has_active_deploy_poll

        during_risk["deploy_poll_active"] = thread_has_active_deploy_poll(
            chat.get_thread(thread["thread_id"])
        )
        return _low_risk()

    monkeypatch.setattr("bigas.resources.devops.prepare.ensure_release_on_main", _ensure)
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _risk)

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.1.0",
    )
    assert result["status"] == "complete"
    assert during_risk["deploy_poll_active"] is True
    assert during_risk["poll"].get("phase") == "pre_check"
    assert during_risk["poll"].get("project_key") == "VFA"
    # Confirm posted → prepare poll cleared, pending_deploy set.
    assert not chat.get_thread(thread["thread_id"]).get("pending_prepare_poll")
    pending = chat.get_thread(thread["thread_id"]).get("pending_deploy")
    assert pending and pending.get("kind") == "prepare"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "Reply" in blob and "yes" in blob.lower()


def test_prepare_release_lock_error_finishes_pre_check_and_clears_poll(monkeypatch):
    """ReleaseError while locking must not leave the pre-check poll running.

    The cut is already on main, so the risk check still runs with the poll in
    pre_check. The poll is cleared when prepare returns.
    """
    from bigas.tickets.releases import ReleaseError

    create_release("VFA", name="0.1.0")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    during_risk = {}

    def _lock(*args, **kwargs):
        if kwargs.get("lock_github", True):
            raise ReleaseError("ruleset denied")
        return {
            "already_locked": False,
            "already_released": False,
            "next_version": "0.2.0",
        }

    def _risk(**kwargs):
        poll = chat.get_thread(thread["thread_id"]).get("pending_prepare_poll") or {}
        during_risk["phase"] = poll.get("phase")
        return _low_risk()

    monkeypatch.setattr("bigas.tickets.releases.lock_release_for_new_prs", _lock)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.check_deployment_risk", _risk)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.list_shipping_commits",
        lambda **kwargs: {
            "commits": [],
            "compared": ["deploy-web-old → main"],
            "truncated": False,
            "errors": [],
        },
    )

    result = run_prepare_deploy(
        thread_id=thread["thread_id"],
        user_message="prepare deploy VFA 0.1.0",
    )
    assert result["status"] == "complete"
    assert during_risk["phase"] == "pre_check"
    assert not chat.get_thread(thread["thread_id"]).get("pending_prepare_poll")
    pending = chat.get_thread(thread["thread_id"]).get("pending_deploy")
    assert pending and pending.get("kind") == "prepare"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "could not lock" in blob.lower()
    assert "ruleset denied" in blob


def test_prepare_clears_pre_check_poll_when_report_raises(monkeypatch):
    create_release("VFA", name="0.1.0")
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.ensure_release_on_main",
        lambda **kwargs: {"status": "already_on_main", "repo": "mckort/vcfieldassistant"},
    )

    def _boom(*args, **kwargs):
        raise RuntimeError("report failed")

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.format_version_ticket_report",
        _boom,
    )

    try:
        run_prepare_deploy(
            thread_id=thread["thread_id"],
            user_message="prepare deploy VFA 0.1.0",
        )
    except RuntimeError as exc:
        assert str(exc) == "report failed"
    else:
        raise AssertionError("report failure should propagate")

    assert not chat.get_thread(thread["thread_id"]).get("pending_prepare_poll")
    assert not chat.get_thread(thread["thread_id"]).get("pending_prepare_polls")


def test_poll_prepare_keeps_pre_check_phase_active():
    from datetime import datetime, timezone

    from bigas.resources.devops.prepare import set_prepare_poll

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    set_prepare_poll(
        thread["thread_id"],
        {
            "phase": "pre_check",
            "project_key": "VFA",
            "version": "0.153.0",
            "started_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    result = poll_prepare_followup(thread["thread_id"], project_key="VFA")
    assert result["active"] is True
    assert result["status"] == "in_progress"
    poll = chat.get_thread(thread["thread_id"]).get("pending_prepare_poll")
    assert poll and poll.get("phase") == "pre_check"


def test_poll_prepare_does_not_resume_live_pre_check(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from bigas.resources.devops.prepare import set_prepare_poll

    calls = []

    def _resume(**kwargs):
        calls.append(kwargs)
        return {"status": "complete", "summary": "resumed"}

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.continue_after_main_ready", _resume
    )
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    started = datetime.now(timezone.utc) - timedelta(seconds=10)
    set_prepare_poll(
        thread["thread_id"],
        {
            "phase": "pre_check",
            "project_key": "VFA",
            "version": "0.153.0",
            "started_at": started.isoformat(),
            "pre_check_running_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    result = poll_prepare_followup(thread["thread_id"], project_key="VFA")
    assert calls == []
    assert result["active"] is True
    assert result["status"] == "in_progress"


def test_poll_prepare_resumes_orphaned_pre_check_once(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from bigas.resources.devops.prepare import set_prepare_poll

    calls = []

    def _resume(**kwargs):
        calls.append(kwargs)
        return {"status": "complete", "summary": "risk ready"}

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.continue_after_main_ready", _resume
    )
    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    started = datetime.now(timezone.utc) - timedelta(seconds=10)
    set_prepare_poll(
        thread["thread_id"],
        {
            "phase": "pre_check",
            "project_key": "VFA",
            "version": "0.153.0",
            "started_at": started.isoformat(),
        },
    )
    first = poll_prepare_followup(thread["thread_id"], project_key="VFA")
    assert len(calls) == 1
    assert first["status"] == "complete"
    poll = chat.get_thread(thread["thread_id"]).get("pending_prepare_poll") or {}
    assert poll.get("pre_check_resume_count") == 1
    second = poll_prepare_followup(thread["thread_id"], project_key="VFA")
    assert len(calls) == 1
    assert second["active"] is True
    assert second["status"] == "in_progress"


def test_poll_prepare_keeps_preparing_phase_active():
    from datetime import datetime, timezone

    from bigas.resources.devops.prepare import set_prepare_poll

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    set_prepare_poll(
        thread["thread_id"],
        {
            "phase": "preparing",
            "project_key": "AURA",
            "version": "0.7.0",
            "started_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    result = poll_prepare_followup(thread["thread_id"], project_key="AURA")
    assert result["active"] is True
    assert result["status"] == "in_progress"
    poll = chat.get_thread(thread["thread_id"]).get("pending_prepare_poll")
    assert poll and poll.get("phase") == "preparing"


def test_poll_prepare_preparing_timeout_does_not_suggest_merge():
    from datetime import datetime, timedelta, timezone

    from bigas.resources.devops.prepare import set_prepare_poll

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    started = datetime.now(timezone.utc) - timedelta(minutes=46)
    set_prepare_poll(
        thread["thread_id"],
        {
            "phase": "preparing",
            "project_key": "AURA",
            "version": "0.7.0",
            "started_at": started.isoformat(),
        },
    )
    result = poll_prepare_followup(thread["thread_id"], project_key="AURA")
    assert result["active"] is False
    assert result["status"] == "complete"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "before the release PR was opened" in blob
    assert "merge the PR by hand" not in blob
    assert not chat.get_thread(thread["thread_id"]).get("pending_prepare_poll")


def test_poll_prepare_pr_wait_timeout_still_mentions_manual_merge():
    from datetime import datetime, timedelta, timezone

    from bigas.resources.devops.prepare import set_prepare_poll

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    started = datetime.now(timezone.utc) - timedelta(minutes=46)
    set_prepare_poll(
        thread["thread_id"],
        {
            "phase": "autofix",
            "repo": "mckort/vcfieldassistant",
            "pr_number": 12,
            "pr_url": "https://github.com/mckort/vcfieldassistant/pull/12",
            "project_key": "VFA",
            "version": "0.1.0",
            "started_at": started.isoformat(),
        },
    )
    result = poll_prepare_followup(thread["thread_id"], project_key="VFA")
    assert result["active"] is False
    assert result["status"] == "complete"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "waiting for the release PR" in blob
    assert "merge the PR by hand" in blob


def test_finalize_asks_for_social_then_stores_x_draft(monkeypatch):
    monkeypatch.setattr(
        "bigas.tickets.releases.close_release",
        lambda *a, **k: {
            "already_released": False,
            "moved": [],
            "next_version": None,
            "github_release": {"html_url": "https://github.com/mckort/vcfieldassistant/releases/tag/v0.1.0"},
        },
    )
    class _FakeNotes:
        def create(self, **kwargs):
            return {
                "release_title": "Release 0.1.0",
                "customer_markdown": "- Meeting notes that remember",
                "blog_markdown": "Blog body",
                "social": {
                    "x": "VC Field Assistant 0.1.0 is out.",
                    "linkedin": "LinkedIn copy",
                    "facebook": "",
                    "instagram": "",
                },
            }

    monkeypatch.setattr(
        "bigas.resources.product.create_release_notes.service.CreateReleaseNotesService",
        _FakeNotes,
    )
    generated = {}

    class _FakeX:
        def generate(self, **kwargs):
            generated.update(kwargs)
            return {
                "review_url": "https://example.com/api/x-posts/abc?token=t",
                "posts": [{"account": "vcfieldassistan", "tweets": kwargs.get("tweets") or []}],
                "expires_hours": 48,
            }

    monkeypatch.setattr("bigas.resources.product.x_posts.service.XPostsService", _FakeX)
    monkeypatch.setattr(
        "bigas.resources.product.x_posts.service.format_discord_message",
        lambda result: f"Approve: {result.get('review_url')}",
    )

    from bigas.resources.devops.prepare import finalize_versioned_deploy, handle_release_notes_reply

    chat = get_chat_store()
    thread = chat.create_thread("user-1", "devops")
    finalize_versioned_deploy(
        thread["thread_id"],
        {"project_key": "VFA", "release_version": "0.1.0", "ref": "main"},
    )
    pending = chat.get_thread(thread["thread_id"]).get("pending_release_notes")
    assert pending and pending["version"] == "0.1.0"
    blob = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "Meeting notes that remember" in blob
    assert "VFA 0.1.0" in blob
    assert "social" in blob.lower() or "yes" in blob.lower()

    result = handle_release_notes_reply(thread_id=thread["thread_id"], user_message="ja")
    assert result["status"] == "complete"
    assert generated.get("tweets") == ["VC Field Assistant 0.1.0 is out."]
    later = "\n".join(m["content"] for m in chat.list_messages(thread["thread_id"]))
    assert "Approve:" in later
    assert "LinkedIn" in later
