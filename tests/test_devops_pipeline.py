"""Tests for DevOps chat deploy pipeline progress + confirmation."""
from __future__ import annotations

import os

import pytest
from datetime import datetime, timedelta, timezone

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")
os.environ.setdefault("GITHUB_TOKEN", "test-github-token")
os.environ.setdefault(
    "BIGAS_JIRA_PROJECT_REPO_MAP",
    "VFA:mckort/vcfieldassistant,BIG:mckort/bigas",
)
os.environ.setdefault(
    "BIGAS_DEPLOY_WORKFLOW_MAP",
    "VFA:deploy-backend.yml,deploy-web.yml|BIG:deploy.yml",
)

from bigas.chat.db import get_chat_store
from bigas.resources.devops.pipeline import (
    _format_finding_details,
    _format_risk_for_chat,
    clear_stale_pending_deploy,
    expire_stale_deploy_poll,
    is_confirm,
    is_deploy_start,
    plain_risk_clause,
    poll_deploy_postcheck,
    resume_deploy_postcheck_from_workflow,
    risk_confirm_clause,
    run_chat_deploy_pipeline,
    should_run_deploy_pipeline,
)


def test_deploy_start_intent():
    assert is_deploy_start("deploya vcfieldassistant")
    assert is_deploy_start("Deploy VFA please")
    assert is_deploy_start("deploy vcfieldassistant")
    assert is_deploy_start("deploya bigas")
    assert is_deploy_start("deploy bigas")
    assert not is_deploy_start("hur går deployen")
    assert not is_deploy_start("kolla status på run 123")
    assert is_confirm("ja")
    assert is_confirm("Yes, kör")


def test_pipeline_posts_precheck_then_triggers(monkeypatch):
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    triggered = {"called": False}

    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_deployment_risk",
        lambda **kwargs: {
            "status": "ok",
            "summary": (
                "Currently deployed: prod backend deploy-backend-old. "
                "Compared deploy-backend-old → main on mckort/vcfieldassistant. "
                "12 file(s) changed. No migration or critical config changes detected."
            ),
            "risk_level": "low",
            "findings": {},
            "repo": "mckort/vcfieldassistant",
            "site_urls": ["https://vcfieldassistant.com"],
            "no_prod_version": False,
        },
    )

    def _trigger(**kwargs):
        triggered["called"] = True
        return {
            "status": "ok",
            "summary": "Triggered 2 workflow(s) on mckort/vcfieldassistant @ main.",
            "repo": "mckort/vcfieldassistant",
            "triggered": [
                {
                    "workflow": "deploy-backend.yml",
                    "run_id": 11,
                    "html_url": "https://github.com/mckort/vcfieldassistant/actions/runs/11",
                },
                {
                    "workflow": "deploy-web.yml",
                    "run_id": 12,
                    "html_url": "https://github.com/mckort/vcfieldassistant/actions/runs/12",
                },
            ],
            "errors": [],
            "site_urls": ["https://vcfieldassistant.com"],
        }

    monkeypatch.setattr("bigas.resources.devops.pipeline.trigger_deployment", _trigger)
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.get_deployment_status",
        lambda **kwargs: {
            "workflow_status": "completed",
            "conclusion": "success",
            "html_url": "https://github.com/example/run",
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_website_health",
        lambda url: {"summary": f"{url} returned HTTP 200 in 40ms."},
    )

    result = run_chat_deploy_pipeline(
        thread_id=thread["thread_id"],
        user_message="deploya vcfieldassistant",
    )
    assert triggered["called"] is True
    assert result["status"] == "in_progress"
    assert result.get("deploy_poll_active") is True
    poll = store.get_thread(thread["thread_id"]).get("pending_deploy_poll")
    assert poll and poll.get("triggered")
    assert poll.get("phase") == "deploying"

    poll_result = poll_deploy_postcheck(thread["thread_id"])
    assert poll_result["status"] == "complete"
    assert store.get_thread(thread["thread_id"]).get("pending_deploy_poll") is None

    contents = [m["content"] for m in store.list_messages(thread["thread_id"])]
    blob = "\n".join(contents)
    assert "Pre-check" in blob
    assert "12 file(s) changed" in blob
    assert "Deploy" in blob
    assert "Triggered 2 workflow(s)" in blob
    assert "Post-check" in blob
    assert "HTTP 200" in blob


def test_plain_risk_clause_names_files_and_truncates():
    clause = plain_risk_clause(
        {
            "findings": {
                "database_migration": ["db/migrations/002.sql"],
                "dependency_change": [f"lock-{i}" for i in range(6)],
                "infrastructure_config": [".github/workflows/deploy.yml"],
            }
        }
    )
    assert clause == (
        " because this deploy changes the database (`db/migrations/002.sql`), "
        "updates dependencies (`lock-0`, `lock-1`, `lock-2`, `lock-3`, `lock-4`, and 1 more), "
        "and changes deploy configuration (`.github/workflows/deploy.yml`)"
    )
    assert plain_risk_clause({"findings": {}}) == ""
    assert plain_risk_clause(
        {"findings": {"other_risky": ["prod.env"]}}
    ) == (
        " because this deploy touches paths matching secret/credential/prod heuristics "
        "(`prod.env`)"
    )
    assert plain_risk_clause({"findings": {}, "compare_failed": True}) == (
        " because git could not diff this deploy against production"
    )


def test_risk_confirm_clause_prefers_ai_rationale():
    risk = {
        "findings": {"other_risky": ["web/src/pages/ProductionMetrics.tsx"]},
        "risk_rationale": (
            "Flagged because the path contains 'production'; this looks like a UI "
            "page, not a secrets change — still confirm before shipping."
        ),
    }
    assert risk_confirm_clause(risk) == f". {risk['risk_rationale'].rstrip('.')}"
    assert risk_confirm_clause({"risk_rationale": "UI path heuristic."}) == (
        ". UI path heuristic"
    )
    sentence = (
        "Risk level is **medium**"
        f"{risk_confirm_clause({'risk_rationale': 'UI path heuristic.'})}. "
        "Reply **yes** to deploy anyway."
    )
    assert sentence == (
        "Risk level is **medium**. UI path heuristic. Reply **yes** to deploy anyway."
    )
    assert "touches paths matching" in risk_confirm_clause(
        {"findings": {"other_risky": ["prod.env"]}}
    )


def test_format_finding_details_notes_omitted_files():
    details = [
        {
            "path": f"db/migrations/{i:02d}.sql",
            "reason": "path matches 'migrations/'",
            "change": "added",
        }
        for i in range(21)
    ]
    lines = _format_finding_details({"finding_details": details})
    assert lines[-1] == "- … and 1 more"
    assert "`db/migrations/19.sql`" in lines[-2]
    assert all("`db/migrations/20.sql`" not in line for line in lines[:-1])
    exact = _format_finding_details({"finding_details": details[:20]})
    assert exact[-1] != "- … and 0 more"
    assert all(not line.startswith("- …") for line in exact)


def test_format_risk_for_chat_includes_rationale_and_match_reasons():
    text = _format_risk_for_chat(
        {
            "summary": "Compared prod → main. 1 file(s) changed.",
            "risk_rationale": "Path heuristic hit on a production-named UI file.",
            "finding_details": [
                {
                    "path": "web/src/pages/ProductionMetrics.tsx",
                    "category": "other_risky",
                    "reason": "path segment matches 'production'",
                    "change": "modified",
                    "change_summary": "Renames a chart title on the metrics page",
                    "assessment": "UI copy only; not deploy config",
                }
            ],
        }
    )
    assert "**Why risk is elevated:** Path heuristic hit on a production-named UI file." in text
    assert "`web/src/pages/ProductionMetrics.tsx` (modified; path segment matches 'production')" in text
    assert "Change: Renames a chart title on the metrics page" in text
    assert "Why risky: UI copy only; not deploy config" in text
    assert "Risky changes:" in text


def test_pipeline_asks_confirmation_on_high_risk(monkeypatch):
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    triggered = {"called": False}
    risk_calls = {"n": 0}
    risk_payload = {
        "status": "ok",
        "summary": "Compared prod → main. 2 file(s) changed. Warnings: 1 database migration file(s) changed.",
        "risk_level": "high",
        "findings": {"database_migration": ["db/migrations/002.sql"]},
        "repo": "mckort/vcfieldassistant",
        "head_ref": "main",
        "site_urls": [],
    }

    def _risk(**kwargs):
        risk_calls["n"] += 1
        return dict(risk_payload)

    monkeypatch.setattr("bigas.resources.devops.pipeline.check_deployment_risk", _risk)
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: triggered.update(called=True) or {},
    )

    result = run_chat_deploy_pipeline(
        thread_id=thread["thread_id"],
        user_message="deploya VFA",
    )
    assert triggered["called"] is False
    assert result["status"] == "complete"
    assert risk_calls["n"] == 1
    pending = store.get_thread(thread["thread_id"]).get("pending_deploy")
    assert pending and pending["risk_level"] == "high"
    assert isinstance(pending.get("risk"), dict)
    assert pending["risk"]["risk_level"] == "high"
    contents = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert "yes" in contents.lower()
    assert "Database changes: `db/migrations/002.sql`" in contents
    assert (
        "Risk level is **high** because this deploy changes the database "
        "(`db/migrations/002.sql`). Reply **yes** to deploy anyway, or **no** to cancel."
        in contents
    )

    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: {
            "status": "ok",
            "summary": "Triggered 1 workflow(s).",
            "repo": "mckort/vcfieldassistant",
            "triggered": [{"workflow": "deploy-backend.yml", "run_id": 99, "html_url": "https://x"}],
            "errors": [],
            "site_urls": [],
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.get_deployment_status",
        lambda **kwargs: {"workflow_status": "completed", "conclusion": "success", "html_url": "https://x"},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_website_health",
        lambda url: {"summary": "ok"},
    )

    assert should_run_deploy_pipeline("ja", thread["thread_id"]) is True
    confirmed = run_chat_deploy_pipeline(thread_id=thread["thread_id"], user_message="ja")
    assert confirmed["status"] == "in_progress"
    assert risk_calls["n"] == 1  # confirm reuses stored risk; no second pre-check
    assert store.get_thread(thread["thread_id"]).get("pending_deploy") is None
    confirm_blob = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert confirm_blob.count("🔎 **Pre-check:**") == 1
    assert "Deploy VFA" in confirm_blob
    poll_deploy_postcheck(thread["thread_id"])


def test_pipeline_confirm_without_stored_risk_reruns_precheck(monkeypatch):
    """Legacy pending_deploy without risk still checks once, without chatting pre-check."""
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    store.patch_thread(
        thread["thread_id"],
        pending_deploy={
            "project_key": "VFA",
            "risk_level": "high",
            "repo": "mckort/vcfieldassistant",
        },
    )
    risk_calls = {"n": 0}

    def _risk(**kwargs):
        risk_calls["n"] += 1
        return {
            "status": "ok",
            "summary": "ok",
            "risk_level": "high",
            "findings": {},
            "repo": "mckort/vcfieldassistant",
            "head_ref": "main",
            "site_urls": [],
        }

    monkeypatch.setattr("bigas.resources.devops.pipeline.check_deployment_risk", _risk)
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: {
            "status": "ok",
            "summary": "Triggered 1 workflow(s).",
            "repo": "mckort/vcfieldassistant",
            "triggered": [{"workflow": "deploy-backend.yml", "run_id": 42, "html_url": "https://x"}],
            "errors": [],
            "site_urls": [],
        },
    )

    result = run_chat_deploy_pipeline(thread_id=thread["thread_id"], user_message="yes")
    assert result["status"] == "in_progress"
    assert risk_calls["n"] == 1
    blob = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert "🔎 **Pre-check:**" not in blob
    assert "Deploy VFA" in blob


def test_pipeline_requires_project_key(monkeypatch):
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")

    result = run_chat_deploy_pipeline(
        thread_id=thread["thread_id"],
        user_message="deploy please",
    )
    assert result["status"] == "complete"
    contents = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert "VFA" in contents or "project key" in contents.lower()


def test_clear_stale_keeps_pending_on_unrelated_message():
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    store.patch_thread(
        thread["thread_id"],
        pending_deploy={"project_key": "VFA", "risk_level": "high", "repo": "mckort/vcfieldassistant"},
    )

    assert should_run_deploy_pipeline("what is the status?", thread["thread_id"]) is False
    clear_stale_pending_deploy("what is the status?", thread["thread_id"])
    pending = store.get_thread(thread["thread_id"]).get("pending_deploy")
    assert isinstance(pending, dict)
    assert pending.get("project_key") == "VFA"


def test_deploy_start_keeps_pending_other_project():
    from bigas.resources.devops.pipeline import _all_pendings

    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    store.patch_thread(
        thread["thread_id"],
        pending_deploy={
            "project_key": "VFA",
            "kind": "prepare",
            "version": "0.2.0",
            "repo": "mckort/vcfieldassistant",
        },
    )

    assert should_run_deploy_pipeline("deploy bigas", thread["thread_id"]) is True
    clear_stale_pending_deploy("deploy bigas", thread["thread_id"])
    pendings = _all_pendings(thread["thread_id"])
    assert "VFA" in pendings
    assert "BIG" not in pendings


def test_named_project_wins_over_pending_vfa(monkeypatch):
    from bigas.resources.devops.pipeline import _all_pendings

    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    store.patch_thread(
        thread["thread_id"],
        pending_deploy={
            "project_key": "VFA",
            "kind": "prepare",
            "version": "0.2.0",
            "repo": "mckort/vcfieldassistant",
        },
    )
    seen = {}

    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_deployment_risk",
        lambda **kwargs: seen.update(kwargs)
        or {
            "status": "ok",
            "summary": "Compared prod → main on mckort/bigas. 2 file(s) changed.",
            "risk_level": "low",
            "findings": {},
            "repo": "mckort/bigas",
            "site_urls": ["https://bigas.me"],
        },
    )

    def _trigger(**kwargs):
        seen["trigger_project_key"] = kwargs.get("project_key")
        return {
            "status": "ok",
            "summary": "Triggered 1 workflow(s) on mckort/bigas @ main.",
            "repo": "mckort/bigas",
            "triggered": [
                {
                    "workflow": "deploy.yml",
                    "run_id": 77,
                    "html_url": "https://github.com/mckort/bigas/actions/runs/77",
                }
            ],
            "errors": [],
            "site_urls": ["https://bigas.me"],
        }

    monkeypatch.setattr("bigas.resources.devops.pipeline.trigger_deployment", _trigger)

    result = run_chat_deploy_pipeline(
        thread_id=thread["thread_id"],
        user_message="deploy bigas",
    )
    assert seen.get("project_key") == "BIG"
    assert seen.get("trigger_project_key") == "BIG"
    assert result["status"] == "in_progress"
    # VFA confirm must survive a deploy start for another project.
    assert "VFA" in _all_pendings(thread["thread_id"])


def test_ambiguous_yes_asks_for_project_key():
    from bigas.resources.devops.pipeline import _set_pending

    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    tid = thread["thread_id"]
    _set_pending(
        tid,
        {"project_key": "VFA", "kind": "prepare", "version": "0.2.0", "repo": "mckort/vcfieldassistant"},
    )
    _set_pending(
        tid,
        {"project_key": "BIG", "kind": "prepare", "version": "1.0.0", "repo": "mckort/bigas"},
    )

    result = run_chat_deploy_pipeline(thread_id=tid, user_message="yes")
    assert result["status"] == "complete"
    blob = "\n".join(m["content"] for m in store.list_messages(tid))
    assert "yes VFA" in blob or "Several deploys" in blob
    assert "VFA" in blob and "BIG" in blob


def test_pipeline_skips_when_nothing_changed(monkeypatch):
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")

    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_deployment_risk",
        lambda **kwargs: {
            "status": "ok",
            "summary": "Compared prod → main. 0 file(s) changed.",
            "risk_level": "low",
            "findings": {},
            "repo": "mckort/vcfieldassistant",
            "site_urls": [],
            "total_files_changed": 0,
            "component_changes": {"backend": [], "web": []},
            "workflows_to_run": [],
            "skipped_workflows": [
                {"workflow": "deploy-backend.yml", "reason": "no backend changes vs prod"},
                {"workflow": "deploy-web.yml", "reason": "no web changes vs prod"},
            ],
        },
    )
    triggered = {"called": False}
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: triggered.update(called=True) or {},
    )

    result = run_chat_deploy_pipeline(
        thread_id=thread["thread_id"],
        user_message="deploya VFA",
    )
    assert triggered["called"] is False
    assert result["status"] == "complete"
    blob = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert "already up to date" in blob.lower()
    assert "starting GitHub Actions" not in blob
    assert store.get_thread(thread["thread_id"]).get("pending_deploy_poll") is None


def test_pipeline_marks_in_progress_messages_complete(monkeypatch):
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")

    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_deployment_risk",
        lambda **kwargs: {
            "status": "ok",
            "summary": "Compared prod → main.",
            "risk_level": "low",
            "findings": {},
            "repo": "mckort/vcfieldassistant",
            "site_urls": [],
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: {
            "status": "ok",
            "summary": "Triggered.",
            "repo": "mckort/vcfieldassistant",
            "triggered": [{"workflow": "deploy-backend.yml", "run_id": 1, "html_url": "https://x"}],
            "errors": [],
            "site_urls": [],
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.get_deployment_status",
        lambda **kwargs: {"workflow_status": "completed", "conclusion": "success", "html_url": "https://x"},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_website_health",
        lambda url: {"summary": "ok"},
    )

    run_chat_deploy_pipeline(thread_id=thread["thread_id"], user_message="deploya VFA")
    poll_deploy_postcheck(thread["thread_id"])
    messages = store.list_messages(thread["thread_id"])
    progress = [
        m
        for m in messages
        if (m.get("metadata") or {}).get("pipeline")
        and (m.get("metadata") or {}).get("status") == "in_progress"
    ]
    assert progress == []
    completed = [
        m
        for m in messages
        if (m.get("metadata") or {}).get("pipeline")
        and (m.get("metadata") or {}).get("status") == "complete"
    ]
    assert len(completed) >= 2


def test_pipeline_handoffs_failed_web_deploy_to_cto(monkeypatch):
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    launched = {"called": False, "failures": None}

    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_deployment_risk",
        lambda **kwargs: {
            "status": "ok",
            "summary": "Compared prod → main.",
            "risk_level": "low",
            "findings": {},
            "repo": "mckort/vcfieldassistant",
            "site_urls": ["https://vcfieldassistant.com"],
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: {
            "status": "ok",
            "summary": "Triggered 2 workflow(s).",
            "repo": "mckort/vcfieldassistant",
            "triggered": [
                {
                    "workflow": "deploy-backend.yml",
                    "run_id": 11,
                    "ref": "main",
                    "html_url": "https://github.com/mckort/vcfieldassistant/actions/runs/11",
                },
                {
                    "workflow": "deploy-web.yml",
                    "run_id": 12,
                    "ref": "main",
                    "html_url": "https://github.com/mckort/vcfieldassistant/actions/runs/12",
                },
            ],
            "errors": [],
            "site_urls": ["https://vcfieldassistant.com"],
        },
    )

    def _status(**kwargs):
        run_id = kwargs["run_id"]
        if run_id == 11:
            return {
                "workflow_status": "completed",
                "conclusion": "success",
                "html_url": "https://github.com/mckort/vcfieldassistant/actions/runs/11",
            }
        return {
            "workflow_status": "completed",
            "conclusion": "failure",
            "html_url": "https://github.com/mckort/vcfieldassistant/actions/runs/12",
        }

    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.get_deployment_status",
        _status,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_website_health",
        lambda url: {"summary": f"{url} returned HTTP 200 in 40ms."},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.get_failed_run_excerpt",
        lambda **kwargs: {
            "excerpt": "Tsconfig not found expo/tsconfig.base",
            "summary": "failed",
        },
    )

    def _launch(**kwargs):
        launched["called"] = True
        launched["failures"] = kwargs.get("failures")
        launched["repo"] = kwargs.get("repo")
        return {
            "launched": True,
            "agent_url": "https://cursor.com/agents/bc-test",
            "agent_id": "bc-test",
            "summary": "launched",
        }

    monkeypatch.setattr(
        "bigas.resources.cto.deploy_hotfix.launch_failed_deploy_fix",
        _launch,
    )

    run_chat_deploy_pipeline(
        thread_id=thread["thread_id"],
        user_message="deploya vcfieldassistant",
    )
    poll_deploy_postcheck(thread["thread_id"])

    assert launched["called"] is True
    assert launched["repo"] == "mckort/vcfieldassistant"
    assert launched["failures"] and launched["failures"][0]["run_id"] == 12
    assert "expo/tsconfig.base" in launched["failures"][0]["excerpt"]
    blob = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert "Deploy failed — diagnosis" in blob
    assert "CTO agent launched" in blob
    assert "https://cursor.com/agents/bc-test" in blob


def test_pipeline_does_not_handoff_cancelled_runs(monkeypatch):
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    launched = {"called": False}

    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_deployment_risk",
        lambda **kwargs: {
            "status": "ok",
            "summary": "Compared prod → main.",
            "risk_level": "low",
            "findings": {},
            "repo": "mckort/vcfieldassistant",
            "site_urls": [],
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.trigger_deployment",
        lambda **kwargs: {
            "status": "ok",
            "summary": "Triggered.",
            "repo": "mckort/vcfieldassistant",
            "triggered": [
                {
                    "workflow": "deploy-web.yml",
                    "run_id": 99,
                    "ref": "main",
                    "html_url": "https://x",
                }
            ],
            "errors": [],
            "site_urls": [],
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.get_deployment_status",
        lambda **kwargs: {
            "workflow_status": "completed",
            "conclusion": "cancelled",
            "html_url": "https://x",
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_website_health",
        lambda url: {"summary": "ok"},
    )
    monkeypatch.setattr(
        "bigas.resources.cto.deploy_hotfix.launch_failed_deploy_fix",
        lambda **kwargs: launched.update(called=True) or {},
    )

    run_chat_deploy_pipeline(thread_id=thread["thread_id"], user_message="deploya VFA")
    poll_deploy_postcheck(thread["thread_id"])
    assert launched["called"] is False
    blob = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert "CTO agent launched" not in blob


def test_poll_posts_progress_before_postcheck(monkeypatch):
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    statuses = {
        11: {"workflow_status": "completed", "conclusion": "success", "html_url": "https://x/11"},
        12: {"workflow_status": "in_progress", "conclusion": None, "html_url": "https://x/12"},
    }

    store.patch_thread(
        thread["thread_id"],
        pending_deploy_poll={
            "repo": "mckort/vcfieldassistant",
            "product_repo": "mckort/vcfieldassistant",
            "triggered": [
                {"workflow": "deploy-backend.yml", "run_id": 11, "html_url": "https://x/11"},
                {"workflow": "deploy-web.yml", "run_id": 12, "html_url": "https://x/12"},
            ],
            "site_urls": ["https://vcfieldassistant.com"],
            "started_at": datetime.now(timezone.utc).isoformat(),
            "finished_lines": [],
            "failed_runs": [],
            "done_run_ids": [],
            "ref": "main",
            "project_key": "VFA",
            "release_version": "0.2.0",
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.get_deployment_status",
        lambda **kwargs: statuses[kwargs["run_id"]],
    )
    notes = {"called": False}
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.finalize_versioned_deploy",
        lambda *a, **k: notes.update(called=True),
    )

    first = poll_deploy_postcheck(thread["thread_id"])
    assert first["status"] == "in_progress"
    assert notes["called"] is False
    blob = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert "deploy-backend.yml run #11 success" in blob
    assert "Still running: deploy-web.yml #12" in blob
    assert "New X post drafts" not in blob
    assert "Want blog" not in blob

    statuses[12] = {
        "workflow_status": "completed",
        "conclusion": "success",
        "html_url": "https://x/12",
    }
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_website_health",
        lambda url: {"summary": f"{url} returned HTTP 200 in 40ms.", "is_healthy": True},
    )
    finalized = {}

    def _finalize(thread_id, poll):
        notes["called"] = True
        finalized.update(poll)

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.finalize_versioned_deploy",
        _finalize,
    )
    second = poll_deploy_postcheck(thread["thread_id"])
    assert second["status"] == "complete"
    assert notes["called"] is True
    assert finalized.get("release_version") == "0.2.0"
    later = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert "Post-check" in later
    assert "HTTP 200" in later


def test_unhealthy_site_skips_release_notes(monkeypatch):
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    store.patch_thread(
        thread["thread_id"],
        pending_deploy_poll={
            "repo": "mckort/vcfieldassistant",
            "triggered": [
                {"workflow": "deploy-backend.yml", "run_id": 11, "html_url": "https://x"}
            ],
            "site_urls": ["https://vcfieldassistant.com"],
            "started_at": datetime.now(timezone.utc).isoformat(),
            "finished_lines": [],
            "failed_runs": [],
            "done_run_ids": [],
            "ref": "main",
            "project_key": "VFA",
            "release_version": "0.2.0",
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.get_deployment_status",
        lambda **kwargs: {
            "workflow_status": "completed",
            "conclusion": "success",
            "html_url": "https://x",
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_website_health",
        lambda url: {"summary": f"{url} returned HTTP 503.", "is_healthy": False},
    )
    notes = {"called": False}
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.finalize_versioned_deploy",
        lambda *a, **k: notes.update(called=True),
    )

    result = poll_deploy_postcheck(thread["thread_id"])
    assert result["status"] == "complete"
    assert notes["called"] is False
    blob = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert "skipping release notes" in blob.lower()
    assert "New X post drafts" not in blob


def test_finalize_timeout_skips_notes_without_nameerror(monkeypatch):
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    notes = {"called": False}
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.finalize_versioned_deploy",
        lambda *a, **k: notes.update(called=True),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_website_health",
        lambda url: {"summary": f"{url} returned HTTP 200.", "is_healthy": True},
    )

    from bigas.resources.devops.pipeline import _finalize_deploy_postcheck

    _finalize_deploy_postcheck(
        thread["thread_id"],
        {
            "repo": "mckort/vcfieldassistant",
            "triggered": [
                {"workflow": "deploy-backend.yml", "run_id": 11, "html_url": "https://x"}
            ],
            "site_urls": ["https://vcfieldassistant.com"],
            "finished_lines": [],
            "failed_runs": [],
            "done_run_ids": [],
            "ref": "main",
            "project_key": "VFA",
            "release_version": "0.2.0",
        },
        remaining=[{"workflow": "deploy-backend.yml", "run_id": 11}],
    )
    assert notes["called"] is False
    blob = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert "Timeout" in blob or "still running" in blob.lower()
    assert "skipping release notes" in blob.lower()


def _pending_poll(run_id=12, started_at=None):
    return {
        "repo": "mckort/vcfieldassistant",
        "product_repo": "mckort/vcfieldassistant",
        "triggered": [
            {
                "workflow": "deploy-web.yml",
                "run_id": run_id,
                "html_url": f"https://x/{run_id}",
            }
        ],
        "site_urls": ["https://vcfieldassistant.com"],
        "started_at": started_at or datetime.now(timezone.utc).isoformat(),
        "finished_lines": [],
        "failed_runs": [],
        "done_run_ids": [],
        "ref": "main",
        "project_key": "VFA",
    }


def test_resume_workflow_completes_postcheck_without_client(monkeypatch):
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    store.patch_thread(thread["thread_id"], pending_deploy_poll=_pending_poll())
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.get_deployment_status",
        lambda **kwargs: {
            "workflow_status": "completed",
            "conclusion": "success",
            "html_url": "https://x/12",
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_website_health",
        lambda url: {"summary": f"{url} returned HTTP 200.", "is_healthy": True},
    )

    result = resume_deploy_postcheck_from_workflow(
        {
            "action": "completed",
            "workflow_run": {"id": 12, "conclusion": "success"},
            "repository": {"name": "vcfieldassistant", "owner": {"login": "mckort"}},
        }
    )
    assert result["resumed"] == 1
    assert thread["thread_id"] in result["thread_ids"]
    assert store.get_thread(thread["thread_id"]).get("pending_deploy_poll") is None
    blob = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert "Post-check" in blob


def test_resume_workflow_ignores_unrelated_run():
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    store.patch_thread(thread["thread_id"], pending_deploy_poll=_pending_poll(run_id=12))

    result = resume_deploy_postcheck_from_workflow(
        {
            "action": "completed",
            "workflow_run": {"id": 99, "conclusion": "success"},
            "repository": {"name": "vcfieldassistant", "owner": {"login": "mckort"}},
        }
    )
    assert result["resumed"] == 0
    assert store.get_thread(thread["thread_id"]).get("pending_deploy_poll")


def test_expire_stale_deploy_poll_finalizes(monkeypatch):
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    started = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    store.patch_thread(
        thread["thread_id"],
        pending_deploy_poll=_pending_poll(started_at=started),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.get_deployment_status",
        lambda **kwargs: {
            "workflow_status": "in_progress",
            "conclusion": None,
            "html_url": "https://x/12",
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_website_health",
        lambda url: {"summary": f"{url} returned HTTP 200.", "is_healthy": True},
    )

    assert expire_stale_deploy_poll(thread["thread_id"]) is True
    assert store.get_thread(thread["thread_id"]).get("pending_deploy_poll") is None
    blob = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert "Timeout" in blob or "still running" in blob.lower()


def test_expire_stale_deploy_poll_leaves_fresh_poll():
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    store.patch_thread(thread["thread_id"], pending_deploy_poll=_pending_poll())
    assert expire_stale_deploy_poll(thread["thread_id"]) is False
    assert store.get_thread(thread["thread_id"]).get("pending_deploy_poll")


def test_expire_stale_deploy_poll_leaves_gpw_review_wait():
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    started = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    store.patch_thread(
        thread["thread_id"],
        pending_deploy_poll={
            "kind": "gpw",
            "phase": "review_autofix",
            "started_at": started,
            "triggered": [],
        },
        has_pending_deploy_poll=True,
    )
    assert expire_stale_deploy_poll(thread["thread_id"]) is False
    poll = store.get_thread(thread["thread_id"]).get("pending_deploy_poll")
    assert poll["phase"] == "review_autofix"
    blob = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert "Post-check" not in blob


def _running_poll(project_key, run_id, repo):
    return {
        "repo": repo,
        "project_key": project_key,
        "triggered": [
            {
                "workflow": "deploy.yml",
                "run_id": run_id,
                "html_url": f"https://x/{run_id}",
            }
        ],
        "site_urls": [],
        "started_at": datetime.now(timezone.utc).isoformat(),
        "finished_lines": [],
        "failed_runs": [],
        "done_run_ids": [],
        "ref": "main",
    }


def test_parallel_deploy_polls_advance_together(monkeypatch):
    from bigas.resources.devops.pipeline import _set_deploy_poll

    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    thread_id = thread["thread_id"]
    _set_deploy_poll(thread_id, _running_poll("VFA", 11, "mckort/vcfieldassistant"))
    _set_deploy_poll(thread_id, _running_poll("BIG", 22, "mckort/bigas"))
    statuses = {
        11: {"workflow_status": "in_progress", "conclusion": None, "html_url": "https://x/11"},
        22: {"workflow_status": "completed", "conclusion": "success", "html_url": "https://x/22"},
    }
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.get_deployment_status",
        lambda **kwargs: statuses[kwargs["run_id"]],
    )

    first = poll_deploy_postcheck(thread_id)
    assert first["status"] == "in_progress"
    assert first["active"] is True
    polls = store.get_thread(thread_id).get("pending_deploy_polls") or {}
    assert "VFA" in polls
    assert "BIG" not in polls

    statuses[11] = {
        "workflow_status": "completed",
        "conclusion": "success",
        "html_url": "https://x/11",
    }
    second = poll_deploy_postcheck(thread_id)
    assert second["status"] == "complete"
    assert second["active"] is False
    assert not (store.get_thread(thread_id).get("pending_deploy_polls") or {})
    assert store.get_thread(thread_id).get("pending_deploy_poll") is None


def test_resume_workflow_polls_the_matching_project(monkeypatch):
    from bigas.resources.devops.pipeline import _set_deploy_poll

    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    thread_id = thread["thread_id"]
    _set_deploy_poll(thread_id, _running_poll("VFA", 11, "mckort/vcfieldassistant"))
    _set_deploy_poll(thread_id, _running_poll("BIG", 22, "mckort/bigas"))
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.get_deployment_status",
        lambda **kwargs: {
            "workflow_status": "completed",
            "conclusion": "success",
            "html_url": "https://x/22",
        },
    )

    result = resume_deploy_postcheck_from_workflow(
        {
            "action": "completed",
            "workflow_run": {"id": 22, "conclusion": "success"},
            "repository": {"name": "bigas", "owner": {"login": "mckort"}},
        }
    )
    assert result["resumed"] == 1
    polls = store.get_thread(thread_id).get("pending_deploy_polls") or {}
    assert "BIG" not in polls
    assert polls["VFA"]["triggered"][0]["run_id"] == 11
    assert store.get_thread(thread_id).get("has_pending_deploy_poll") is True


def _progress_message(store, thread_id, project_key, content):
    return store.add_message(
        thread_id,
        role="assistant",
        content=content,
        metadata={
            "agent_id": "devops",
            "pipeline": True,
            "status": "in_progress",
            "project_key": project_key,
        },
    )


def test_finalize_postcheck_keeps_other_project_spinners(monkeypatch):
    from bigas.resources.devops.pipeline import _finalize_deploy_postcheck

    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    thread_id = thread["thread_id"]
    vfa = _progress_message(store, thread_id, "VFA", "⏳ Post-check: GitHub Actions is running...")
    big = _progress_message(store, thread_id, "BIG", "⏳ Autofix agent running...")
    monkeypatch.setattr(
        "bigas.tickets.releases.close_release_from_deploy_ref",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_website_health",
        lambda url: {"summary": f"{url} ok", "is_healthy": True},
    )

    _finalize_deploy_postcheck(
        thread_id,
        {
            "repo": "mckort/vcfieldassistant",
            "project_key": "VFA",
            "triggered": [],
            "site_urls": [],
            "finished_lines": ["done"],
            "failed_runs": [],
            "done_run_ids": [],
            "ref": "main",
        },
    )
    by_id = {m["message_id"]: m for m in store.list_messages(thread_id)}
    vfa_meta = by_id[vfa["message_id"]]["metadata"]
    big_meta = by_id[big["message_id"]]["metadata"]
    assert vfa_meta["status"] == "complete"
    assert vfa_meta["project_key"] == "VFA"
    assert vfa_meta["pipeline"] is True
    assert vfa_meta["agent_id"] == "devops"
    assert big_meta["status"] == "in_progress"
    assert big_meta["project_key"] == "BIG"


def test_finalize_postcheck_stamps_cross_repo_deploy_marker(monkeypatch):
    from bigas.resources.devops.pipeline import _finalize_deploy_postcheck

    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    stamped = {"called": False}

    def _stamp(client, owner, repo, ref):
        stamped["called"] = True
        stamped["args"] = (owner, repo, ref)
        return {
            "component": "app",
            "tag_name": "deploy-app-20261204-091500-abc1234",
            "sha": "abc1234",
            "html_url": "https://github.com/mckort/mylifesdeed/releases/tag/deploy-app-20261204-091500-abc1234",
        }

    monkeypatch.setattr(
        "bigas.resources.devops.service.stamp_cross_repo_deploy_marker",
        _stamp,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: object(),
    )
    monkeypatch.setattr(
        "bigas.tickets.releases.close_release_from_deploy_ref",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_website_health",
        lambda url: {"summary": f"{url} ok", "is_healthy": True},
    )

    _finalize_deploy_postcheck(
        thread["thread_id"],
        {
            "repo": "mckort/gcp-single-vm-webstack",
            "product_repo": "mckort/mylifesdeed",
            "project_key": "MYL",
            "triggered": [
                {"workflow": "deploy.yml", "run_id": 99, "html_url": "https://x/99"}
            ],
            "site_urls": ["https://mylifesdeed.com"],
            "finished_lines": ["✅ deploy.yml run #99 success"],
            "failed_runs": [],
            "done_run_ids": [99],
            "ref": "main",
        },
    )
    assert stamped["called"] is True
    assert stamped["args"] == ("mckort", "mylifesdeed", "main")
    blob = "\n".join(m["content"] for m in store.list_messages(thread["thread_id"]))
    assert "deploy-app-20261204-091500-abc1234" in blob


def test_finalize_postcheck_skips_stamp_for_same_repo(monkeypatch):
    from bigas.resources.devops.pipeline import _finalize_deploy_postcheck

    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    stamped = {"called": False}

    monkeypatch.setattr(
        "bigas.resources.devops.service.stamp_cross_repo_deploy_marker",
        lambda *_a, **_k: stamped.update(called=True),
    )
    monkeypatch.setattr(
        "bigas.tickets.releases.close_release_from_deploy_ref",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_website_health",
        lambda url: {"summary": f"{url} ok", "is_healthy": True},
    )

    _finalize_deploy_postcheck(
        thread["thread_id"],
        {
            "repo": "mckort/bigas",
            "product_repo": "mckort/bigas",
            "project_key": "BIG",
            "triggered": [],
            "site_urls": [],
            "finished_lines": ["done"],
            "failed_runs": [],
            "done_run_ids": [],
            "ref": "main",
        },
    )
    assert stamped["called"] is False


def test_finalize_postcheck_records_deploy_baseline(monkeypatch):
    from bigas.deploy_baseline_store import (
        get_deploy_baseline_sha,
        reset_deploy_baseline_store_for_tests,
    )
    from bigas.resources.devops.pipeline import _finalize_deploy_postcheck

    reset_deploy_baseline_store_for_tests()
    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")

    class Client:
        def get_workflow_run(self, owner, name, run_id):
            return {
                "conclusion": "success",
                "head_sha": "deadbeef123",
                "updated_at": "2026-12-11T12:00:00Z",
            }

        def get_ref_sha(self, owner, name, ref):
            raise AssertionError("prefer workflow head_sha")

    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: Client(),
    )
    monkeypatch.setattr(
        "bigas.tickets.releases.close_release_from_deploy_ref",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.pipeline.check_website_health",
        lambda url: {"summary": f"{url} ok", "is_healthy": True},
    )

    _finalize_deploy_postcheck(
        thread["thread_id"],
        {
            "repo": "mckort/bigas",
            "product_repo": "mckort/bigas",
            "project_key": "BIG",
            "triggered": [
                {"workflow": "deploy.yml", "run_id": 42, "html_url": "https://x/42"}
            ],
            "site_urls": ["https://bigas.me"],
            "finished_lines": ["✅ deploy.yml run #42 success"],
            "failed_runs": [],
            "done_run_ids": [42],
            "ref": "main",
        },
    )
    assert get_deploy_baseline_sha("BIG") == "deadbeef123"


def test_get_deploy_baseline_sha_ignores_a_different_repo():
    from bigas.deploy_baseline_store import (
        get_deploy_baseline_sha,
        record_deploy_baseline,
        reset_deploy_baseline_store_for_tests,
    )

    reset_deploy_baseline_store_for_tests()
    record_deploy_baseline("BIG", "sha-old", repo="mckort/old")
    assert get_deploy_baseline_sha("BIG") == "sha-old"
    assert get_deploy_baseline_sha("BIG", repo="mckort/bigas") == ""
    assert get_deploy_baseline_sha("BIG", repo="Mckort/Old") == "sha-old"
    record_deploy_baseline("AURA", "sha-legacy", repo="")
    assert get_deploy_baseline_sha("AURA", repo="mckort/auralearn") == "sha-legacy"


def _patch_production_branch(monkeypatch, branch="main"):
    class Cfg:
        def base_branch_for_repo(self, repo):
            return branch

    monkeypatch.setattr(
        "bigas.resources.product.jira_automation.config.JiraAutomationConfig.from_env",
        lambda: Cfg(),
    )


def test_record_deploy_baseline_skips_non_production_ref(monkeypatch):
    from bigas.deploy_baseline_store import (
        get_deploy_baseline_sha,
        reset_deploy_baseline_store_for_tests,
    )
    from bigas.resources.devops.pipeline import _record_deploy_baseline_if_needed

    reset_deploy_baseline_store_for_tests()
    _patch_production_branch(monkeypatch, "main")

    class Client:
        def get_workflow_run(self, *args, **kwargs):
            raise AssertionError("a non-production deploy must not read workflow SHAs")

        def get_ref_sha(self, *args, **kwargs):
            raise AssertionError("a non-production deploy must not record a baseline")

    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: Client(),
    )
    _record_deploy_baseline_if_needed(
        {
            "repo": "mckort/bigas",
            "product_repo": "mckort/bigas",
            "project_key": "BIG",
            "ref": "staging-1.2.3",
            "triggered": [{"workflow": "deploy.yml", "run_id": 7}],
        }
    )
    assert get_deploy_baseline_sha("BIG") == ""


def test_record_deploy_baseline_accepts_configured_production_branch(monkeypatch):
    from bigas.deploy_baseline_store import (
        get_deploy_baseline_sha,
        reset_deploy_baseline_store_for_tests,
    )
    from bigas.resources.devops.pipeline import _record_deploy_baseline_if_needed

    reset_deploy_baseline_store_for_tests()
    _patch_production_branch(monkeypatch, "master")

    class Client:
        def get_workflow_run(self, owner, name, run_id):
            return {
                "conclusion": "success",
                "head_sha": "mastersha",
                "updated_at": "2026-12-11T12:00:00Z",
            }

        def get_ref_sha(self, *args, **kwargs):
            raise AssertionError("workflow head_sha should win on the production branch")

    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: Client(),
    )
    _record_deploy_baseline_if_needed(
        {
            "repo": "mckort/auralearn",
            "product_repo": "mckort/auralearn",
            "project_key": "AURA",
            "ref": "master",
            "triggered": [{"workflow": "deploy.yml", "run_id": 8}],
        }
    )
    assert get_deploy_baseline_sha("AURA") == "mastersha"


def test_record_deploy_baseline_uses_product_sha_for_cross_repo(monkeypatch):
    from bigas.deploy_baseline_store import (
        get_deploy_baseline_sha,
        get_deploy_baseline_store,
        reset_deploy_baseline_store_for_tests,
    )
    from bigas.resources.devops.pipeline import _record_deploy_baseline_if_needed

    reset_deploy_baseline_store_for_tests()
    _patch_production_branch(monkeypatch, "main")

    class Client:
        def get_workflow_run(self, *args, **kwargs):
            raise AssertionError("cross-repo baseline must not use the dispatch head_sha")

        def get_ref_sha(self, owner, name, ref):
            assert (owner, name, ref) == ("mckort", "mylifesdeed", "main")
            return "producttip"

    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: Client(),
    )
    _record_deploy_baseline_if_needed(
        {
            "repo": "mckort/gcp-single-vm-webstack",
            "product_repo": "mckort/mylifesdeed",
            "project_key": "MYL",
            "ref": "main",
            "triggered": [{"workflow": "deploy.yml", "run_id": 99}],
        }
    )
    assert get_deploy_baseline_sha("MYL") == "producttip"
    row = get_deploy_baseline_store().get("MYL")
    assert row["repo"] == "mckort/mylifesdeed"
    assert row["sha"] == "producttip"


def test_resolve_deploy_sha_skips_eas_preview(monkeypatch):
    from bigas.resources.devops.pipeline import _resolve_successful_deploy_sha

    class Client:
        def get_workflow_run(self, owner, name, run_id):
            if int(run_id) == 1:
                return {
                    "conclusion": "success",
                    "head_sha": "previewsha",
                    "updated_at": "2026-12-11T13:00:00Z",
                }
            return {
                "conclusion": "success",
                "head_sha": "deploysha",
                "updated_at": "2026-12-11T12:00:00Z",
            }

        def get_ref_sha(self, *args, **kwargs):
            raise AssertionError("a production workflow sha should win over eas-preview")

    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: Client(),
    )
    sha = _resolve_successful_deploy_sha(
        {
            "repo": "mckort/auralearn",
            "product_repo": "mckort/auralearn",
            "ref": "master",
            "triggered": [
                {"workflow": "eas-preview-ios.yml", "run_id": 1},
                {"workflow": "deploy.yml", "run_id": 2},
            ],
        }
    )
    assert sha == "deploysha"


def test_resolve_deploy_sha_eas_preview_alone_uses_product_ref(monkeypatch):
    from bigas.resources.devops.pipeline import _resolve_successful_deploy_sha

    class Client:
        def get_workflow_run(self, owner, name, run_id):
            return {
                "conclusion": "success",
                "head_sha": "previewsha",
                "updated_at": "2026-12-11T13:00:00Z",
            }

        def get_ref_sha(self, owner, name, ref):
            assert (owner, name, ref) == ("mckort", "auralearn", "master")
            return "branchtip"

    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: Client(),
    )
    sha = _resolve_successful_deploy_sha(
        {
            "repo": "mckort/auralearn",
            "product_repo": "mckort/auralearn",
            "ref": "master",
            "triggered": [{"workflow": "eas-preview-ios.yml", "run_id": 1}],
        }
    )
    assert sha == "branchtip"


def test_resume_failure_clears_only_the_matched_project(monkeypatch):
    from bigas.resources.devops.pipeline import _set_deploy_poll

    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    thread_id = thread["thread_id"]
    _set_deploy_poll(thread_id, _running_poll("VFA", 11, "mckort/vcfieldassistant"))
    _set_deploy_poll(thread_id, _running_poll("BIG", 22, "mckort/bigas"))
    vfa = _progress_message(store, thread_id, "VFA", "⏳ Post-check: GitHub Actions is running...")
    big = _progress_message(store, thread_id, "BIG", "⏳ Autofix agent running...")

    def _boom(*_args, **_kwargs):
        raise RuntimeError("resume failed")

    monkeypatch.setattr("bigas.resources.devops.pipeline.poll_deploy_postcheck", _boom)

    result = resume_deploy_postcheck_from_workflow(
        {
            "action": "completed",
            "workflow_run": {"id": 22, "conclusion": "success"},
            "repository": {"name": "bigas", "owner": {"login": "mckort"}},
        }
    )
    assert result["resumed"] == 0
    polls = store.get_thread(thread_id).get("pending_deploy_polls") or {}
    assert "BIG" not in polls
    assert "VFA" in polls
    by_id = {m["message_id"]: m for m in store.list_messages(thread_id)}
    assert by_id[big["message_id"]]["metadata"]["status"] == "complete"
    assert by_id[big["message_id"]]["metadata"]["project_key"] == "BIG"
    assert by_id[vfa["message_id"]]["metadata"]["status"] == "in_progress"
    assert by_id[vfa["message_id"]]["metadata"]["project_key"] == "VFA"


def test_prepare_poll_does_not_block_other_project_deploy(monkeypatch):
    from bigas.resources.devops.pipeline import _set_deploy_poll

    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    thread_id = thread["thread_id"]
    now = datetime.now(timezone.utc).isoformat()
    store.patch_thread(
        thread_id,
        pending_prepare_poll={
            "project_key": "BIG",
            "phase": "autofix",
            "repo": "mckort/bigas",
            "pr_number": 4,
            "started_at": now,
        },
    )
    _set_deploy_poll(thread_id, _running_poll("VFA", 11, "mckort/vcfieldassistant"))
    seen = {"runs": [], "prepare": []}

    def _status(**kwargs):
        seen["runs"].append(kwargs["run_id"])
        return {"workflow_status": "in_progress", "conclusion": None, "html_url": "https://x/11"}

    def _prepare(thread_id, project_key=None):
        seen["prepare"].append(project_key)
        return {"status": "in_progress", "active": True}

    monkeypatch.setattr("bigas.resources.devops.pipeline.get_deployment_status", _status)
    monkeypatch.setattr("bigas.resources.devops.prepare.poll_prepare_followup", _prepare)

    result = poll_deploy_postcheck(thread_id)
    assert seen["prepare"] == ["BIG"]
    assert seen["runs"] == [11]
    assert result["status"] == "in_progress"
    assert result["active"] is True


def test_clearing_keyed_deploy_keeps_unkeyed_poll():
    from bigas.resources.devops.pipeline import _set_deploy_poll

    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    thread_id = thread["thread_id"]
    now = datetime.now(timezone.utc).isoformat()
    _set_deploy_poll(
        thread_id,
        {
            "kind": "gpw",
            "phase": "prepare_staging",
            "repo": "Green-Promo-Wear-Global/GPW",
            "triggered": [{"workflow": "prepare-staging.yml", "run_id": 7}],
            "started_at": now,
        },
    )
    _set_deploy_poll(thread_id, _running_poll("VFA", 11, "mckort/vcfieldassistant"))
    _set_deploy_poll(thread_id, None, project_key="VFA")
    data = store.get_thread(thread_id)
    polls = data.get("pending_deploy_polls") or {}
    assert "VFA" not in polls
    assert polls["_"]["kind"] == "gpw"
    assert data.get("has_pending_deploy_poll") is True
    assert data.get("pending_deploy_poll")["kind"] == "gpw"


@pytest.mark.skip(reason="Requires gpw_staging plugin; see plugins.example/tests/")
def test_gpw_finish_clears_its_map_entry_only(monkeypatch):
    from bigas.plugins.gpw import poll_gpw
    from bigas.resources.devops.pipeline import _set_deploy_poll

    store = get_chat_store()
    thread = store.create_thread("user-1", "devops")
    thread_id = thread["thread_id"]
    now = datetime.now(timezone.utc).isoformat()
    _set_deploy_poll(
        thread_id,
        {
            "kind": "gpw",
            "phase": "prepare_staging",
            "project_key": "GPW-PROD",
            "repo": "Green-Promo-Wear-Global/GPW",
            "triggered": [{"workflow": "prepare-staging.yml", "run_id": 7}],
            "production_sha": "abc123456789",
            "candidate_sha": "def123456789",
            "started_at": now,
        },
    )
    _set_deploy_poll(thread_id, _running_poll("VFA", 11, "mckort/vcfieldassistant"))
    monkeypatch.setattr(
        "bigas.resources.devops.service.get_deployment_status",
        lambda **kwargs: {
            "workflow_status": "completed",
            "conclusion": "success",
            "html_url": "https://example.test/7",
        },
    )

    result = poll_gpw(thread_id)
    assert result["active"] is False
    data = store.get_thread(thread_id)
    polls = data.get("pending_deploy_polls") or {}
    assert "GPW-PROD" not in polls
    assert polls["VFA"]["triggered"][0]["run_id"] == 11
    assert data.get("has_pending_deploy_poll") is True
    assert data.get("pending_deploy_poll")["project_key"] == "VFA"
