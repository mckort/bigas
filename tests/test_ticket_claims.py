"""Ticket claim lock concurrency and expiry."""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from bigas.tickets.claims import (
    TicketClaimConflict,
    TicketClaimError,
    TicketClaimService,
    claim_is_active,
    default_claim_ttl_seconds,
    ensure_outside_agent_card_claim,
    ensure_outside_agent_card_write,
    is_outside_gateway_agent,
    outside_agent_assignee_if_needed,
)
from bigas.tickets.store import MemoryTicketStore, get_ticket_store


@pytest.fixture(autouse=True)
def memory_ticket_store(monkeypatch):
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    store = MemoryTicketStore()
    monkeypatch.setattr("bigas.tickets.store._store", store)
    monkeypatch.setattr("bigas.tickets.store.get_ticket_store", lambda: store)
    return store


def _seed_ticket(store: MemoryTicketStore, key: str = "BIG-900") -> None:
    board = store.create_board("dev-user", name="Bigas", project_key="BIG")
    store.create_ticket(
        board["board_id"],
        title="Claim test",
        key=key,
    )


def test_parallel_claim_one_wins():
    store = get_ticket_store()
    _seed_ticket(store)
    svc = TicketClaimService()
    barrier = threading.Barrier(5)

    def attempt(agent: str):
        barrier.wait()
        try:
            svc.claim("BIG-900", claimer_id=agent, ttl_seconds=3600)
            return ("ok", agent)
        except TicketClaimConflict as exc:
            return ("conflict", agent, str(exc))

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(attempt, [f"agent-{i}" for i in range(5)]))

    wins = [r for r in results if r[0] == "ok"]
    conflicts = [r for r in results if r[0] == "conflict"]
    assert len(wins) == 1
    assert len(conflicts) == 4
    ticket = store.get_ticket_by_key("BIG-900")
    assert claim_is_active(ticket)
    assert ticket.get("claimed_by") == wins[0][1]
    # Claim is Implementer only — Owner (assignee) stays unset.
    assert not (ticket.get("assignee") or {}).get("id")


def test_expired_claim_takeover_audit():
    store = get_ticket_store()
    _seed_ticket(store, "BIG-901")
    svc = TicketClaimService()
    svc.claim("BIG-901", claimer_id="grok", ttl_seconds=1)
    time.sleep(1.2)
    svc.claim("BIG-901", claimer_id="cursor", ttl_seconds=600)
    ticket = store.get_ticket_by_key("BIG-901")
    assert ticket.get("claimed_by") == "cursor"
    events = [row.get("event") for row in ticket.get("claim_audit") or []]
    assert "expired_claim_overtake" in events


def test_same_claimer_refresh_does_not_crash():
    """Regression: claim_refresh used to UnboundLocalError on unset detail."""
    from bigas.tickets.claims import compute_claim_updates

    store = get_ticket_store()
    _seed_ticket(store, "BIG-905")
    svc = TicketClaimService()
    svc.claim("BIG-905", claimer_id="bigas-internal-worker", ttl_seconds=600)
    ticket = store.get_ticket_by_key("BIG-905")
    updates, event = compute_claim_updates(
        ticket,
        claimer_id="bigas-internal-worker",
        assignee=None,
        ttl_seconds=600,
    )
    assert event == "claim_refresh"
    assert updates["claimed_by"] == "bigas-internal-worker"
    assert claim_is_active({**ticket, **updates})


def test_automation_claim_refresh_succeeds():
    from bigas.tickets.claims import finish_automation_claim, try_automation_claim

    store = get_ticket_store()
    _seed_ticket(store, "BIG-906")
    ok1, reason1 = try_automation_claim("BIG-906")
    assert ok1, reason1
    ok2, reason2 = try_automation_claim("BIG-906")
    assert ok2, reason2
    finish_automation_claim("BIG-906")
    assert not claim_is_active(store.get_ticket_by_key("BIG-906"))


def test_release_and_force_release():
    store = get_ticket_store()
    _seed_ticket(store, "BIG-902")
    svc = TicketClaimService()
    svc.claim("BIG-902", claimer_id="grok", ttl_seconds=600)
    with pytest.raises(TicketClaimError):
        svc.release("BIG-902", caller_id="cursor", force=False)
    svc.release("BIG-902", caller_id="marcus", force=True)
    ticket = store.get_ticket_by_key("BIG-902")
    assert not claim_is_active(ticket)


def test_search_unclaimed_only(monkeypatch):
    from bigas.resources.product.search_jira.internal import search_internal_board

    store = get_ticket_store()
    _seed_ticket(store, "BIG-903")
    _seed_ticket(store, "BIG-904")
    svc = TicketClaimService()
    svc.claim("BIG-903", claimer_id="grok", ttl_seconds=600)

    result = search_internal_board(
        jql="project = BIG",
        allowed_keys=["BIG"],
        max_results=25,
        unclaimed_only=True,
    )
    keys = {row["key"] for row in result.get("issues") or []}
    assert "BIG-904" in keys
    assert "BIG-903" not in keys


def test_default_ttl_env(monkeypatch):
    monkeypatch.setenv("BIGAS_TICKET_CLAIM_TTL_SECONDS", "120")
    assert default_claim_ttl_seconds() == 120
    monkeypatch.delenv("BIGAS_TICKET_CLAIM_TTL_SECONDS", raising=False)
    assert default_claim_ttl_seconds() == 7200


def test_automation_claim_keeps_assignee():
    from bigas.tickets.claims import finish_automation_claim, try_automation_claim

    store = get_ticket_store()
    board = store.create_board("dev-user", name="Bigas", project_key="BIG")
    store.create_ticket(
        board["board_id"],
        title="Keep assignee",
        key="BIG-910",
        assignee={"type": "human", "id": "marcus", "display_name": "Marcus"},
    )
    ok, reason = try_automation_claim("BIG-910")
    assert ok, reason
    ticket = store.get_ticket_by_key("BIG-910")
    assert ticket.get("claimed_by") == "bigas-internal-worker"
    assert ticket.get("assignee", {}).get("id") == "marcus"
    finish_automation_claim("BIG-910")
    released = store.get_ticket_by_key("BIG-910")
    assert not claim_is_active(released)
    assert released.get("assignee", {}).get("id") == "marcus"


def test_automation_claim_overtakes_outside_agent():
    """BIG-350: Claude auto-claim before AI status move must not skip Cursor."""
    from bigas.tickets.claims import finish_automation_claim, try_automation_claim

    store = get_ticket_store()
    board = store.create_board("dev-user", name="Bigas", project_key="BIG")
    store.create_ticket(
        board["board_id"],
        title="Outside agent drove card",
        key="BIG-950",
        assignee={"type": "agent", "id": "claude", "display_name": "Claude"},
    )
    svc = TicketClaimService()
    svc.claim("BIG-950", claimer_id="claude", ttl_seconds=7200)
    assert store.get_ticket_by_key("BIG-950").get("claimed_by") == "claude"

    ok, reason = try_automation_claim("BIG-950")
    assert ok, reason
    ticket = store.get_ticket_by_key("BIG-950")
    assert ticket.get("claimed_by") == "bigas-internal-worker"
    assert ticket.get("assignee", {}).get("id") == "claude"
    events = [row.get("event") for row in ticket.get("claim_audit") or []]
    assert "automation_claim_overtake" in events
    finish_automation_claim("BIG-950")


def test_automation_claim_does_not_overtake_owner():
    from bigas.tickets.claims import try_automation_claim

    store = get_ticket_store()
    _seed_ticket(store, "BIG-951")
    TicketClaimService().claim("BIG-951", claimer_id="owner-key", ttl_seconds=7200)

    ok, reason = try_automation_claim("BIG-951")
    assert not ok
    assert "owner-key" in reason
    assert store.get_ticket_by_key("BIG-951").get("claimed_by") == "owner-key"


def test_conflict_message_omits_blank_expiry():
    from bigas.tickets.claims import _conflict_message

    assert _conflict_message("grok", "") == "Card already claimed by grok"
    assert _conflict_message("grok", "not-a-date") == "Card already claimed by grok"
    timed = _conflict_message("grok", "2026-12-02T15:04:00+00:00")
    assert timed == "Card already claimed by grok until 15:04 UTC"


def test_resolve_claim_actor_from_gateway_agent():
    from flask import Flask, g

    from bigas.tickets.claims import resolve_claim_actor

    app = Flask(__name__)
    with app.test_request_context("/mcp/tools/claim_ticket", method="POST"):
        g.gateway_agent = {"id": "grok-growth", "name": "Grok Growth", "kind": "agent"}
        claimer_id, assignee = resolve_claim_actor()
    assert claimer_id == "grok-growth"
    assert assignee["type"] == "agent"
    assert assignee["display_name"] == "Grok Growth"


def test_resolve_claim_actor_requires_identity():
    from flask import Flask

    from bigas.tickets.claims import resolve_claim_actor

    app = Flask(__name__)
    with app.test_request_context("/mcp/tools/claim_ticket", method="POST"):
        with pytest.raises(TicketClaimError, match="Could not resolve claiming agent"):
            resolve_claim_actor()


@pytest.fixture
def client(monkeypatch, memory_ticket_store):
    monkeypatch.setenv("GA4_PROPERTY_ID", "test-property")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("CHAT_ENABLED", "true")
    monkeypatch.setenv("CHAT_AUTH_MODE", "dev")
    monkeypatch.setenv("CHAT_DEV_TOKEN", "test-dev-token")
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("BIGAS_ACCESS_MODE", "open")
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "off")
    from app import create_app

    app = create_app()
    # TicketService binds get_ticket_store at import. Point it at this test's store.
    monkeypatch.setattr("bigas.tickets.service.get_ticket_store", lambda: memory_ticket_store)
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


def _auth_headers():
    return {"Authorization": "Bearer test-dev-token", "Content-Type": "application/json"}


def test_claim_ticket_missing_actor_is_400(client):
    store = get_ticket_store()
    _seed_ticket(store, "BIG-912")
    resp = client.post("/mcp/tools/claim_ticket", json={"issue_key": "BIG-912"})
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["ok"] is False
    assert "resolve" in body["error"].lower()


def test_claim_ticket_uses_bound_gateway_agent(client):
    from bigas.tickets.claims import bound_gateway_agent

    store = get_ticket_store()
    _seed_ticket(store, "BIG-913")
    agent = {"id": "grok-growth", "name": "Grok Growth", "kind": "agent"}
    with bound_gateway_agent(agent):
        resp = client.post("/mcp/tools/claim_ticket", json={"issue_key": "BIG-913"})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    ticket = resp.get_json()["ticket"]
    assert ticket["claimed_by"] == "grok-growth"
    assert ticket["implementer"] == "grok-growth"
    # Claim is Implementer only — Owner (assignee) stays unset.
    assert not (ticket.get("assignee") or {}).get("id")
    assert not (ticket.get("owner") or {}).get("id")


def test_expired_claim_is_not_reported_as_implementer():
    from datetime import datetime, timedelta, timezone

    from bigas.resources.product.search_jira.internal import compact_internal_ticket
    from bigas.resources.product.update_ticket import _result_from_ticket
    from bigas.tickets.service import ticket_to_api

    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    ticket = {
        "key": "BIG-1",
        "title": "Expired",
        "claimed_by": "grok-growth",
        "claim_expires_at": past,
        "assignee": {"type": "human", "id": "marcus", "display_name": "Marcus"},
    }
    api = ticket_to_api(ticket, include_comments=False)
    assert api["claimed_by"] == "grok-growth"
    assert api["implementer"] is None
    assert api["claimed_by_label"] == ""
    assert api["owner"]["id"] == "marcus"

    compact = compact_internal_ticket(ticket, project_key="BIG")
    assert compact["claimed_by"] == "grok-growth"
    assert compact["implementer"] is None
    assert compact["claim_expires_at"] == past

    result = _result_from_ticket(ticket, key="BIG-1")
    assert result["claimed_by"] == "grok-growth"
    assert result["implementer"] is None
    assert result["claim_expires_at"] == past

    active = ticket_to_api({**ticket, "claim_expires_at": future}, include_comments=False)
    assert active["implementer"] == "grok-growth"
    assert active["claimed_by_label"] == "Grok Growth"


def test_release_claim_forbidden_when_board_missing(client, memory_ticket_store):
    store = memory_ticket_store
    board = store.create_board("dev-user", name="Bigas", project_key="BIG")
    store.create_ticket(board["board_id"], title="Orphan", key="BIG-914")
    allowed = client.post(
        "/api/tickets/by-key/BIG-914/release-claim",
        headers=_auth_headers(),
        json={"force": True},
    )
    assert allowed.status_code == 200, allowed.get_data(as_text=True)
    store.get_board = lambda _board_id: None
    resp = client.post(
        "/api/tickets/by-key/BIG-914/release-claim",
        headers=_auth_headers(),
        json={"force": True},
    )
    assert resp.status_code == 403, resp.get_data(as_text=True)
    assert resp.get_json()["error"] == "Forbidden"


def _internal_automation(monkeypatch):
    from unittest.mock import MagicMock

    from bigas.resources.product.jira_automation.config import (
        HANDLER_RESEARCH,
        JiraAutomationConfig,
    )
    from bigas.tickets.automation import InternalTicketAutomation

    cfg = JiraAutomationConfig(
        webhook_secret="",
        allowed_projects=("BIG",),
        project_repos={"BIG": "mckort/bigas"},
        status_handlers={"research and describe (ai)": HANDLER_RESEARCH},
        status_description_approval="Description approval (manual)",
        status_design_approval="Design approval (manual)",
        status_final_approval="Final approval (manual)",
        daily_quota=5,
        default_base_branch="main",
        repo_base_branches={"mckort/bigas": "main"},
        project_branch_map={"DEFAULT": "main"},
        discord_pm_env="DISCORD_WEBHOOK_URL_PRODUCT",
        discord_cto_env="DISCORD_WEBHOOK_URL_CTO",
    )
    adapter = MagicMock()
    adapter._ticket.return_value = None
    auto = InternalTicketAutomation.__new__(InternalTicketAutomation)
    auto._config = cfg
    auto._adapter = adapter

    idem = MagicMock()
    idem.try_claim.return_value = True
    quota = MagicMock()
    quota.try_acquire.return_value = (True, 1, 5)
    monkeypatch.setattr("bigas.tickets.automation._IDEMPOTENCY", idem)
    monkeypatch.setattr("bigas.tickets.automation._get_quota", lambda _limit: quota)
    return auto, adapter, idem, quota


def test_failed_claim_does_not_release(monkeypatch):
    """A skipped acquire must not run complete_automation_claim in finally."""
    from bigas.tickets.claims import TicketClaimError

    auto, adapter, idem, quota = _internal_automation(monkeypatch)

    def _fail_claim(*_args, **_kwargs):
        return False, "Card already claimed by grok"

    def _finish_must_not_run(*_args, **_kwargs):
        raise TicketClaimError("released a claim this run did not acquire")

    monkeypatch.setattr("bigas.tickets.claims.try_automation_claim", _fail_claim)
    monkeypatch.setattr(
        "bigas.tickets.claims.complete_automation_claim",
        _finish_must_not_run,
    )

    result = auto.handle_status_change(
        issue_key="BIG-276",
        to_status="Research and describe (AI)",
        from_status="To Do",
        project_key="BIG",
    )
    assert result == {
        "ok": True,
        "skipped": True,
        "reason": "claim_held",
        "detail": "Card already claimed by grok",
    }
    quota.release.assert_called_once()
    idem.clear.assert_called_once()
    adapter.add_comment.assert_called_once()


def test_claim_display_name_friendly_labels():
    from bigas.tickets.claims import claim_display_name

    assert claim_display_name("bigas-internal-worker") == "Bigas implement"
    assert claim_display_name("owner-key") == "Owner"
    assert claim_display_name("owner-oauth:marcus@example.com") == "Owner"
    assert claim_display_name(
        "grok-growth",
        ticket={"assignee": {"id": "grok-growth", "display_name": "Grok Growth", "type": "agent"}},
    ) == "Grok Growth"
    assert claim_display_name("grok-growth") == "Grok Growth"


def test_implement_cursor_still_running_detection():
    from bigas.tickets.claims import implement_cursor_still_running

    assert implement_cursor_still_running(
        {"agent_url": "https://cursor.com/agents/abc", "outcome": None}
    )
    assert implement_cursor_still_running(
        {
            "agent_url": "https://cursor.com/agents/abc",
            "outcome": {"kind": "running", "status": "RUNNING"},
        }
    )
    assert not implement_cursor_still_running(
        {
            "agent_url": "https://cursor.com/agents/abc",
            "outcome": {"kind": "pr_opened", "pr_url": "https://github.com/o/r/pull/1"},
        }
    )
    assert not implement_cursor_still_running(
        {"agent_url": "https://cursor.com/agents/abc", "outcome": {"kind": "failed"}}
    )
    assert not implement_cursor_still_running({"outcome": {"status": "RUNNING"}})


def test_complete_automation_claim_holds_when_implement_still_running():
    from bigas.tickets.claims import (
        claim_is_active,
        complete_automation_claim,
        try_automation_claim,
    )

    store = get_ticket_store()
    _seed_ticket(store, "BIG-920")
    ok, reason = try_automation_claim("BIG-920")
    assert ok, reason
    action = complete_automation_claim(
        "BIG-920",
        handler="implement",
        result={
            "agent_url": "https://cursor.com/agents/abc",
            "agent_id": "abc",
            "outcome": {"status": "RUNNING"},
        },
    )
    assert action == "held"
    ticket = store.get_ticket_by_key("BIG-920")
    assert claim_is_active(ticket)
    assert ticket.get("claimed_by") == "bigas-internal-worker"


def test_complete_automation_claim_does_not_report_held_when_heartbeat_fails(monkeypatch):
    """A store error must not claim the TTL was extended, and must not release."""
    from bigas.tickets.claims import (
        claim_is_active,
        complete_automation_claim,
        try_automation_claim,
    )

    store = get_ticket_store()
    _seed_ticket(store, "BIG-929")
    ok, reason = try_automation_claim("BIG-929")
    assert ok, reason
    expires_before = store.get_ticket_by_key("BIG-929").get("claim_expires_at")

    def boom(*_args, **_kwargs):
        raise RuntimeError("transient store failure")

    monkeypatch.setattr("bigas.tickets.claims.TicketClaimService.heartbeat", boom)
    action = complete_automation_claim(
        "BIG-929",
        handler="implement",
        result={
            "agent_url": "https://cursor.com/agents/abc",
            "agent_id": "abc",
            "outcome": {"status": "RUNNING"},
        },
    )
    assert action == "unextended"
    ticket = store.get_ticket_by_key("BIG-929")
    assert claim_is_active(ticket)
    assert ticket.get("claimed_by") == "bigas-internal-worker"
    assert ticket.get("claim_expires_at") == expires_before


def test_complete_automation_claim_releases_after_pr():
    from bigas.tickets.claims import (
        claim_is_active,
        complete_automation_claim,
        try_automation_claim,
    )

    store = get_ticket_store()
    _seed_ticket(store, "BIG-921")
    ok, reason = try_automation_claim("BIG-921")
    assert ok, reason
    action = complete_automation_claim(
        "BIG-921",
        handler="implement",
        result={
            "agent_url": "https://cursor.com/agents/abc",
            "outcome": {
                "kind": "pr_opened",
                "pr_url": "https://github.com/mckort/bigas/pull/1",
            },
        },
    )
    assert action == "released"
    assert not claim_is_active(store.get_ticket_by_key("BIG-921"))


def _seed_implement_ticket(store: MemoryTicketStore, key: str) -> None:
    board = store.create_board("dev-user", name="Bigas", project_key="BIG")
    created = store.create_ticket(
        board["board_id"],
        title="Active implement",
        key=key,
        status="In Progress (AI)",
    )
    store.update_ticket(
        created["ticket_id"],
        agent_url="https://cursor.com/agents/abc",
    )


def test_outside_agent_cannot_claim_while_implement_holds_claim():
    store = get_ticket_store()
    _seed_implement_ticket(store, "BIG-922")
    svc = TicketClaimService()
    held = svc.claim("BIG-922", claimer_id="bigas-internal-worker", ttl_seconds=600)
    assert held.get("claimed_by") == "bigas-internal-worker"
    with pytest.raises(TicketClaimConflict, match="Cursor implement is still running"):
        svc.claim("BIG-922", claimer_id="grok-growth", ttl_seconds=600)
    # Owner skips the implement guard, but the worker lease still blocks a takeover.
    with pytest.raises(TicketClaimConflict, match="already claimed"):
        svc.claim("BIG-922", claimer_id="owner-key", ttl_seconds=600)


def test_outside_agent_can_claim_after_force_release():
    store = get_ticket_store()
    _seed_implement_ticket(store, "BIG-923")
    svc = TicketClaimService()
    svc.claim("BIG-923", claimer_id="bigas-internal-worker", ttl_seconds=600)
    svc.release("BIG-923", caller_id="owner-key", force=True)
    ticket = svc.claim("BIG-923", claimer_id="grok-growth", ttl_seconds=600)
    assert ticket.get("claimed_by") == "grok-growth"
    assert ticket.get("agent_url") == "https://cursor.com/agents/abc"


def test_outside_agent_can_claim_after_implement_claim_released():
    """A finished run without a PR leaves agent_url but drops the claim."""
    store = get_ticket_store()
    _seed_implement_ticket(store, "BIG-927")
    svc = TicketClaimService()
    svc.claim("BIG-927", claimer_id="bigas-internal-worker", ttl_seconds=600)
    svc.release("BIG-927", caller_id="bigas-internal-worker", force=False)
    ticket = svc.claim("BIG-927", claimer_id="grok-growth", ttl_seconds=600)
    assert ticket.get("claimed_by") == "grok-growth"


def test_outside_agent_can_claim_when_implement_claim_expired():
    store = get_ticket_store()
    _seed_implement_ticket(store, "BIG-928")
    svc = TicketClaimService()
    svc.claim("BIG-928", claimer_id="bigas-internal-worker", ttl_seconds=1)
    time.sleep(1.2)
    ticket = svc.claim("BIG-928", claimer_id="grok-growth", ttl_seconds=600)
    assert ticket.get("claimed_by") == "grok-growth"


def test_complete_automation_claim_releases_when_implement_crashes():
    """An empty result is the exception path and must not heartbeat a leftover agent URL."""
    from bigas.tickets.claims import (
        claim_is_active,
        complete_automation_claim,
        try_automation_claim,
    )

    store = get_ticket_store()
    _seed_implement_ticket(store, "BIG-924")
    ok, reason = try_automation_claim("BIG-924")
    assert ok, reason
    action = complete_automation_claim("BIG-924", handler="implement", result={})
    assert action == "released"
    assert not claim_is_active(store.get_ticket_by_key("BIG-924"))


def test_complete_automation_claim_releases_when_implement_reports_error():
    from bigas.tickets.claims import (
        claim_is_active,
        complete_automation_claim,
        try_automation_claim,
    )

    store = get_ticket_store()
    _seed_implement_ticket(store, "BIG-925")
    ok, reason = try_automation_claim("BIG-925")
    assert ok, reason
    action = complete_automation_claim(
        "BIG-925",
        handler="implement",
        result={
            "ok": False,
            "error": "github checkout failed",
            "agent_url": "https://cursor.com/agents/abc",
        },
    )
    assert action == "released"
    assert not claim_is_active(store.get_ticket_by_key("BIG-925"))


def test_complete_automation_claim_releases_on_finished_no_pr():
    from bigas.tickets.claims import (
        claim_is_active,
        complete_automation_claim,
        try_automation_claim,
    )

    store = get_ticket_store()
    _seed_implement_ticket(store, "BIG-926")
    ok, reason = try_automation_claim("BIG-926")
    assert ok, reason
    action = complete_automation_claim(
        "BIG-926",
        handler="implement",
        result={
            "ok": True,
            "agent_url": "https://cursor.com/agents/abc",
            "outcome": {"kind": "finished_no_pr", "status": "FINISHED"},
        },
    )
    assert action == "released"
    ticket = store.get_ticket_by_key("BIG-926")
    assert not claim_is_active(ticket)
    claimed = TicketClaimService().claim("BIG-926", claimer_id="grok-growth", ttl_seconds=600)
    assert claimed.get("claimed_by") == "grok-growth"


def test_up_next_gate_error_stays_on_result(monkeypatch):
    """A gate failure after a successful AI run must not escape the handler."""
    from bigas.tickets.automation import InternalTicketAutomation

    auto, _adapter, _idem, _quota = _internal_automation(monkeypatch)
    finished = []

    class OkHandler:
        def __init__(self, *args, **kwargs):
            pass

        def run(self, **kwargs):
            return {"ok": True, "summary": "Ship claim fix", "model": "test"}

    monkeypatch.setattr("bigas.tickets.claims.try_automation_claim", lambda *_a, **_k: (True, ""))
    monkeypatch.setattr(
        "bigas.tickets.claims.complete_automation_claim",
        lambda issue_key, **_kwargs: finished.append(issue_key) or "released",
    )
    monkeypatch.setattr("bigas.tickets.automation.ResearchDescribeHandler", OkHandler)
    monkeypatch.setattr(InternalTicketAutomation, "_notify_pm", lambda self, *_a, **_k: None)

    def boom(self, issue_key, *, approval_status):
        raise TimeoutError("jira transition timed out")

    monkeypatch.setattr(InternalTicketAutomation, "_maybe_up_next_auto_advance", boom)

    result = auto.handle_status_change(
        issue_key="BIG-276",
        to_status="Research and describe (AI)",
        from_status="To Do",
        project_key="BIG",
    )
    assert result["ok"] is True
    assert result["handler"] == "research_describe"
    assert result["up_next_gate_error"] == "jira transition timed out"
    assert "up_next_gate" not in result
    assert finished == ["BIG-276"]


def test_is_outside_gateway_agent():
    assert is_outside_gateway_agent({"id": "grok-growth", "kind": "agent"})
    assert not is_outside_gateway_agent({"id": "owner-key", "kind": "owner"})
    assert not is_outside_gateway_agent({"id": "bigas-internal-worker", "kind": "agent"})
    assert not is_outside_gateway_agent(None)


def test_ensure_outside_agent_card_write_sets_owner_without_claim():
    from flask import Flask, g

    store = get_ticket_store()
    _seed_ticket(store, "BIG-930")
    app = Flask(__name__)
    with app.test_request_context():
        g.gateway_agent = {"id": "grok-growth", "name": "Grok Growth", "kind": "agent"}
        ticket = ensure_outside_agent_card_write("BIG-930")
    assert ticket is not None
    assert ticket.get("assignee", {}).get("id") == "grok-growth"
    assert not claim_is_active(store.get_ticket_by_key("BIG-930"))


def test_ensure_outside_agent_card_write_conflict_when_other_holds():
    from flask import Flask, g

    store = get_ticket_store()
    _seed_ticket(store, "BIG-931")
    TicketClaimService().claim("BIG-931", claimer_id="other-bot", ttl_seconds=600)
    app = Flask(__name__)
    with app.test_request_context():
        g.gateway_agent = {"id": "grok-growth", "name": "Grok Growth", "kind": "agent"}
        with pytest.raises(TicketClaimConflict) as exc:
            ensure_outside_agent_card_write("BIG-931")
    assert exc.value.claimed_by == "other-bot"
    assert store.get_ticket_by_key("BIG-931").get("claimed_by") == "other-bot"


def test_ensure_outside_agent_card_write_same_implementer_ok():
    from flask import Flask, g

    store = get_ticket_store()
    _seed_ticket(store, "BIG-932")
    TicketClaimService().claim("BIG-932", claimer_id="grok-growth", ttl_seconds=600)
    app = Flask(__name__)
    with app.test_request_context():
        g.gateway_agent = {"id": "grok-growth", "name": "Grok Growth", "kind": "agent"}
        ticket = ensure_outside_agent_card_write("BIG-932")
    assert ticket.get("claimed_by") == "grok-growth"
    assert claim_is_active(ticket)


def test_ensure_outside_agent_card_write_keeps_existing_owner():
    from flask import Flask, g

    store = get_ticket_store()
    _seed_ticket(store, "BIG-941")
    human = {"type": "human", "id": "marcus", "display_name": "Marcus"}
    seeded = store.get_ticket_by_key("BIG-941")
    store.update_ticket(seeded["ticket_id"], assignee=human)
    app = Flask(__name__)
    with app.test_request_context():
        g.gateway_agent = {"id": "grok-growth", "name": "Grok Growth", "kind": "agent"}
        ticket = ensure_outside_agent_card_write("BIG-941")
    assert ticket.get("assignee", {}).get("id") == "marcus"
    assert not claim_is_active(ticket)


def test_ensure_outside_agent_card_write_skips_owner_credentials():
    from flask import Flask, g

    store = get_ticket_store()
    _seed_ticket(store, "BIG-933")
    app = Flask(__name__)
    with app.test_request_context():
        g.gateway_agent = {"id": "owner-key", "name": "You (access key)", "kind": "owner"}
        assert ensure_outside_agent_card_write("BIG-933") is None
    assert not claim_is_active(store.get_ticket_by_key("BIG-933"))


def test_ensure_outside_agent_card_write_blocks_during_implement():
    from flask import Flask, g

    store = get_ticket_store()
    _seed_implement_ticket(store, "BIG-934")
    TicketClaimService().claim(
        "BIG-934",
        claimer_id="bigas-internal-worker",
        ttl_seconds=600,
    )
    app = Flask(__name__)
    with app.test_request_context():
        g.gateway_agent = {"id": "grok-growth", "name": "Grok Growth", "kind": "agent"}
        with pytest.raises(TicketClaimConflict):
            ensure_outside_agent_card_write("BIG-934")


def test_claim_never_overwrites_owner():
    store = get_ticket_store()
    board = store.create_board("dev-user", name="Bigas", project_key="BIG")
    store.create_ticket(
        board["board_id"],
        title="Owned card",
        key="BIG-960",
        assignee={"type": "agent", "id": "claude", "display_name": "Claude"},
    )
    TicketClaimService().claim("BIG-960", claimer_id="grok-growth", ttl_seconds=600)
    ticket = store.get_ticket_by_key("BIG-960")
    assert ticket.get("claimed_by") == "grok-growth"
    assert ticket.get("assignee", {}).get("id") == "claude"


def test_deprecated_ensure_outside_agent_card_claim_alias():
    from flask import Flask, g

    store = get_ticket_store()
    _seed_ticket(store, "BIG-961")
    app = Flask(__name__)
    with app.test_request_context():
        g.gateway_agent = {"id": "grok-growth", "name": "Grok Growth", "kind": "agent"}
        ticket = ensure_outside_agent_card_claim("BIG-961")
    assert ticket.get("assignee", {}).get("id") == "grok-growth"
    assert not claim_is_active(ticket)


def test_outside_agent_assignee_if_needed():
    from flask import Flask, g

    app = Flask(__name__)
    with app.test_request_context():
        g.gateway_agent = {"id": "grok-growth", "name": "Grok Growth", "kind": "agent"}
        assignee = outside_agent_assignee_if_needed(None)
    assert assignee == {
        "type": "agent",
        "id": "grok-growth",
        "display_name": "Grok Growth",
    }
    with app.test_request_context():
        g.gateway_agent = {"id": "owner-key", "name": "You (access key)", "kind": "owner"}
        assert outside_agent_assignee_if_needed(None) is None
    explicit = {"type": "human", "id": "marcus", "display_name": "Marcus"}
    assert outside_agent_assignee_if_needed(explicit) is explicit


def test_ensure_outside_agent_write_response_maps_conflict_to_409():
    from flask import Flask, g

    from bigas.resources.product.endpoints import _ensure_outside_agent_write_response

    store = get_ticket_store()
    _seed_ticket(store, "BIG-935")
    TicketClaimService().claim("BIG-935", claimer_id="other-bot", ttl_seconds=600)
    app = Flask(__name__)
    with app.test_request_context():
        g.gateway_agent = {"id": "grok-growth", "name": "Grok Growth", "kind": "agent"}
        response = _ensure_outside_agent_write_response("BIG-935")
    assert response is not None
    body, status = response
    assert status == 409
    payload = body.get_json()
    assert payload["ok"] is False
    assert payload.get("claimed_by") == "other-bot"


def test_ensure_outside_agent_write_response_noop_for_owner():
    from flask import Flask, g

    from bigas.resources.product.endpoints import _ensure_outside_agent_write_response

    store = get_ticket_store()
    _seed_ticket(store, "BIG-936")
    app = Flask(__name__)
    with app.test_request_context():
        g.gateway_agent = {"id": "owner-key", "name": "You (access key)", "kind": "owner"}
        assert _ensure_outside_agent_write_response("BIG-936") is None
    assert not claim_is_active(store.get_ticket_by_key("BIG-936"))


def test_ensure_outside_agent_write_response_maps_missing_ticket_to_404():
    from flask import Flask, g

    from bigas.resources.product.endpoints import _ensure_outside_agent_write_response

    app = Flask(__name__)
    with app.test_request_context():
        g.gateway_agent = {"id": "grok-growth", "name": "Grok Growth", "kind": "agent"}
        response = _ensure_outside_agent_write_response("BIG-4040")
    assert response is not None
    body, status = response
    assert status == 404
    payload = body.get_json()
    assert payload["ok"] is False
    assert "not found" in payload["error"].lower()


_OUTSIDE_GATEWAY_AGENT = {"id": "grok-growth", "name": "Grok Growth", "kind": "agent"}


def _post_as_outside_agent(client, path, payload):
    """POST a tool route with the gateway agent copied onto ``g.gateway_agent``."""
    from bigas.tickets.claims import bound_gateway_agent

    with bound_gateway_agent(_OUTSIDE_GATEWAY_AGENT):
        return client.post(path, json=payload)


def test_create_ticket_route_defaults_assignee_for_outside_agent(client):
    resp = _post_as_outside_agent(
        client,
        "/mcp/tools/create_ticket",
        {
            "project_key": "BIG",
            "summary": "Outside agent card",
            "description": "Created without an assignee",
        },
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["ok"] is True
    assert body["assignee"] == {
        "type": "agent",
        "id": "grok-growth",
        "display_name": "Grok Growth",
    }
    stored = get_ticket_store().get_ticket_by_key(body["key"])
    assert stored["assignee"]["id"] == "grok-growth"
    assert not claim_is_active(stored)


def test_update_ticket_route_sets_owner_without_claim_for_outside_agent(client):
    store = get_ticket_store()
    _seed_ticket(store, "BIG-937")
    resp = _post_as_outside_agent(
        client,
        "/mcp/tools/update_ticket",
        {"issue_key": "BIG-937", "description": "Updated by outside agent"},
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["ok"] is True
    assert body["description"] == "Updated by outside agent"
    assert body.get("owner", {}).get("id") == "grok-growth"
    ticket = store.get_ticket_by_key("BIG-937")
    assert ticket.get("assignee", {}).get("id") == "grok-growth"
    assert not claim_is_active(ticket)


def test_comment_ticket_route_sets_owner_without_claim_for_outside_agent(client):
    store = get_ticket_store()
    _seed_ticket(store, "BIG-938")
    resp = _post_as_outside_agent(
        client,
        "/mcp/tools/comment_ticket",
        {"issue_key": "BIG-938", "comment": "Noted by outside agent"},
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["ok"] is True
    assert body["comment"]["body"] == "Noted by outside agent"
    ticket = store.get_ticket_by_key("BIG-938")
    assert ticket.get("assignee", {}).get("id") == "grok-growth"
    assert not claim_is_active(ticket)
    assert ticket["comments"][-1]["body"] == "Noted by outside agent"


def test_update_ticket_route_returns_409_when_another_agent_holds_claim(client):
    store = get_ticket_store()
    _seed_ticket(store, "BIG-939")
    TicketClaimService().claim("BIG-939", claimer_id="other-bot", ttl_seconds=600)
    resp = _post_as_outside_agent(
        client,
        "/mcp/tools/update_ticket",
        {"issue_key": "BIG-939", "description": "Should not land"},
    )
    assert resp.status_code == 409, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["ok"] is False
    assert body.get("claimed_by") == "other-bot"
    ticket = store.get_ticket_by_key("BIG-939")
    assert ticket.get("claimed_by") == "other-bot"
    assert ticket.get("description") != "Should not land"


def test_comment_ticket_route_returns_409_when_another_agent_holds_claim(client):
    store = get_ticket_store()
    _seed_ticket(store, "BIG-940")
    TicketClaimService().claim("BIG-940", claimer_id="other-bot", ttl_seconds=600)
    resp = _post_as_outside_agent(
        client,
        "/mcp/tools/comment_ticket",
        {"issue_key": "BIG-940", "comment": "Should not land"},
    )
    assert resp.status_code == 409, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["ok"] is False
    assert body.get("claimed_by") == "other-bot"
    ticket = store.get_ticket_by_key("BIG-940")
    assert ticket.get("claimed_by") == "other-bot"
    assert ticket.get("comments") in (None, [])


def test_comment_after_handoff_keeps_human_owner(client):
    store = get_ticket_store()
    _seed_ticket(store, "BIG-942")
    assigned = _post_as_outside_agent(
        client,
        "/mcp/tools/update_ticket",
        {"issue_key": "BIG-942", "owner": "marcus"},
    )
    assert assigned.status_code == 200, assigned.get_data(as_text=True)
    assert assigned.get_json()["owner"]["id"] == "marcus"
    resp = _post_as_outside_agent(
        client,
        "/mcp/tools/comment_ticket",
        {"issue_key": "BIG-942", "comment": "Handing this to Marcus"},
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    ticket = store.get_ticket_by_key("BIG-942")
    assert not claim_is_active(ticket)
    assert ticket.get("assignee", {}).get("id") == "marcus"


def test_update_ticket_route_rejects_unknown_column_without_claiming(client):
    store = get_ticket_store()
    _seed_ticket(store, "BIG-943")
    human = {"type": "human", "id": "marcus", "display_name": "Marcus"}
    seeded = store.get_ticket_by_key("BIG-943")
    store.update_ticket(seeded["ticket_id"], assignee=human)
    resp = _post_as_outside_agent(
        client,
        "/mcp/tools/update_ticket",
        {"issue_key": "BIG-943", "status": "Not a column"},
    )
    assert resp.status_code == 400, resp.get_data(as_text=True)
    assert "unknown column" in resp.get_json()["error"].lower()
    ticket = store.get_ticket_by_key("BIG-943")
    assert not claim_is_active(ticket)
    assert ticket.get("assignee", {}).get("id") == "marcus"


def test_update_ticket_route_rejects_empty_payload_without_claiming(client):
    store = get_ticket_store()
    _seed_ticket(store, "BIG-944")
    resp = _post_as_outside_agent(
        client,
        "/mcp/tools/update_ticket",
        {"issue_key": "BIG-944"},
    )
    assert resp.status_code == 400, resp.get_data(as_text=True)
    assert "required" in resp.get_json()["error"].lower()
    assert not claim_is_active(store.get_ticket_by_key("BIG-944"))


def test_update_ticket_route_blocked_objective_does_not_claim(client):
    store = get_ticket_store()
    board = store.create_board("dev-user", name="Bigas", project_key="BIG")
    store.create_ticket(
        board["board_id"],
        title="Grow the board",
        key="BIG-945",
        issue_type="Objective",
    )
    resp = _post_as_outside_agent(
        client,
        "/mcp/tools/update_ticket",
        {"issue_key": "BIG-945", "status": "Done"},
    )
    assert resp.status_code == 500, resp.get_data(as_text=True)
    assert "key result" in resp.get_json()["error"].lower()
    ticket = store.get_ticket_by_key("BIG-945")
    assert ticket.get("status") == "To Do"
    assert not claim_is_active(ticket)


def test_update_ticket_route_rolls_back_owner_touch_when_update_fails(client, monkeypatch):
    from bigas.resources.product.update_ticket import UpdateTicketError

    store = get_ticket_store()
    _seed_ticket(store, "BIG-946")

    def boom(self, **kwargs):
        raise UpdateTicketError("status write failed")

    monkeypatch.setattr(
        "bigas.resources.product.endpoints.UpdateTicketService.update",
        boom,
    )
    resp = _post_as_outside_agent(
        client,
        "/mcp/tools/update_ticket",
        {"issue_key": "BIG-946", "description": "Should not stick Owner"},
    )
    assert resp.status_code == 500, resp.get_data(as_text=True)
    ticket = store.get_ticket_by_key("BIG-946")
    assert not claim_is_active(ticket)
    assert not (ticket.get("assignee") or {}).get("id")
    assert ticket.get("description") in ("", None)


def test_update_ticket_failure_keeps_implementer_claim_already_held(client, monkeypatch):
    store = get_ticket_store()
    _seed_ticket(store, "BIG-947")
    TicketClaimService().claim("BIG-947", claimer_id="grok-growth", ttl_seconds=600)
    human = {"type": "human", "id": "marcus", "display_name": "Marcus"}
    seeded = store.get_ticket_by_key("BIG-947")
    store.update_ticket(seeded["ticket_id"], assignee=human)

    def boom(self, **kwargs):
        raise RuntimeError("store unavailable")

    monkeypatch.setattr(
        "bigas.resources.product.endpoints.UpdateTicketService.update",
        boom,
    )
    resp = _post_as_outside_agent(
        client,
        "/mcp/tools/update_ticket",
        {"issue_key": "BIG-947", "description": "nope"},
    )
    assert resp.status_code == 500, resp.get_data(as_text=True)
    ticket = store.get_ticket_by_key("BIG-947")
    assert ticket.get("claimed_by") == "grok-growth"
    assert claim_is_active(ticket)
    assert ticket.get("assignee", {}).get("id") == "marcus"
