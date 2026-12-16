"""Per-project outbound channel matrix and Operate direct-run deploy family."""
from __future__ import annotations

import pytest

from bigas.gateway import policy
from bigas.gateway import services as gw_services
from bigas.gateway.store import reset_gateway_store_for_tests
from bigas.modules.active import reset_active_modules_for_tests
from bigas.oauth.store import reset_oauth_store_for_tests
from bigas.gateway import service as gw


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "on")
    monkeypatch.setenv("BIGAS_MODULES", "core,product,development,gateway")
    monkeypatch.setenv("CURSOR_API_KEY", "test-cursor-key")
    monkeypatch.delenv("BIGAS_PORTFOLIO_PATH", raising=False)
    reset_gateway_store_for_tests()
    reset_oauth_store_for_tests()
    reset_active_modules_for_tests()
    gw.reset_cache_for_tests()
    yield
    reset_gateway_store_for_tests()
    reset_active_modules_for_tests()
    gw.reset_cache_for_tests()


def _agent(*, level="operate", projects=None, outbound=None, services=None):
    lvl = level
    return {
        "id": "grok-growth",
        "name": "grok-growth",
        "kind": "agent",
        "level": lvl,
        "projects": projects or {"MYL": "operate", "BIG": "propose"},
        "services": services or gw_services.preset_services_for_level(lvl),
        "outbound": outbound or {},
    }


def test_normalize_outbound_rejects_email_auto():
    raw = {"MYL": {"x": "auto", "email": "auto", "instagram": "approve"}}
    out = gw_services.normalize_outbound_map(raw)
    assert out["MYL"]["x"] == "auto"
    assert out["MYL"]["email"] == "approve"
    assert "instagram" not in out["MYL"]  # not connected → forced off / dropped


def test_publish_x_auto_allows():
    agent = _agent(outbound={"MYL": {"x": "auto"}})
    decision = policy.decide(
        agent,
        "publish_external_channel",
        arguments={"project_key": "MYL", "channel": "x", "draft_id": "d1", "token": "t"},
    )
    assert decision.outcome == policy.ALLOW


def test_publish_x_approve_holds():
    agent = _agent(outbound={"MYL": {"x": "approve"}})
    decision = policy.decide(
        agent,
        "publish_external_channel",
        arguments={"project_key": "MYL", "channel": "x"},
    )
    assert decision.outcome == policy.HOLD
    assert decision.code == "outbound_approve"


def test_publish_x_off_denies():
    agent = _agent(outbound={})
    decision = policy.decide(
        agent,
        "publish_external_channel",
        arguments={"project_key": "MYL", "channel": "x"},
    )
    assert decision.outcome == policy.DENY
    assert decision.code == "outbound_off"


def test_publish_requires_operate_project():
    agent = _agent(
        level="propose",
        projects={"MYL": "propose"},
        outbound={"MYL": {"x": "auto"}},
        services=gw_services.preset_services_for_level("propose"),
    )
    decision = policy.decide(
        agent,
        "publish_external_channel",
        arguments={"project_key": "MYL", "channel": "x"},
    )
    assert decision.outcome == policy.DENY
    assert decision.code in ("outbound_level_too_low", "level_too_low")


def test_email_recipients_approve_holds_never_auto():
    agent = _agent(outbound={"MYL": {"email": "approve"}})
    decision = policy.decide(
        agent,
        "list_board_recipients",
        arguments={"project_key": "MYL", "board_id": "b1"},
    )
    assert decision.outcome == policy.HOLD
    assert decision.code == "outbound_approve"


def test_discord_post_side_effect_uses_outbound():
    agent = _agent(outbound={"MYL": {"discord": "auto"}})
    decision = policy.decide(
        agent,
        "fetch_analytics_report",
        arguments={"project_key": "MYL", "post_to_discord": True},
    )
    assert decision.outcome == policy.ALLOW

    agent_off = _agent(outbound={})
    denied = policy.decide(
        agent_off,
        "fetch_analytics_report",
        arguments={"project_key": "MYL", "post_to_discord": True},
    )
    assert denied.outcome == policy.DENY
    assert denied.code == "outbound_off"


def test_operate_create_release_notes_runs_direct():
    agent = _agent()
    assert policy.operate_act_runs_direct(
        agent, "create_release_notes", {"project_key": "MYL"}
    )
    decision = policy.decide(
        agent,
        "create_release_notes",
        arguments={"project_key": "MYL", "version": "1.0.0"},
    )
    assert decision.outcome == policy.ALLOW


def test_operate_cherry_pick_runs_direct():
    agent = _agent()
    decision = policy.decide(
        agent,
        "cherry_pick_hotfix",
        arguments={"project_key": "MYL", "pr_number": 1},
    )
    assert decision.outcome == policy.ALLOW


def test_fix_failed_deployment_runs_direct_on_operate():
    agent = _agent()
    decision = policy.decide(
        agent,
        "fix_failed_deployment",
        arguments={"project_key": "MYL", "repo": "mckort/mylifesdeed"},
    )
    assert decision.outcome == policy.ALLOW


def test_propose_project_cannot_run_deploy_direct():
    agent = _agent(projects={"MYL": "propose", "BIG": "propose"})
    assert not policy.operate_act_runs_direct(
        agent, "trigger_deployment", {"project_key": "MYL"}
    )
