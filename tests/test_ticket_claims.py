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
    assert ticket.get("assignee", {}).get("id") == wins[0][1]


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
