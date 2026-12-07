"""Gateway audit log API and pagination."""
from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("CHAT_STORAGE_MODE", "memory")

from bigas.gateway import audit_api, service as gw
from bigas.gateway.store import get_gateway_store, reset_gateway_store_for_tests
from bigas.oauth.store import reset_oauth_store_for_tests

OWNER_KEY = "owner-key-123"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "on")
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("BIGAS_ACCESS_MODE", "restricted")
    monkeypatch.setenv("BIGAS_ACCESS_KEYS", OWNER_KEY)
    monkeypatch.setenv("CHAT_AUTH_MODE", "dev")
    monkeypatch.setenv("CHAT_DEV_TOKEN", "dev-token")
    monkeypatch.setenv("CHAT_ADMIN_EMAILS", "")
    reset_gateway_store_for_tests()
    reset_oauth_store_for_tests()
    gw.reset_cache_for_tests()
    yield
    reset_gateway_store_for_tests()
    gw.reset_cache_for_tests()


@pytest.fixture
def full_app(monkeypatch):
    monkeypatch.setenv("GA4_PROPERTY_ID", "123")
    from app import create_app

    return create_app()


def _seed_audit(agent_id: str, audit_id: str, ts: float, **extra):
    store = get_gateway_store()
    row = {
        "id": audit_id,
        "ts": ts,
        "agent_id": agent_id,
        "agent_name": agent_id,
        "access_level": "propose",
        "tool": "create_ticket",
        "tier": "propose",
        "decision": "allowed",
        "code": "ok",
        "status": 200,
        "exec_status": "success",
        "approval_id": None,
        "ms": 10,
        "args": ["project_key", "summary"],
        "project_key": "BIG",
        "service": "jira",
    }
    row.update(extra)
    store.add_audit(agent_id, row)


def test_list_audit_page_filters_and_paginates():
    gw.connect_agent("alpha", "propose")
    gw.connect_agent("beta", "look")
    base = time.time()
    _seed_audit("alpha", "a1", base - 3, decision="denied", exec_status="aborted")
    _seed_audit("alpha", "a2", base - 2, decision="allowed", exec_status="success")
    _seed_audit("beta", "b1", base - 1, decision="allowed", exec_status="success", project_key="GPW")

    page1, cur = audit_api.list_audit_page(limit=2)
    assert len(page1) == 2
    assert page1[0]["id"] == "b1"
    assert cur

    page2, cur2 = audit_api.list_audit_page(limit=2, cursor=cur)
    assert [r["id"] for r in page2] == ["a1"]
    assert cur2 is None

    denied, _ = audit_api.list_audit_page(decision="denied")
    assert len(denied) == 1 and denied[0]["id"] == "a1"

    scoped, _ = audit_api.list_audit_page(agent_id="beta")
    assert len(scoped) == 1 and scoped[0]["project_key"] == "GPW"


def test_audit_api_requires_owner_auth(full_app):
    gw.connect_agent("alpha", "look")
    _seed_audit("alpha", "x1", time.time())
    client = full_app.test_client()
    assert client.get("/api/gateway/audit").status_code == 401
    auth = {"Authorization": "Bearer dev-token"}
    body = client.get("/api/gateway/audit", headers=auth).get_json()
    assert body["items"][0]["tool"] == "create_ticket"
    assert body["items"][0]["args"] == ["project_key", "summary"]


def test_audit_api_rejects_unknown_filter(full_app):
    auth = {"Authorization": "Bearer dev-token"}
    resp = full_app.test_client().get("/api/gateway/audit?decision=nope", headers=auth)
    assert resp.status_code == 400