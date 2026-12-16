"""Cursor implement service for outside agents."""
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
        **extra,
    }


def test_operate_preset_enables_cursor_implement_write():
    services = gw_services.preset_services_for_level("operate")
    assert services["cursor_implement"] == gw_services.SERVICE_WRITE
    services_look = gw_services.preset_services_for_level("look")
    assert services_look["cursor_implement"] == gw_services.SERVICE_OFF


def test_effective_cursor_implement_requires_development_module(monkeypatch):
    agent = _agent("operate")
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
    agent = _agent("operate")
    payload = gw.whoami(agent, ["update_ticket", "run_up_next"])
    assert payload["services"]["cursor_implement"] == gw_services.SERVICE_WRITE


def test_update_ticket_to_implement_denied_without_cursor_implement():
    agent = _agent("operate")
    agent["services"] = {
        **agent["services"],
        "cursor_implement": gw_services.SERVICE_OFF,
    }
    decision = policy.decide(
        agent,
        "update_ticket",
        arguments={"issue_key": "MYL-1", "status": "In Progress (AI)"},
    )
    assert decision.outcome == policy.DENY
    assert decision.code == "cursor_implement_off"


def test_update_ticket_to_implement_allowed_for_operate():
    agent = _agent("operate")
    decision = policy.decide(
        agent,
        "update_ticket",
        arguments={"issue_key": "MYL-1", "status": "In Progress (AI)"},
    )
    assert decision.outcome == policy.ALLOW


def test_update_ticket_other_status_does_not_require_cursor_implement():
    agent = _agent("operate")
    agent["services"] = {
        **agent["services"],
        "cursor_implement": gw_services.SERVICE_OFF,
    }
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