"""Gateway MCP tools for versioned prepare → risk → deploy (BIG-360)."""
from __future__ import annotations

import pytest

from bigas.gateway import policy
from bigas.gateway import services as gw_services
from bigas.resources.devops.gateway_release import (
    gateway_cancel_deploy,
    gateway_confirm_deploy,
    gateway_get_deploy_risk_report,
    gateway_prepare_deploy,
    gateway_thread_id,
)


RELEASE_TOOLS = (
    "prepare_deploy",
    "get_deploy_risk_report",
    "confirm_deploy",
    "cancel_deploy",
)


def _agent(level: str, **extra):
    row = {
        "id": "g",
        "name": "grok",
        "kind": "agent",
        "level": level,
        "projects": {k: level for k in gw_services.portfolio_keys_for_ui()},
        "services": gw_services.preset_services_for_level(level),
    }
    row.update(extra)
    return row


@pytest.mark.parametrize("tool", RELEASE_TOOLS)
@pytest.mark.parametrize("level", ["look", "propose"])
def test_release_tools_hidden_from_look_and_propose(level, tool):
    agent = _agent(level)
    agent["services"] = {**agent["services"], "deploy_sites": gw_services.SERVICE_WRITE}
    assert not policy.tool_visible(agent, tool)
    d = policy.decide(agent, tool, arguments={"project_key": "BIG"})
    assert d.outcome == policy.DENY


@pytest.mark.parametrize("tool", RELEASE_TOOLS)
def test_release_tools_visible_for_operate(tool):
    agent = _agent("operate")
    agent["services"] = {**agent["services"], "deploy_sites": gw_services.SERVICE_WRITE}
    assert policy.tool_visible(agent, tool)
    d = policy.decide(agent, tool, arguments={"project_key": "BIG"})
    assert d.outcome == policy.ALLOW


def test_propose_global_myl_operate_sees_release_tools():
    agent = _agent("propose", projects={k: "propose" for k in gw_services.portfolio_keys_for_ui()})
    agent["projects"]["MYL"] = "operate"
    agent["services"] = {**agent["services"], "deploy_sites": gw_services.SERVICE_WRITE}
    for tool in RELEASE_TOOLS:
        assert policy.tool_visible(agent, tool)
    d = policy.decide(agent, "prepare_deploy", arguments={"project_key": "MYL"})
    assert d.outcome == policy.ALLOW
    denied = policy.decide(agent, "prepare_deploy", arguments={"project_key": "BIG"})
    assert denied.outcome == policy.DENY


def test_release_tools_run_without_safety_hold(monkeypatch):
    agent = _agent("operate")
    agent["services"] = {**agent["services"], "deploy_sites": gw_services.SERVICE_WRITE}
    for tool in ("prepare_deploy", "confirm_deploy"):
        d = policy.decide(
            agent, tool, arguments={"project_key": "BIG"}, used={"approval_requests_per_day": 99}
        )
        assert d.outcome == policy.ALLOW, tool


def test_gateway_risk_report_roundtrip(monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    from bigas.chat.db import get_chat_store
    from bigas.resources.devops import pipeline as pipe

    agent_id = "outside-test"
    thread_id = gateway_thread_id(agent_id)
    get_chat_store().ensure_thread(thread_id, user_id="gateway", agent_id=agent_id)
    risk = {
        "risk_level": "low",
        "summary": "2 files changed.",
        "total_files_changed": 2,
        "head_ref": "main",
        "repo": "acme/web",
    }
    pending = {
        "kind": "prepare",
        "project_key": "VFA",
        "version": "0.2.0",
        "risk": risk,
        "release_pr_number": 12,
    }
    pipe._set_pending(thread_id, pending, project_key="VFA")

    out = gateway_get_deploy_risk_report(agent_id=agent_id, project_key="VFA")
    assert out["risk_level"] == "low"
    assert out["file_changes_count"] == 2
    assert "2 files changed" in out["risk_report"]

    def _fake_start(**kwargs):
        return {"status": "in_progress", "summary": "deploying", "deploy_poll_active": True}

    monkeypatch.setattr(pipe, "start_confirmed_deploy", _fake_start)
    confirm = gateway_confirm_deploy(agent_id=agent_id, project_key="VFA")
    assert confirm["status"] == "deploying"

    pipe._set_pending(thread_id, pending, project_key="VFA")
    cancelled = gateway_cancel_deploy(agent_id=agent_id, project_key="VFA")
    assert cancelled["status"] == "cancelled"


def test_gateway_prepare_deploy_uses_prepare_pipeline(monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    from bigas.tickets.release_store import get_release_store

    get_release_store().create_release("VFA", name="0.2.0", is_default=True)

    calls = []

    def _fake_prepare(**kwargs):
        calls.append(kwargs)
        return {"status": "complete", "summary": "ready"}

    def _fake_pending(thread_id, project_key=None):
        return None

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.run_prepare_deploy", _fake_prepare
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll", _fake_pending
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release._pending_for_project",
        lambda *a, **k: (
            {
                "kind": "prepare",
                "project_key": "VFA",
                "version": "0.2.0",
                "risk": {"risk_level": "low", "summary": "ok"},
            },
            None,
        ),
    )

    out = gateway_prepare_deploy(agent_id="agent-1", project_key="VFA", version="0.2.0")
    assert out["status"] == "awaiting_confirm"
    assert calls and calls[0]["project_key"] == "VFA"


def test_release_tools_require_project_key_when_arguments_missing():
    agent = _agent("operate")
    agent["services"] = {**agent["services"], "deploy_sites": gw_services.SERVICE_WRITE}
    for tool in RELEASE_TOOLS:
        assert policy.tool_visible(agent, tool)
        missing = policy.decide(agent, tool)
        empty = policy.decide(agent, tool, arguments={})
        assert missing.outcome == policy.DENY
        assert empty.outcome == policy.DENY
        assert missing.code == empty.code == "level_too_low"
        allowed = policy.decide(agent, tool, arguments={"project_key": "BIG"})
        assert allowed.outcome == policy.ALLOW
    groups = policy.explain(agent, RELEASE_TOOLS)
    assert groups["runs"] == sorted(RELEASE_TOOLS)
    assert groups["not_available"] == []


def test_gateway_prepare_deploy_keeps_active_poll_version(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: {
            "version": "1.4.0",
            "pr_number": 9,
            "pr_url": "https://example/9",
            "head_branch": "staging-1.4.0",
            "base_branch": "main",
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.poll_prepare_followup",
        lambda *args, **kwargs: {"status": "in_progress", "active": True},
    )

    def _should_not_run(**kwargs):
        raise AssertionError("run_prepare_deploy should not run while a poll is active")

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.run_prepare_deploy",
        _should_not_run,
    )
    out = gateway_prepare_deploy(agent_id="agent-1", project_key="VFA", version="0.2.0")
    assert out["status"] == "in_progress"
    assert out["version"] == "1.4.0"
    assert out["release_pr_number"] == 9


def test_gateway_prepare_deploy_completed_poll_does_not_restart(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: {"version": "0.2.0", "pr_number": 12},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.poll_prepare_followup",
        lambda *args, **kwargs: {"status": "complete", "active": False, "summary": "risk ok"},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release._pending_for_project",
        lambda *args, **kwargs: (
            {
                "kind": "prepare",
                "project_key": "VFA",
                "version": "0.2.0",
                "release_pr_number": 12,
                "risk": {"risk_level": "low", "summary": "ok", "total_files_changed": 1},
            },
            None,
        ),
    )

    def _should_not_run(**kwargs):
        raise AssertionError("completed follow-up must not start another prepare")

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.run_prepare_deploy",
        _should_not_run,
    )
    out = gateway_prepare_deploy(agent_id="agent-1", project_key="VFA", version="0.2.0")
    assert out["status"] == "awaiting_confirm"
    assert out["release_pr_number"] == 12
    assert out["summary"] == "risk ok"


def test_gateway_prepare_deploy_followup_failure_is_surfaced(monkeypatch):
    from bigas.resources.devops.gateway_release import GatewayReleaseError

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: {"version": "0.2.0", "pr_number": 12},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.poll_prepare_followup",
        lambda *args, **kwargs: {
            "status": "failed",
            "active": False,
            "summary": "Merged before review findings were fixed.",
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release._pending_for_project",
        lambda *args, **kwargs: (None, "No prepared deploy is waiting for this agent."),
    )

    def _should_not_run(**kwargs):
        raise AssertionError("failed follow-up must not start another prepare")

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.run_prepare_deploy",
        _should_not_run,
    )
    with pytest.raises(GatewayReleaseError, match="Merged before review findings were fixed"):
        gateway_prepare_deploy(agent_id="agent-1", project_key="VFA", version="0.2.0")


def test_gateway_cancel_deploy_wraps_github_error(monkeypatch):
    import requests

    from bigas.resources.devops.gateway_release import GatewayReleaseError

    cleared = []
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.clear_prepare_poll",
        lambda *args, **kwargs: cleared.append(True),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release._open_release_prs",
        lambda key, ver: [{"number": 8, "base": {"repo": {"full_name": "acme/web"}}}],
    )

    class Client:
        def close_pull_request(self, *args, **kwargs):
            raise requests.HTTPError("404 Client Error")

    monkeypatch.setattr("bigas.resources.devops.prepare._github_client", lambda: Client())
    with pytest.raises(GatewayReleaseError, match="Could not close release PR #8"):
        gateway_cancel_deploy(agent_id="agent-1", project_key="VFA", version="1.2.3")
    assert cleared == []


def test_gateway_cancel_deploy_by_pr_number_skips_default_version(monkeypatch):
    closed = {}

    def _default_version(key):
        raise AssertionError("default release should not be required")

    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.default_fix_version",
        _default_version,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare._project_repo",
        lambda key: "acme/web",
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.clear_prepare_poll",
        lambda *args, **kwargs: None,
    )

    class Client:
        def close_pull_request(self, owner, repo, number, comment=None):
            closed["repo"] = f"{owner}/{repo}"
            closed["number"] = number
            closed["comment"] = comment

    monkeypatch.setattr("bigas.resources.devops.prepare._github_client", lambda: Client())
    out = gateway_cancel_deploy(
        agent_id="agent-1",
        project_key="VFA",
        release_pr_number=44,
        reason="stop",
    )
    assert out["status"] == "cancelled"
    assert out["release_pr_number"] == 44
    assert closed == {"repo": "acme/web", "number": 44, "comment": "stop"}


def test_gateway_cancel_deploy_uses_explicit_version(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.clear_prepare_poll",
        lambda *args, **kwargs: None,
    )

    def _prs(key, ver):
        seen["version"] = ver
        return [{"number": 7, "base": {"repo": {"full_name": "acme/web"}}}]

    monkeypatch.setattr("bigas.resources.devops.gateway_release._open_release_prs", _prs)

    class Client:
        def close_pull_request(self, *args, **kwargs):
            return {}

    monkeypatch.setattr("bigas.resources.devops.prepare._github_client", lambda: Client())
    out = gateway_cancel_deploy(agent_id="agent-1", project_key="VFA", version="1.2.3")
    assert out["release_pr_number"] == 7
    assert seen["version"] == "1.2.3"


@pytest.mark.parametrize(
    "path",
    [
        "/mcp/tools/prepare_deploy",
        "/mcp/tools/get_deploy_risk_report",
        "/mcp/tools/confirm_deploy",
        "/mcp/tools/cancel_deploy",
    ],
)
def test_release_endpoints_reject_bad_json(path):
    from flask import Flask

    from bigas.resources.devops.endpoints import devops_bp

    app = Flask(__name__)
    app.register_blueprint(devops_bp)
    client = app.test_client()
    array = client.post(path, json=["VFA"])
    assert array.status_code == 400
    assert "object" in array.get_json()["error"].lower()
    bad_key = client.post(path, json={"project_key": 12})
    assert bad_key.status_code == 400
    assert "project_key" in bad_key.get_json()["error"].lower()


def test_cancel_deploy_endpoint_forwards_version(monkeypatch):
    from flask import Flask

    from bigas.resources.devops.endpoints import devops_bp

    seen = {}

    def _fake(**kwargs):
        seen.update(kwargs)
        return {"status": "cancelled"}

    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.gateway_cancel_deploy",
        _fake,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.endpoints._gateway_outside_agent_id",
        lambda: "agent-1",
    )
    app = Flask(__name__)
    app.register_blueprint(devops_bp)
    resp = app.test_client().post(
        "/mcp/tools/cancel_deploy",
        json={"project_key": "VFA", "version": "1.2.3", "release_pr_number": 4, "reason": "no"},
    )
    assert resp.status_code == 200
    assert seen["version"] == "1.2.3"
    assert seen["release_pr_number"] == 4
    assert seen["project_key"] == "VFA"
    assert seen["reason"] == "no"