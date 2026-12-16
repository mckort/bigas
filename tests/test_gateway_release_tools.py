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