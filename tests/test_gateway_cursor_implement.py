"""Cursor implement derived from Propose/Operate project level."""
from __future__ import annotations

import pytest

from bigas.gateway import policy, service as gw
from bigas.gateway import services as gw_services
from bigas.gateway.store import reset_gateway_store_for_tests
from bigas.modules.active import reset_active_modules_for_tests
from bigas.oauth.store import reset_oauth_store_for_tests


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


def _agent(level: str, **extra):
    return {
        "id": "grok-growth",
        "name": "grok-growth",
        "kind": "agent",
        "level": level,
        "projects": {"MYL": level, "BIG": level},
        "services": gw_services.preset_services_for_level(level),
        "outbound": {},
        **extra,
    }


def test_preset_does_not_store_cursor_implement_write():
    for level in ("look", "propose", "operate"):
        services = gw_services.preset_services_for_level(level)
        assert services["cursor_implement"] == gw_services.SERVICE_OFF
    assert "cursor_implement" not in {row["id"] for row in gw_services.catalog_for_api()}


def test_propose_enables_effective_cursor_implement():
    agent = _agent("propose")
    assert gw_services.effective_cursor_implement_mode(agent) == gw_services.SERVICE_WRITE
    assert gw_services.agent_may_cursor_implement(agent, project_key="MYL")


def test_look_cannot_cursor_implement():
    agent = _agent("look")
    assert gw_services.effective_cursor_implement_mode(agent) == gw_services.SERVICE_OFF
    assert not gw_services.agent_may_cursor_implement(agent, project_key="MYL")


def test_effective_cursor_implement_requires_development_module(monkeypatch):
    agent = _agent("propose")
    assert gw_services.effective_cursor_implement_mode(agent) == gw_services.SERVICE_WRITE
    monkeypatch.setenv("BIGAS_MODULES", "core,gateway")
    reset_active_modules_for_tests()
    assert gw_services.effective_cursor_implement_mode(agent) == gw_services.SERVICE_OFF


def test_effective_cursor_implement_respects_monthly_cap(monkeypatch):
    from bigas.gateway import budget

    agent = _agent("operate")
    monkeypatch.setattr(
        budget,
        "check_cursor_implement_launch",
        lambda: "Monthly Cursor implementation cap reached (1 runs).",
    )
    assert gw_services.effective_cursor_implement_mode(agent) == gw_services.SERVICE_OFF


def test_gateway_whoami_reports_effective_cursor_implement():
    agent = _agent("propose")
    payload = gw.whoami(agent, ["update_ticket", "run_up_next"])
    assert payload["services"]["cursor_implement"] == gw_services.SERVICE_WRITE


def test_update_ticket_to_implement_denied_for_look():
    agent = _agent("look")
    decision = policy.decide(
        agent,
        "update_ticket",
        arguments={"issue_key": "MYL-1", "status": "In Progress (AI)"},
    )
    assert decision.outcome == policy.DENY
    assert decision.code == "cursor_implement_off"


def test_update_ticket_to_implement_allowed_for_propose():
    agent = _agent("propose")
    decision = policy.decide(
        agent,
        "update_ticket",
        arguments={"issue_key": "MYL-1", "status": "In Progress (AI)"},
    )
    assert decision.outcome == policy.ALLOW


def test_update_ticket_to_implement_allowed_for_operate():
    agent = _agent("operate")
    decision = policy.decide(
        agent,
        "update_ticket",
        arguments={"issue_key": "MYL-1", "status": "In Progress (AI)"},
    )
    assert decision.outcome == policy.ALLOW


def test_global_propose_with_project_operate_may_implement():
    agent = _agent(
        "propose",
        projects={"MYL": "operate", "BIG": "propose"},
        services=gw_services.preset_services_for_level("propose"),
    )
    decision = policy.decide(
        agent,
        "update_ticket",
        arguments={"issue_key": "MYL-1", "status": "In Progress (AI)"},
    )
    assert decision.outcome == policy.ALLOW


def test_update_ticket_to_implement_denied_when_portfolio_repo_missing():
    agent = _agent("operate")
    agent["projects"] = {**agent["projects"], "ZZZ": "operate"}
    decision = policy.decide(
        agent,
        "update_ticket",
        arguments={"issue_key": "ZZZ-12", "status": "In Progress (AI)"},
    )
    assert decision.outcome == policy.DENY
    assert decision.code == "portfolio_repo_missing"
    assert "ZZZ" in decision.reason


def _design_gate_ticket(project_key: str):
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    board = store.create_board("u1", name=project_key, project_key=project_key)
    ticket = store.create_ticket(
        board["board_id"],
        title="Ready to implement",
        description="## Plan\n\nReady.\n",
        status="Design approval (manual)",
    )
    updated = store.update_ticket(ticket["ticket_id"], up_next=True)
    return store, updated or ticket


def _advance_into_implement(ticket, agent):
    from flask import Flask, g

    from bigas.tickets.up_next import GateJudgment, maybe_auto_advance_gate

    moved = []
    app = Flask(__name__)
    with app.test_request_context():
        g.gateway_agent = agent
        maybe_auto_advance_gate(
            issue_key=ticket["key"],
            approval_status="Design approval (manual)",
            artifact_text=str(ticket.get("description") or ""),
            judge=lambda **_: GateJudgment(advance=True, questions=[], reason="clear"),
            set_status=lambda key, status: moved.append((key, status)),
            add_comment=lambda *_args: None,
        )
    return moved


def test_up_next_guard_blocks_look_outside_agent():
    store, ticket = _design_gate_ticket("BIG")
    with pytest.raises(ValueError, match="Propose or Operate"):
        _advance_into_implement(ticket, _agent("look"))
    assert store.get_ticket(ticket["ticket_id"])["status"] == "Design approval (manual)"


def test_up_next_guard_blocks_outside_agent_when_portfolio_repo_missing():
    store, ticket = _design_gate_ticket("ZZZ")
    agent = _agent("operate", projects={"ZZZ": "operate", "MYL": "operate"})
    with pytest.raises(ValueError, match="repository not configured"):
        _advance_into_implement(ticket, agent)
    assert store.get_ticket(ticket["ticket_id"])["status"] == "Design approval (manual)"


def test_update_ticket_other_status_does_not_require_cursor_implement():
    agent = _agent("look")
    # Look cannot update tickets (propose tier) — use propose with look-only project check via status
    agent = _agent("propose")
    decision = policy.decide(
        agent,
        "update_ticket",
        arguments={"issue_key": "MYL-1", "status": "Design and plan (AI)"},
    )
    assert decision.outcome == policy.ALLOW


def test_board_tickets_tools_still_map_to_board_service():
    defn = gw_services.service_for_tool("run_up_next")
    assert defn is not None
    assert defn.id == "board_tickets"
