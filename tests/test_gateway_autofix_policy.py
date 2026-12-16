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


def test_autofix_rejects_repo_outside_portfolio():
    agent = _agent("propose")
    ok, reason = evaluate_autofix_pr_auto_run(
        agent,
        {"project_key": "BIG", "repo": "evil/not-in-portfolio", "pr_number": 9},
    )
    assert ok is False
    assert "portfolio" in reason

    decision = gw.check(
        agent,
        "autofix_pr",
        arguments={"project_key": "BIG", "repo": "evil/not-in-portfolio", "pr_number": 9},
    )
    assert decision.outcome == policy.HOLD
    assert decision.code == "approval_required_autofix"


def test_autofix_rejects_project_key_that_does_not_match_pr_repo():
    agent = _agent("propose")
    ok, reason = evaluate_autofix_pr_auto_run(
        agent,
        {"project_key": "BIG", "pr_url": "https://github.com/mckort/roadpal/pull/9"},
    )
    assert ok is False
    assert "does not match" in reason


def test_autofix_denies_when_repo_project_is_off():
    agent = _agent("propose", projects={"BIG": "propose", "WAYW": "off"})
    ok, reason = evaluate_autofix_pr_auto_run(
        agent,
        {"project_key": "BIG", "repo": "mckort/roadpal", "pr_number": 9},
    )
    assert ok is False
    assert "not authorized" in reason


def test_autofix_denies_when_repo_project_is_look():
    agent = _agent("propose", projects={"BIG": "propose", "WAYW": "look"})
    ok, reason = evaluate_autofix_pr_auto_run(
        agent,
        {"project_key": "BIG", "repo": "mckort/roadpal", "pr_number": 9},
    )
    assert ok is False
    assert "Propose" in reason


def test_empty_autofix_auto_bases_disables_scoped_auto(monkeypatch):
    from bigas.gateway.autofix_policy import base_branch_auto_allowed
    from bigas.portfolio import autofix_auto_bases_for_repo, reload_portfolio_config

    monkeypatch.setenv(
        "BIGAS_PORTFOLIO_CONFIG",
        "projects:\n"
        "  - key: BIG\n"
        "    repo: mckort/bigas\n"
        "    branch: main\n"
        "    autofix_auto_bases: []\n",
    )
    reload_portfolio_config()
    assert autofix_auto_bases_for_repo("mckort/bigas") == []
    assert base_branch_auto_allowed("mckort/bigas", "develop") is False

    monkeypatch.setenv(
        "BIGAS_PORTFOLIO_CONFIG",
        "projects:\n"
        "  - key: BIG\n"
        "    repo: mckort/bigas\n"
        "    branch: main\n"
        "    autofix_auto_bases: [' ', '']\n",
    )
    reload_portfolio_config()
    assert autofix_auto_bases_for_repo("mckort/bigas") == []

    monkeypatch.setenv(
        "BIGAS_PORTFOLIO_CONFIG",
        "projects:\n"
        "  - key: BIG\n"
        "    repo: mckort/bigas\n"
        "    branch: main\n",
    )
    reload_portfolio_config()
    assert autofix_auto_bases_for_repo("mckort/bigas") == ["develop", "staging-*"]


def test_base_branch_match_is_case_sensitive():
    from bigas.gateway.autofix_policy import base_branch_auto_allowed

    assert base_branch_auto_allowed("mckort/bigas", "develop") is True
    assert base_branch_auto_allowed("mckort/bigas", "Develop") is False
    assert base_branch_auto_allowed("mckort/bigas", "staging-qa") is True


def test_find_pipeline_ticket_does_not_match_pr_number_prefix():
    store = get_ticket_store()
    board = store.create_board("u1", name="Big", project_key="BIG")
    other = store.create_ticket(
        board["board_id"],
        title="Later PR",
        status="In Progress (AI)",
        description=(
            "Notes https://github.com/mckort/bigas/pull/10 "
            "and https://github.com/McKort/Bigas/pull/123"
        ),
        user_id="u1",
    )
    exact = store.create_ticket(
        board["board_id"],
        title="First PR",
        status="In Progress (AI)",
        description="Linked https://github.com/mckort/bigas/pull/1",
        user_id="u1",
    )
    from bigas.gateway.autofix_policy import find_pipeline_ticket_for_pr

    assert (
        find_pipeline_ticket_for_pr(
            "https://github.com/mckort/bigas/pull/1",
            project_keys=["BIG"],
        ).get("ticket_id")
        == exact["ticket_id"]
    )
    found_ten = find_pipeline_ticket_for_pr(
        "https://github.com/mckort/bigas/pull/10/",
        project_keys=["BIG"],
    )
    assert found_ten and found_ten.get("ticket_id") == other["ticket_id"]
    assert (
        find_pipeline_ticket_for_pr(
            "https://github.com/mckort/bigas/pull/12",
            project_keys=["BIG"],
        )
        is None
    )


def test_cooldown_missing_timestamp_blocks(monkeypatch):
    state = {"message": "BIG-351: [bigas-autofix] fix review", "committed_at": None}

    class _GitHub:
        def __init__(self, token):
            self.token = token

        def count_autofix_rounds(self, owner, name, pr_number):
            return 0, 0

        def get_pr_head_commit_meta(self, owner, name, pr_number):
            return "abc", state["message"], state["committed_at"]

    monkeypatch.setattr(
        "bigas.resources.cto.pr_review.github_client.GitHubPRCommentClient",
        _GitHub,
    )
    monkeypatch.setenv("BIGAS_CTO_AUTOFIX_COOLDOWN_SECONDS", "600")
    from bigas.gateway.autofix_policy import autofix_loop_or_cooldown_blocks

    assert autofix_loop_or_cooldown_blocks("mckort/bigas", 9, force=False) is True
    state["committed_at"] = "not-a-timestamp"
    assert autofix_loop_or_cooldown_blocks("mckort/bigas", 9, force=False) is True
    state["message"] = "BIG-351: regular commit"
    state["committed_at"] = None
    assert autofix_loop_or_cooldown_blocks("mckort/bigas", 9, force=False) is False


def test_ensure_pipeline_pr_label_warns_on_http_error(caplog, monkeypatch):
    import logging

    import requests

    from bigas.github_refs import ensure_pipeline_pr_label

    class _Resp:
        status_code = 422

        def raise_for_status(self):
            raise requests.HTTPError("422 Client Error")

    monkeypatch.setattr("requests.post", lambda *args, **kwargs: _Resp())
    with caplog.at_level(logging.WARNING):
        ensure_pipeline_pr_label(repo="mckort/bigas", pr_number=9, github_token="t")
    assert "bigas-pipeline" in caplog.text
    assert "mckort/bigas#9" in caplog.text
