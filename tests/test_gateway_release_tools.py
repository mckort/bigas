"""Gateway MCP tools for versioned prepare → risk → deploy (BIG-360)."""
from __future__ import annotations

import pytest

from bigas.gateway import policy
from bigas.gateway import services as gw_services
from bigas.resources.devops.gateway_release import (
    GatewayReleaseError,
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


def test_close_pull_request_posts_comment_on_comments_endpoint(monkeypatch):
    import requests

    from bigas.resources.devops.github_actions import GitHubActionsClient

    calls = []

    class _Resp:
        def __init__(self, status_code=200, payload=None):
            self.status_code = status_code
            self.text = "{}"
            self._payload = payload or {"state": "closed", "number": 12}

        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(f"status {self.status_code}")

        def json(self):
            return self._payload

    def _patch(url, headers=None, json=None, timeout=None):
        calls.append(("patch", url, json))
        return _Resp()

    def _post(url, headers=None, json=None, timeout=None):
        calls.append(("post", url, json))
        return _Resp(status_code=201, payload={"id": 1})

    monkeypatch.setattr("bigas.resources.devops.github_actions.requests.patch", _patch)
    monkeypatch.setattr("bigas.resources.devops.github_actions.requests.post", _post)

    GitHubActionsClient("tok").close_pull_request("acme", "web", 12, comment="stop")
    assert calls[0] == (
        "patch",
        "https://api.github.com/repos/acme/web/pulls/12",
        {"state": "closed"},
    )
    assert calls[1] == (
        "post",
        "https://api.github.com/repos/acme/web/issues/12/comments",
        {"body": "stop"},
    )


def test_close_pull_request_comment_error_raises(monkeypatch):
    import requests

    from bigas.resources.devops.github_actions import GitHubActionsClient

    class _Resp:
        def __init__(self, status_code):
            self.status_code = status_code
            self.text = ""

        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(f"status {self.status_code}")

        def json(self):
            return {"state": "closed"}

    monkeypatch.setattr(
        "bigas.resources.devops.github_actions.requests.patch",
        lambda *args, **kwargs: _Resp(200),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.github_actions.requests.post",
        lambda *args, **kwargs: _Resp(404),
    )
    with pytest.raises(requests.HTTPError):
        GitHubActionsClient("tok").close_pull_request("acme", "web", 12, comment="stop")


def _refuse_restart(**kwargs):
    raise AssertionError("prepare pipeline restarted")


def test_gateway_prepare_deploy_finished_poll_returns_risk(monkeypatch):
    monkeypatch.setattr("bigas.resources.devops.prepare.run_prepare_deploy", _refuse_restart)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda thread_id, project_key=None: {
            "pr_number": 9,
            "pr_url": "https://example.test/pull/9",
            "head_branch": "staging-0.2.0",
            "base_branch": "main",
        },
    )

    def _followup(thread_id, project_key=None):
        from bigas.resources.devops import pipeline as pipe

        pipe._set_pending(
            thread_id,
            {
                "kind": "prepare",
                "project_key": "VFA",
                "version": "0.2.0",
                "release_pr_number": 9,
                "risk": {
                    "risk_level": "low",
                    "summary": "2 files changed.",
                    "total_files_changed": 2,
                },
            },
            project_key="VFA",
        )
        return {"status": "complete", "active": False, "summary": "ready to ship"}

    monkeypatch.setattr("bigas.resources.devops.prepare.poll_prepare_followup", _followup)
    out = gateway_prepare_deploy(agent_id="poll-done", project_key="VFA", version="0.2.0")
    assert out["status"] == "awaiting_confirm"
    assert out["summary"] == "ready to ship"
    assert out["release_pr_number"] == 9
    assert out["risk_level"] == "low"


def test_gateway_prepare_deploy_failed_poll_does_not_restart(monkeypatch):
    monkeypatch.setattr("bigas.resources.devops.prepare.run_prepare_deploy", _refuse_restart)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: {"pr_number": 9},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.poll_prepare_followup",
        lambda *args, **kwargs: {
            "status": "complete",
            "active": False,
            "summary": "Autofix failed",
        },
    )
    with pytest.raises(GatewayReleaseError, match="Autofix failed"):
        gateway_prepare_deploy(agent_id="poll-fail", project_key="VFA", version="0.2.0")


def test_gateway_prepare_deploy_failed_poll_without_summary(monkeypatch):
    monkeypatch.setattr("bigas.resources.devops.prepare.run_prepare_deploy", _refuse_restart)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: {"pr_number": 9},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.poll_prepare_followup",
        lambda *args, **kwargs: {"status": "complete", "active": False},
    )
    with pytest.raises(GatewayReleaseError, match="stopped before a risk report"):
        gateway_prepare_deploy(agent_id="poll-nosum", project_key="VFA", version="0.2.0")


def test_cancel_deploy_closes_pr_number_without_default_version(monkeypatch):
    closed = []

    class _Client:
        def get_pull_request(self, owner, repo, number):
            return {"number": number, "state": "open"}

        def close_pull_request(self, owner, repo, number, comment=None):
            closed.append((owner, repo, number, comment))
            return {"state": "closed"}

    client = _Client()
    monkeypatch.setattr("bigas.resources.devops.prepare._github_client", lambda: client)
    monkeypatch.setattr("bigas.resources.devops.prepare._project_repo", lambda key: "acme/web")
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.resolve_prepare_version",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("default version")),
    )

    out = gateway_cancel_deploy(
        agent_id="cancel-by-number",
        project_key="VFA",
        release_pr_number=44,
        reason="stop",
    )
    assert out["status"] == "cancelled"
    assert out["release_pr_number"] == 44
    assert closed == [("acme", "web", 44, "stop")]


def test_cancel_deploy_finds_non_default_release_pr(monkeypatch):
    closed = []

    class _Client:
        def close_pull_request(self, owner, repo, number, comment=None):
            closed.append((owner, repo, number, comment))
            return {"state": "closed"}

    monkeypatch.setattr(
        "bigas.resources.devops.prepare._github_client", lambda: _Client()
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.list_releases",
        lambda key: [{"name": "1.4.0", "is_default": False}],
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.resolve_prepare_version",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            GatewayReleaseError("No default release version for VFA.")
        ),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release._open_release_prs",
        lambda key, ver: (
            [
                {
                    "number": 55,
                    "base": {"repo": {"full_name": "acme/web"}, "ref": "main"},
                    "head": {"ref": "staging-1.4.0"},
                }
            ]
            if ver == "1.4.0"
            else []
        ),
    )

    out = gateway_cancel_deploy(agent_id="cancel-nondefault", project_key="VFA")
    assert out["status"] == "cancelled"
    assert out["release_pr_number"] == 55
    assert closed[0][2] == 55


def test_cancel_deploy_github_error_is_gateway_error(monkeypatch):
    class _Client:
        def close_pull_request(self, owner, repo, number, comment=None):
            raise RuntimeError("github down")

    monkeypatch.setattr(
        "bigas.resources.devops.prepare._github_client", lambda: _Client()
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.list_releases",
        lambda key: [{"name": "1.4.0"}],
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.resolve_prepare_version",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            GatewayReleaseError("No default release version for VFA.")
        ),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release._open_release_prs",
        lambda key, ver: [{"number": 8, "base": {"repo": {"full_name": "acme/web"}}}],
    )
    with pytest.raises(GatewayReleaseError, match="Could not close release PR #8"):
        gateway_cancel_deploy(agent_id="cancel-gh-err", project_key="VFA")


def test_cancel_deploy_without_version_or_pr_still_errors(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.list_releases", lambda key: []
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.resolve_prepare_version",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            GatewayReleaseError("No default release version for VFA.")
        ),
    )
    with pytest.raises(GatewayReleaseError, match="No default release version"):
        gateway_cancel_deploy(agent_id="cancel-no-version", project_key="VFA")


_RELEASE_PATHS = (
    "/mcp/tools/prepare_deploy",
    "/mcp/tools/get_deploy_risk_report",
    "/mcp/tools/confirm_deploy",
    "/mcp/tools/cancel_deploy",
)


@pytest.fixture
def client():
    from app import create_app

    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


def test_release_endpoints_reject_non_string_project_key(client):
    for path in _RELEASE_PATHS:
        for payload in (
            {"project_key": 12},
            {"project_key": {"k": "VFA"}},
            {},
            {"project_key": "   "},
        ):
            resp = client.post(path, json=payload)
            assert resp.status_code == 400, (path, payload, resp.get_data(as_text=True))
            assert "project_key" in (resp.get_json() or {}).get("error", "")


def test_release_endpoints_run_for_owner_and_outside_agent(client, monkeypatch):
    from bigas.tickets.claims import bound_gateway_agent

    seen = []

    def _record(name):
        def _call(**kwargs):
            seen.append((name, kwargs.get("agent_id"), kwargs.get("project_key")))
            return {"status": "ok", "tool": name}

        return _call

    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.gateway_prepare_deploy",
        _record("prepare_deploy"),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.gateway_get_deploy_risk_report",
        _record("get_deploy_risk_report"),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.gateway_confirm_deploy",
        _record("confirm_deploy"),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.gateway_cancel_deploy",
        _record("cancel_deploy"),
    )
    routes = {
        "/mcp/tools/prepare_deploy": "prepare_deploy",
        "/mcp/tools/get_deploy_risk_report": "get_deploy_risk_report",
        "/mcp/tools/confirm_deploy": "confirm_deploy",
        "/mcp/tools/cancel_deploy": "cancel_deploy",
    }
    agents = (
        {"id": "owner-key", "name": "You", "kind": "owner"},
        {"id": "grok-growth", "name": "Grok", "kind": "agent"},
    )
    for agent in agents:
        for path, name in routes.items():
            with bound_gateway_agent(agent):
                resp = client.post(path, json={"project_key": " VFA "})
            assert resp.status_code == 200, (agent["kind"], path, resp.get_data(as_text=True))
            assert resp.get_json()["tool"] == name
    assert ("prepare_deploy", "owner-key", "VFA") in seen
    assert ("cancel_deploy", "grok-growth", "VFA") in seen


def test_prepare_deploy_endpoint_rejects_missing_agent(client, monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.gateway_prepare_deploy",
        lambda **kwargs: {"status": "ok"},
    )
    resp = client.post("/mcp/tools/prepare_deploy", json={"project_key": "VFA"})
    assert resp.status_code == 400
    assert "gateway token" in resp.get_json()["error"]


def test_prepare_deploy_endpoint_maps_gateway_error(client, monkeypatch):
    from bigas.tickets.claims import bound_gateway_agent

    def _boom(**kwargs):
        raise GatewayReleaseError("prepare stopped")

    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.gateway_prepare_deploy", _boom
    )
    with bound_gateway_agent({"id": "grok-growth", "name": "Grok", "kind": "agent"}):
        resp = client.post("/mcp/tools/prepare_deploy", json={"project_key": "VFA"})
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "prepare stopped"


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


def test_gateway_get_deploy_risk_report_polls_prepare_and_returns_pending(monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    from bigas.chat.db import get_chat_store
    from bigas.resources.devops import pipeline as pipe

    agent_id = "myl-poll"
    thread_id = gateway_thread_id(agent_id)
    get_chat_store().ensure_thread(thread_id, user_id="gateway", agent_id=agent_id)

    poll_calls = []

    def _followup(thread_id, project_key=None):
        poll_calls.append(project_key)
        return {"status": "in_progress", "active": True}

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: {
            "pr_number": 38,
            "pr_url": "https://github.com/mckort/mylifesdeed/pull/38",
            "project_key": "MYL",
            "version": "0.14.0",
            "head_branch": "staging-0.14.0",
            "base_branch": "main",
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.poll_prepare_followup",
        _followup,
    )

    out = gateway_get_deploy_risk_report(agent_id=agent_id, project_key="MYL")
    assert poll_calls == ["MYL"]
    assert out["status"] == "pending"
    assert out["release_pr_number"] == 38
    pending = pipe._all_pendings(thread_id).get("MYL")
    assert pending and pending.get("kind") == "prepare"
    assert pending.get("gateway_preparing") is True


def test_gateway_get_deploy_risk_report_advances_finished_poll_to_ready(monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    from bigas.chat.db import get_chat_store
    from bigas.resources.devops import pipeline as pipe

    agent_id = "myl-ready"
    thread_id = gateway_thread_id(agent_id)
    get_chat_store().ensure_thread(thread_id, user_id="gateway", agent_id=agent_id)
    pipe._set_pending(
        thread_id,
        {
            "kind": "prepare",
            "project_key": "MYL",
            "version": "0.14.0",
            "release_pr_number": 38,
            "gateway_preparing": True,
        },
        project_key="MYL",
    )

    def _followup(thread_id, project_key=None):
        pipe._set_pending(
            thread_id,
            {
                "kind": "prepare",
                "project_key": "MYL",
                "version": "0.14.0",
                "release_pr_number": 38,
                "risk": {
                    "risk_level": "low",
                    "summary": "1 file changed.",
                    "total_files_changed": 1,
                },
            },
            project_key="MYL",
        )
        return {"status": "complete", "active": False}

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: {"pr_number": 38, "project_key": "MYL"},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.poll_prepare_followup",
        _followup,
    )

    out = gateway_get_deploy_risk_report(agent_id=agent_id, project_key="MYL")
    assert out["status"] == "ready"
    assert out["risk_level"] == "low"
    assert out.get("recommended_action") == "confirm_deploy"


def test_gateway_prepare_deploy_placeholder_second_call_stays_in_progress(monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    from bigas.chat.db import get_chat_store
    from bigas.resources.devops import pipeline as pipe

    agent_id = "placeholder-repeat"
    thread_id = gateway_thread_id(agent_id)
    get_chat_store().ensure_thread(thread_id, user_id="gateway", agent_id=agent_id)

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.run_prepare_deploy",
        lambda **kwargs: {
            "status": "complete",
            "summary": "Release PR is open; prepare is still waiting for review/merge.",
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release._open_release_prs",
        lambda key, ver: [
            {
                "number": 38,
                "html_url": "https://github.com/mckort/mylifesdeed/pull/38",
                "head": {"ref": "staging-0.14.0"},
                "base": {"ref": "main"},
            }
        ],
    )

    first = gateway_prepare_deploy(
        agent_id=agent_id, project_key="MYL", version="0.14.0"
    )
    assert first["status"] == "in_progress"
    pending = pipe._all_pendings(thread_id).get("MYL")
    assert pending and pending.get("gateway_preparing") is True
    assert pending.get("release_pr_number") == 38

    second = gateway_prepare_deploy(
        agent_id=agent_id, project_key="MYL", version="0.14.0"
    )
    assert second["status"] == "in_progress"
    assert second["release_pr_number"] == 38
    assert "risk report is missing" not in (second.get("summary") or "").lower()


def test_gateway_prepare_deploy_failed_poll_with_placeholder_surfaces_summary(
    monkeypatch,
):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    from bigas.chat.db import get_chat_store
    from bigas.resources.devops import pipeline as pipe

    agent_id = "placeholder-fail"
    thread_id = gateway_thread_id(agent_id)
    get_chat_store().ensure_thread(thread_id, user_id="gateway", agent_id=agent_id)
    pipe._set_pending(
        thread_id,
        {
            "kind": "prepare",
            "project_key": "VFA",
            "version": "0.2.0",
            "release_pr_number": 9,
            "gateway_preparing": True,
        },
        project_key="VFA",
    )
    monkeypatch.setattr("bigas.resources.devops.prepare.run_prepare_deploy", _refuse_restart)
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: {"pr_number": 9, "project_key": "VFA"},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.poll_prepare_followup",
        lambda *args, **kwargs: {
            "status": "complete",
            "active": False,
            "summary": "Autofix failed",
        },
    )
    with pytest.raises(GatewayReleaseError, match="Autofix failed"):
        gateway_prepare_deploy(agent_id=agent_id, project_key="VFA", version="0.2.0")
    assert pipe._all_pendings(thread_id).get("VFA") is None


def test_gateway_prepare_deploy_keeps_pr_url_from_prepare_result(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.run_prepare_deploy",
        lambda **kwargs: {
            "status": "polling",
            "deploy_poll_active": True,
            "pr_url": "https://github.com/mckort/mylifesdeed/pull/38",
            "summary": "Prepare deploy is running (release PR review or merge).",
        },
    )
    out = gateway_prepare_deploy(agent_id="pr-url", project_key="MYL", version="0.14.0")
    assert out["status"] == "in_progress"
    assert out["pr_url"] == "https://github.com/mckort/mylifesdeed/pull/38"


def test_gateway_get_deploy_risk_report_pr_mismatch_does_not_clobber(monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    from bigas.chat.db import get_chat_store
    from bigas.resources.devops import pipeline as pipe

    agent_id = "pr-mismatch"
    thread_id = gateway_thread_id(agent_id)
    get_chat_store().ensure_thread(thread_id, user_id="gateway", agent_id=agent_id)
    pipe._set_pending(
        thread_id,
        {
            "kind": "prepare",
            "project_key": "MYL",
            "version": "0.14.0",
            "release_pr_number": 38,
            "gateway_preparing": True,
        },
        project_key="MYL",
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: {
            "pr_number": 38,
            "project_key": "MYL",
            "version": "0.14.0",
        },
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.poll_prepare_followup",
        lambda *args, **kwargs: {"status": "in_progress", "active": True},
    )
    with pytest.raises(GatewayReleaseError, match="release PR #99"):
        gateway_get_deploy_risk_report(
            agent_id=agent_id, project_key="MYL", release_pr_number=99
        )
    pending = pipe._all_pendings(thread_id).get("MYL")
    assert pending and pending.get("release_pr_number") == 38


def test_gateway_get_deploy_risk_report_open_pr_placeholder_returns_pending(monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    from bigas.chat.db import get_chat_store
    from bigas.resources.devops import pipeline as pipe

    agent_id = "open-pr-placeholder"
    thread_id = gateway_thread_id(agent_id)
    get_chat_store().ensure_thread(thread_id, user_id="gateway", agent_id=agent_id)
    pipe._set_pending(
        thread_id,
        {
            "kind": "prepare",
            "project_key": "MYL",
            "version": "0.14.0",
            "release_pr_number": 38,
            "gateway_preparing": True,
        },
        project_key="MYL",
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll",
        lambda *args, **kwargs: None,
    )
    out = gateway_get_deploy_risk_report(agent_id=agent_id, project_key="MYL")
    assert out["status"] == "pending"
    assert out["release_pr_number"] == 38


def test_gateway_get_deploy_risk_report_timeout_clears_placeholder(monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    from bigas.chat.db import get_chat_store
    from bigas.resources.devops import pipeline as pipe

    agent_id = "poll-timeout"
    thread_id = gateway_thread_id(agent_id)
    get_chat_store().ensure_thread(thread_id, user_id="gateway", agent_id=agent_id)
    pipe._set_pending(
        thread_id,
        {
            "kind": "prepare",
            "project_key": "MYL",
            "version": "0.14.0",
            "release_pr_number": 38,
            "gateway_preparing": True,
        },
        project_key="MYL",
    )
    polls = {"active": True}

    def _pending_poll(*args, **kwargs):
        if polls["active"]:
            return {"pr_number": 38, "project_key": "MYL", "version": "0.14.0"}
        return None

    def _followup(*args, **kwargs):
        polls["active"] = False
        return {"status": "complete", "active": False}

    monkeypatch.setattr(
        "bigas.resources.devops.prepare.pending_prepare_poll", _pending_poll
    )
    monkeypatch.setattr(
        "bigas.resources.devops.prepare.poll_prepare_followup", _followup
    )
    with pytest.raises(
        GatewayReleaseError, match="stopped before a risk report was ready"
    ):
        gateway_get_deploy_risk_report(agent_id=agent_id, project_key="MYL")
    assert pipe._all_pendings(thread_id).get("MYL") is None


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


def test_release_endpoints_reject_non_object_json(client):
    for path in _RELEASE_PATHS:
        resp = client.post(path, json=["VFA"])
        assert resp.status_code == 400, path
        assert "object" in (resp.get_json() or {}).get("error", "").lower()


def test_cancel_deploy_endpoint_forwards_version(client, monkeypatch):
    from bigas.tickets.claims import bound_gateway_agent

    seen = {}

    def _fake(**kwargs):
        seen.update(kwargs)
        return {"status": "cancelled"}

    monkeypatch.setattr(
        "bigas.resources.devops.gateway_release.gateway_cancel_deploy",
        _fake,
    )
    with bound_gateway_agent({"id": "grok-growth", "name": "Grok", "kind": "agent"}):
        resp = client.post(
            "/mcp/tools/cancel_deploy",
            json={
                "project_key": "VFA",
                "version": "1.2.3",
                "release_pr_number": 4,
                "reason": "no",
            },
        )
    assert resp.status_code == 200
    assert seen["version"] == "1.2.3"
    assert seen["release_pr_number"] == 4
    assert seen["project_key"] == "VFA"
    assert seen["reason"] == "no"
