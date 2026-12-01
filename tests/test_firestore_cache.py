"""Tests for Firestore read TTL cache (cfo-saving-id: optimize-firestore-reads)."""
from __future__ import annotations

import time
from unittest import mock

import pytest

from bigas import firestore_cache as fc


@pytest.fixture(autouse=True)
def _reset_caches():
    fc.reset_firestore_caches_for_tests()
    yield
    fc.reset_firestore_caches_for_tests()


def test_cached_read_calls_loader_once():
    loader = mock.Mock(return_value={"x": 1})
    value = fc.cached_firestore_read("test_ns", "k1", loader, ttl=60)
    assert value == {"x": 1}
    assert loader.call_count == 1

    again = fc.cached_firestore_read("test_ns", "k1", loader, ttl=60)
    assert again == {"x": 1}
    assert loader.call_count == 1


def test_invalidate_forces_reload():
    loader = mock.Mock(side_effect=[{"v": 1}, {"v": 2}])
    fc.cached_firestore_read("test_ns", "k2", loader, ttl=60)
    fc.invalidate_firestore_cache("test_ns", "k2")
    out = fc.cached_firestore_read("test_ns", "k2", loader, ttl=60)
    assert out == {"v": 2}
    assert loader.call_count == 2


def test_prefix_invalidate():
    loader = mock.Mock(return_value=[1])
    fc.cached_firestore_read("list_ns", "board-a:", loader, ttl=60)
    fc.cached_firestore_read("list_ns", "board-a:cursor", loader, ttl=60)
    fc.cached_firestore_read("list_ns", "board-b:", loader, ttl=60)
    assert loader.call_count == 3

    fc.invalidate_firestore_prefix("list_ns", "board-a:")
    fc.cached_firestore_read("list_ns", "board-a:", loader, ttl=60)
    fc.cached_firestore_read("list_ns", "board-b:", loader, ttl=60)
    assert loader.call_count == 4


def test_ttl_expiry_refreshes():
    loader = mock.Mock(side_effect=["first", "second"])
    out1 = fc.cached_firestore_read("ttl_ns", "t1", loader, ttl=0.01)
    assert out1 == "first"
    time.sleep(0.02)
    out2 = fc.cached_firestore_read("ttl_ns", "t1", loader, ttl=0.01)
    assert out2 == "second"
    assert loader.call_count == 2


def test_gateway_store_get_agent_uses_cache():
    from bigas.gateway.store import FirestoreGatewayStore

    store = object.__new__(FirestoreGatewayStore)
    calls = []

    def fake_load(agent_id: str):
        calls.append(agent_id)
        return {"id": agent_id, "name": "demo"}

    store._load_agent = fake_load  # type: ignore[method-assign]

    a1 = store.get_agent("agent-1")
    a2 = store.get_agent("agent-1")
    assert a1 == a2 == {"id": "agent-1", "name": "demo"}
    assert calls == ["agent-1"]

    def fake_load_updated(agent_id: str):
        calls.append(agent_id)
        return {"id": agent_id, "name": "updated"}

    store._load_agent = fake_load_updated  # type: ignore[method-assign]
    fc.invalidate_firestore_cache("gateway_agent", "agent-1")
    a3 = store.get_agent("agent-1")
    assert a3["name"] == "updated"
    assert calls == ["agent-1", "agent-1"]