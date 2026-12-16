"""Gateway scoped auto-run policy for autofix_pr (BIG-351)."""
from __future__ import annotations

import pytest

from bigas.gateway import policy
from bigas.gateway import service as gw
from bigas.gateway import tiers
from bigas.gateway.autofix_policy import (
    AUTO_ALLOW_AUDIT_REASON,
    evaluate_autofix_pr_auto_run,
)
from bigas.gateway.store import reset_gateway_store_for_tests
from bigas.oauth.store import reset_oauth_store_for_tests
from bigas.tickets.store import get_ticket_store


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "on")
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    reset_gateway_store_for_tests()
    reset_oauth_store_for_tests()
    gw.reset_cache_for_tests()
    yield
    reset_gateway_store_for_tests()
    gw.reset_cache_for_tests()


def _agent(level: str = "propose", **extra):
    from bigas.gateway import services as gw_services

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


def _pr(base: str = "develop", *, labels=None):
    return {
        "html_url": "https://github.com/mckort/bigas/pull/9",
        "base": {"ref": base},
        "labels": [{"name": n} for n in (labels or [])],
    }


def test_autofix_not_irreversible():
    assert "autofix_pr" not in tiers.IRREVERSIBLE_TOOLS
    assert tiers.scoped_auto_kind("autofix_pr") == "pipeline_prs"
    assert tiers.safety_tag_for_tool("autofix_pr")["scoped_auto"] == "pipeline_prs"


def test_autofix_allowed_on_pipeline_pr_develop(monkeypatch):
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy._fetch_pr",
        lambda repo, pr_number: _pr("develop"),
    )
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy.find_pipeline_ticket_for_pr",
        lambda *a, **k: {"key": "BIG-1", "status": "In Progress (AI)"},
    )
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy.autofix_loop_or_cooldown_blocks",
        lambda *a, **k: False,
    )
    agent = _agent("propose")
    ok, reason = evaluate_autofix_pr_auto_run(
        agent,
        {"repo": "mckort/bigas", "pr_number": 9, "project_key": "BIG"},
    )
    assert ok is True
    assert reason == AUTO_ALLOW_AUDIT_REASON

    decision = gw.check(
        agent,
        "autofix_pr",
        arguments={"repo": "mckort/bigas", "pr_number": 9, "project_key": "BIG"},
    )
    assert decision.outcome == policy.ALLOW
    assert decision.code == "pipeline_pr_auto_allowed"


def test_autofix_allowed_via_label_fallback(monkeypatch):
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy._fetch_pr",
        lambda repo, pr_number: _pr("staging-qa", labels=["bigas-pipeline"]),
    )
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy.find_pipeline_ticket_for_pr",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy.autofix_loop_or_cooldown_blocks",
        lambda *a, **k: False,
    )
    agent = _agent("propose")
    assert evaluate_autofix_pr_auto_run(
        agent,
        {"repo": "mckort/bigas", "pr_number": 9, "project_key": "BIG"},
    ) == (True, AUTO_ALLOW_AUDIT_REASON)


def test_autofix_gated_on_prod_branch(monkeypatch):
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy._fetch_pr",
        lambda repo, pr_number: _pr("main"),
    )
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy.find_pipeline_ticket_for_pr",
        lambda *a, **k: {"key": "BIG-1", "status": "In Progress (AI)"},
    )
    agent = _agent("propose")
    ok, reason = evaluate_autofix_pr_auto_run(
        agent,
        {"repo": "mckort/bigas", "pr_number": 9, "project_key": "BIG"},
    )
    assert ok is False
    assert "autofix_auto_bases" in reason

    decision = gw.check(
        agent,
        "autofix_pr",
        arguments={"repo": "mckort/bigas", "pr_number": 9, "project_key": "BIG"},
    )
    assert decision.outcome == policy.HOLD
    assert decision.code == "approval_required_autofix"


def test_autofix_gated_on_human_pr(monkeypatch):
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy._fetch_pr",
        lambda repo, pr_number: _pr("develop"),
    )
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy.find_pipeline_ticket_for_pr",
        lambda *a, **k: None,
    )
    agent = _agent("propose")
    ok, _ = evaluate_autofix_pr_auto_run(
        agent,
        {"repo": "mckort/bigas", "pr_number": 9, "project_key": "BIG"},
    )
    assert ok is False
    assert gw.check(
        agent,
        "autofix_pr",
        arguments={"repo": "mckort/bigas", "pr_number": 9, "project_key": "BIG"},
    ).code == "approval_required_autofix"


def test_autofix_gated_on_force_flag(monkeypatch):
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy._fetch_pr",
        lambda repo, pr_number: _pr("develop"),
    )
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy.find_pipeline_ticket_for_pr",
        lambda *a, **k: {"key": "BIG-1", "status": "In Progress (AI)"},
    )
    agent = _agent("propose")
    ok, reason = evaluate_autofix_pr_auto_run(
        agent,
        {"repo": "mckort/bigas", "pr_number": 9, "force": True, "project_key": "BIG"},
    )
    assert ok is False
    assert "force" in reason
    assert gw.check(
        agent,
        "autofix_pr",
        {
            "repo": "mckort/bigas",
            "pr_number": 9,
            "force": True,
            "project_key": "BIG",
        },
    ).code == "approval_required_autofix"


def test_autofix_gated_when_loop_guard_tripped(monkeypatch):
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy._fetch_pr",
        lambda repo, pr_number: _pr("develop"),
    )
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy.find_pipeline_ticket_for_pr",
        lambda *a, **k: {"key": "BIG-1", "status": "In Progress (AI)"},
    )
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy.autofix_loop_or_cooldown_blocks",
        lambda *a, **k: True,
    )
    agent = _agent("propose")
    ok, reason = evaluate_autofix_pr_auto_run(
        agent,
        {"repo": "mckort/bigas", "pr_number": 9, "project_key": "BIG"},
    )
    assert ok is False
    assert "guard" in reason


def test_autofix_gated_for_look_agent(monkeypatch):
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy._fetch_pr",
        lambda repo, pr_number: _pr("develop"),
    )
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy.find_pipeline_ticket_for_pr",
        lambda *a, **k: {"key": "BIG-1", "status": "In Progress (AI)"},
    )
    monkeypatch.setattr(
        "bigas.gateway.autofix_policy.autofix_loop_or_cooldown_blocks",
        lambda *a, **k: False,
    )
    agent = _agent("look")
    assert policy.decide(
        agent,
        "autofix_pr",
        arguments={"project_key": "BIG", "repo": "mckort/bigas", "pr_number": 9},
    ).outcome == policy.DENY


def test_find_pipeline_ticket_by_review_url():
    store = get_ticket_store()
    board = store.create_board("u1", name="Big", project_key="BIG")
    ticket = store.create_ticket(
        board["board_id"],
        title="Implement",
        status="In Progress (AI)",
        user_id="u1",
    )
    pr_url = "https://github.com/mckort/bigas/pull/42"
    store.update_ticket(
        ticket["ticket_id"],
        review={"pr_url": pr_url, "pr_title": "BIG-1: x", "items": []},
    )
    from bigas.gateway.autofix_policy import find_pipeline_ticket_for_pr

    found = find_pipeline_ticket_for_pr(pr_url, project_keys=["BIG"])
    assert found and found.get("ticket_id") == ticket["ticket_id"]


def test_gateway_whoami_lists_scoped_autofix():
    from bigas.gateway import services as gw_services

    gw.connect_agent("grok", "propose")
    agent = gw.update_agent(
        "grok",
        projects={k: "propose" for k in gw_services.portfolio_keys_for_ui()},
    )
    tools = ["autofix_pr", "gateway_whoami", "fix_failed_deployment"]
    data = gw.whoami(agent, tools)
    assert "autofix_pr" in data["runs_directly"]
    assert "autofix_pr" in data["scoped_auto_tools"]
    assert data["scoped_auto_tools"]["autofix_pr"]["scope"] == "pipeline_prs"
    assert data["safety_tags"]["autofix_pr"]["irreversible"] is False
    assert "fix_failed_deployment" in data["needs_owner_approval"]


def test_fix_failed_deployment_still_safety_gated():
    agent = _agent("propose")
    d = policy.decide(agent, "fix_failed_deployment", arguments={"project_key": "BIG"})
    assert d.outcome == policy.HOLD
    assert d.code == "approval_required_safety_tier"