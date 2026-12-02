"""Agent run receipts: aggregation, API, and MCP lifecycle."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from unittest import mock

import pytest
from flask import Flask, jsonify, request

os.environ.setdefault("CHAT_STORAGE_MODE", "memory")

from app import register_mcp_jsonrpc_routes
from bigas.gateway import receipts
from bigas.gateway import service as gw
from bigas.gateway.store import reset_gateway_store_for_tests
from bigas.oauth.store import reset_oauth_store_for_tests

OWNER_KEY = "owner-key-123"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("BIGAS_AGENT_GATEWAY", "on")
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("BIGAS_ACCESS_MODE", "restricted")
    monkeypatch.setenv("BIGAS_ACCESS_KEYS", OWNER_KEY)
    reset_gateway_store_for_tests()
    reset_oauth_store_for_tests()
    gw.reset_cache_for_tests()
    yield
    reset_gateway_store_for_tests()
    gw.reset_cache_for_tests()


def _mcp_app():
    app = Flask(__name__)
    app.config["BIGAS_ACCESS_MODE"] = "restricted"
    app.config["BIGAS_ACCESS_KEYS"] = {OWNER_KEY}
    app.config["BIGAS_ACCESS_HEADER"] = "X-Bigas-Access-Key"

    @app.post("/mcp/tools/update_ticket")
    def update_ticket():
        body = request.get_json(silent=True) or {}
        return jsonify({"ok": True, "issue_key": body.get("issue_key"), "status": body.get("status")})

    @app.post("/mcp/tools/create_github_pr")
    def create_pr():
        body = request.get_json(silent=True) or {}
        return jsonify(
            {
                "status": "ok",
                "html_url": "https://github.com/mckort/bigas/pull/99",
                "head_branch": body.get("new_branch_name") or "feature/test",
            }
        )

    @app.post("/mcp/tools/get_latest_report")
    def read_tool():
        return jsonify({"summary": "ok"})

    tools = [
        {
            "name": "update_ticket",
            "path": "/mcp/tools/update_ticket",
            "method": "POST",
            "parameters": {"type": "object", "properties": {}},
        },
        {
            "name": "create_github_pr",
            "path": "/mcp/tools/create_github_pr",
            "method": "POST",
            "parameters": {"type": "object", "properties": {}},
        },
        {
            "name": "get_latest_report",
            "path": "/mcp/tools/get_latest_report",
            "method": "POST",
            "parameters": {"type": "object", "properties": {}},
        },
    ]

    register_mcp_jsonrpc_routes(app, lambda: {"tools": tools})
    return app


def _call(client, token, name, arguments=None):
    resp = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()["result"]


def test_card_claim_to_pr_produces_one_receipt():
    _, token = gw.connect_agent("grok", "operate")
    app = _mcp_app()
    client = app.test_client()
    _call(client, token, "update_ticket", {"issue_key": "BIG-236", "status": "In Progress"})
    _call(client, token, "get_latest_report", {})
    _call(
        client,
        token,
        "create_github_pr",
        {"repo": "mckort/bigas", "new_branch_name": "feature/big-236", "title": "PR", "files_to_change": {"a.py": "x"}},
    )
    items, _ = receipts.list_receipts(card_id="BIG-236")
    assert len(items) == 1
    run = items[0]
    assert run["agent_id"] == "grok"
    assert run["card_id"] == "BIG-236"
    assert run["outcome"] == "PR opened"
    assert run["tool_calls_count"] >= 3
    assert run["artifacts"]["pr_url"].endswith("/pull/99")
    assert run["cost_display"] == "unknown"


def test_ad_hoc_idle_timeout(monkeypatch):
    agent, _ = gw.connect_agent("script", "look")
    rec = receipts._ensure_run(agent)
    rec["last_activity_at"] = time.time() - receipts.IDLE_SECONDS - 5
    receipts._save_receipt(rec)
    receipts._close_idle_adhoc()
    stored = receipts.get_receipt(rec["id"])
    assert stored["status"] == receipts.STATUS_TIMED_OUT
    assert stored["outcome"] == "timed out"
    items, _ = receipts.list_receipts(outcome="timed out")
    assert [row["id"] for row in items] == [rec["id"]]


def test_list_receipts_outcome_filter():
    agent, _ = gw.connect_agent("grok", "propose")
    receipts.on_tool(
        agent,
        "create_github_pr",
        decision="allowed",
        arguments={"issue_key": "BIG-1"},
        status_code=200,
        response_body={"html_url": "https://example/pr/1", "head_branch": "b"},
    )
    items, _ = receipts.list_receipts(outcome="PR opened")
    assert len(items) == 1
    assert items[0]["card_id"] == "BIG-1"


def test_held_ticket_move_stays_open_until_the_owner_decides():
    agent, _ = gw.connect_agent("grok", "operate")
    receipts.on_tool(
        agent,
        "update_ticket",
        decision="held",
        arguments={"issue_key": "BIG-236", "status": "Done"},
        approval_id="apr_hold",
    )
    held, _ = receipts.list_receipts(card_id="BIG-236")
    assert len(held) == 1
    assert held[0]["status"] == receipts.STATUS_IN_PROGRESS
    assert held[0]["outcome"] == ""
    assert held[0]["approvals"]["requested"] == 1

    approval = gw.create_approval(
        agent,
        {"name": "update_ticket", "path": "/mcp/tools/update_ticket", "method": "POST"},
        {"issue_key": "BIG-236", "status": "Done"},
    )
    gw.deny_approval(approval["id"], by="owner", note="no")
    denied, _ = receipts.list_receipts(card_id="BIG-236")
    assert denied[0]["status"] == receipts.STATUS_FAILED
    assert denied[0]["outcome"] == "aborted"
    assert denied[0]["approvals"]["denied"] == 1
    assert denied[0]["failure_reason"] == "approval denied"


def test_approved_ticket_move_counts_the_grant_and_closes():
    agent, _ = gw.connect_agent("grok", "operate")
    receipts.on_tool(
        agent,
        "update_ticket",
        decision="held",
        arguments={"issue_key": "BIG-10", "status": "Final Review"},
        approval_id="apr_hold",
    )
    approval = gw.create_approval(
        agent,
        {"name": "update_ticket", "path": "/mcp/tools/update_ticket", "method": "POST"},
        {"issue_key": "BIG-10", "status": "Final Review"},
    )

    def dispatch(path, method, args):
        assert args["issue_key"] == "BIG-10"
        return 200, {"ok": True}, '{"ok": true, "issue_key": "BIG-10"}'

    done = gw.approve_approval(approval["id"], by="owner", dispatch=dispatch)
    assert done["status"] == "succeeded"
    items, _ = receipts.list_receipts(card_id="BIG-10")
    assert len(items) == 1
    assert items[0]["status"] == receipts.STATUS_COMPLETED
    assert items[0]["outcome"] == "card moved"
    assert items[0]["approvals"]["requested"] == 1
    assert items[0]["approvals"]["granted"] == 1


def test_ticket_move_ignores_missing_or_failed_status():
    agent, _ = gw.connect_agent("mover", "operate")
    args = {"issue_key": "BIG-12", "status": "Done"}
    receipts.on_tool(agent, "update_ticket", decision="allowed", arguments=args)
    receipts.on_tool(agent, "update_ticket", decision="allowed", arguments=args, status_code=0)
    receipts.on_tool(agent, "update_ticket", decision="allowed", arguments=args, status_code=500)
    open_run = receipts.list_receipts(card_id="BIG-12")[0][0]
    assert open_run["status"] == receipts.STATUS_IN_PROGRESS
    assert open_run["outcome"] == ""

    receipts.on_tool(agent, "update_ticket", decision="allowed", arguments=args, status_code=200)
    closed = receipts.list_receipts(card_id="BIG-12")[0][0]
    assert closed["status"] == receipts.STATUS_COMPLETED
    assert closed["outcome"] == "card moved"


def test_budget_exhausted_fails_the_run():
    agent, _ = gw.connect_agent("spender", "look")
    receipts.on_tool(agent, "get_latest_report", decision="denied", code="budget_exhausted")
    items, _ = receipts.list_receipts(agent_id="spender")
    assert len(items) == 1
    assert items[0]["status"] == receipts.STATUS_FAILED
    assert items[0]["outcome"] == "failed"
    assert items[0]["failure_reason"] == "budget exhausted"


def test_review_comment_outcome_is_pr_reviewed():
    agent, _ = gw.connect_agent("reviewer", "propose")
    receipts.on_tool(
        agent,
        "review_and_comment_pr",
        decision="allowed",
        arguments={"issue_key": "BIG-8"},
        status_code=200,
        response_body={"html_url": "https://example/pr/8"},
    )
    run = receipts.list_receipts(card_id="BIG-8")[0][0]
    assert run["outcome"] == "PR reviewed"
    assert run["artifacts"]["pr_url"] == "https://example/pr/8"


def test_firestore_list_receipts_orders_by_started_at_before_limit():
    from bigas.gateway.store import FirestoreGatewayStore

    store = object.__new__(FirestoreGatewayStore)
    query = mock.Mock()
    query.where.return_value = query
    query.order_by.return_value = query
    query.limit.return_value = query
    older = mock.Mock()
    older.to_dict.return_value = {"id": "run_old", "started_at": 1.0, "expire_at": "x"}
    newer = mock.Mock()
    newer.to_dict.return_value = {"id": "run_new", "started_at": 9.0, "expire_at": "y"}
    query.stream.return_value = [older, newer]
    store._receipts = mock.Mock()
    store._receipts.where.return_value = query
    store._firestore = mock.Mock()
    store._firestore.Query.DESCENDING = "DESCENDING"

    rows = store.list_receipts(outcome="failed", limit=10)

    store._receipts.where.assert_called_once_with("outcome", "==", "failed")
    query.order_by.assert_called_once_with("started_at", direction="DESCENDING")
    query.limit.assert_called_once_with(500)
    names = [call[0] for call in query.mock_calls]
    assert names.index("order_by") < names.index("limit")
    assert [row["id"] for row in rows] == ["run_new", "run_old"]
    assert "expire_at" not in rows[0]


def test_firestore_list_receipts_falls_back_when_ordered_query_fails():
    from bigas.gateway.store import FirestoreGatewayStore

    store = object.__new__(FirestoreGatewayStore)
    base = mock.Mock()
    ordered = mock.Mock()
    base.where.return_value = base
    base.order_by.return_value = ordered
    base.limit.return_value = base
    ordered.limit.return_value = ordered
    ordered.stream.side_effect = RuntimeError("requires an index")
    older = mock.Mock()
    older.to_dict.return_value = {"id": "run_old", "started_at": 1.0}
    newer = mock.Mock()
    newer.to_dict.return_value = {"id": "run_new", "started_at": 9.0}
    base.stream.return_value = [older, newer]
    store._receipts = base
    store._firestore = mock.Mock()
    store._firestore.Query.DESCENDING = "DESCENDING"

    rows = store.list_receipts(agent_id="grok-growth", limit=10)

    assert [row["id"] for row in rows] == ["run_new", "run_old"]
    ordered.stream.assert_called()
    base.stream.assert_called()


def test_list_receipts_clamps_limit_and_keeps_paging():
    store = receipts.get_gateway_store()
    # Whole seconds so the cursor's 6-decimal timestamp matches the stored value.
    base = float(int(time.time()))
    for i in range(105):
        store.put_receipt(
            {
                "id": f"run_{i:04d}",
                "agent_id": "pager",
                "started_at": base + i,
                "status": "completed",
                "outcome": "completed",
            }
        )
    page, cursor = receipts.list_receipts(agent_id="pager", limit=200)
    assert len(page) == 100
    assert cursor
    rest, next_cursor = receipts.list_receipts(agent_id="pager", limit=200, cursor=cursor)
    assert len(rest) == 5
    assert next_cursor is None
    assert {row["id"] for row in page}.isdisjoint({row["id"] for row in rest})
    assert page[0]["id"] == "run_0104"
    assert rest[-1]["id"] == "run_0000"


def test_list_receipts_non_positive_limit_returns_a_single_row():
    store = receipts.get_gateway_store()
    base = float(int(time.time()))
    for i in range(3):
        store.put_receipt(
            {
                "id": f"run_{i}",
                "agent_id": "pager",
                "started_at": base + i,
                "status": "completed",
                "outcome": "completed",
            }
        )
    page, cursor = receipts.list_receipts(agent_id="pager", limit=0)
    assert [row["id"] for row in page] == ["run_2"]
    assert cursor
    negative, _ = receipts.list_receipts(agent_id="pager", limit=-4)
    assert [row["id"] for row in negative] == ["run_2"]


def _receipt_doc(index, started_at=None):
    doc = mock.Mock()
    doc.to_dict.return_value = {
        "id": f"run_{index:04d}",
        "started_at": float(20_000 - index) if started_at is None else started_at,
    }
    return doc


def test_firestore_list_receipts_pages_past_the_first_batch():
    from bigas.gateway.store import FirestoreGatewayStore, _RECEIPT_PAGE_SIZE

    store = object.__new__(FirestoreGatewayStore)
    store._firestore = mock.Mock()
    store._firestore.Query.DESCENDING = "DESCENDING"
    first = [_receipt_doc(i) for i in range(_RECEIPT_PAGE_SIZE)]
    second = [_receipt_doc(i) for i in range(_RECEIPT_PAGE_SIZE, _RECEIPT_PAGE_SIZE + 15)]
    base = mock.Mock()
    page1 = mock.Mock()
    page2 = mock.Mock()
    base.order_by.return_value = base
    base.start_at.return_value = base
    base.limit.return_value = page1
    page1.stream.return_value = first
    page1.start_after.return_value = page2
    page2.stream.return_value = second
    store._receipts = base

    cursor_row = first[-1].to_dict()
    cursor = f"{cursor_row['started_at']:.6f}:{cursor_row['id']}"
    rows = store.list_receipts(limit=10, cursor=cursor)

    assert [row["id"] for row in rows] == [
        f"run_{i:04d}" for i in range(_RECEIPT_PAGE_SIZE, _RECEIPT_PAGE_SIZE + 10)
    ]
    base.start_at.assert_called_once_with({"started_at": float(f"{cursor_row['started_at']:.6f}")})
    page1.start_after.assert_called_once_with(first[-1])


def test_firestore_list_receipts_keeps_same_timestamp_lower_id():
    from bigas.gateway.store import FirestoreGatewayStore

    store = object.__new__(FirestoreGatewayStore)
    store._firestore = mock.Mock()
    store._firestore.Query.DESCENDING = "DESCENDING"
    high = mock.Mock()
    high.to_dict.return_value = {"id": "run_b", "started_at": 5.0}
    low = mock.Mock()
    low.to_dict.return_value = {"id": "run_a", "started_at": 5.0}
    older = mock.Mock()
    older.to_dict.return_value = {"id": "run_old", "started_at": 4.0}
    base = mock.Mock()
    base.order_by.return_value = base
    base.start_at.return_value = base
    base.limit.return_value = base
    base.stream.return_value = [high, low, older]
    store._receipts = base

    rows = store.list_receipts(limit=10, cursor=f"{5.0:.6f}:run_b")

    assert [row["id"] for row in rows] == ["run_a", "run_old"]
    base.start_at.assert_called_once_with({"started_at": 5.0})


def test_firestore_list_receipts_fallback_pages_past_the_first_batch():
    from bigas.gateway.store import FirestoreGatewayStore

    store = object.__new__(FirestoreGatewayStore)
    store._firestore = mock.Mock()
    store._firestore.Query.DESCENDING = "DESCENDING"
    older = [_receipt_doc(i) for i in range(500, 1000)]
    newest = [_receipt_doc(i) for i in range(3)]
    base = mock.Mock()
    ordered = mock.Mock()
    page1 = mock.Mock()
    page2 = mock.Mock()
    base.order_by.return_value = ordered
    ordered.limit.return_value = ordered
    ordered.stream.side_effect = RuntimeError("requires an index")
    base.limit.return_value = page1
    page1.stream.return_value = older
    page1.start_after.return_value = page2
    page2.stream.return_value = newest
    store._receipts = base

    rows = store.list_receipts(limit=3)

    assert [row["id"] for row in rows] == ["run_0000", "run_0001", "run_0002"]
    page1.start_after.assert_called_once_with(older[-1])


def test_put_receipt_coerces_timestamp_expires_at():
    from datetime import datetime, timezone

    from bigas.gateway.store import FirestoreGatewayStore

    class Stamp:
        def timestamp(self):
            return 1_800_000_000.0

    store = object.__new__(FirestoreGatewayStore)
    doc = mock.Mock()
    store._receipts = mock.Mock()
    store._receipts.document.return_value = doc
    expires = datetime(2027, 6, 1, tzinfo=timezone.utc)
    store.put_receipt({"id": "run_dt", "started_at": expires.timestamp() - 10, "expires_at": expires})
    saved = doc.set.call_args[0][0]
    assert saved["expire_at"] == datetime.fromtimestamp(expires.timestamp(), tz=timezone.utc)

    store.put_receipt({"id": "run_stamp", "started_at": 1_700_000_000.0, "expires_at": Stamp()})
    stamped = doc.set.call_args[0][0]
    assert stamped["expire_at"] == datetime.fromtimestamp(1_800_000_000.0, tz=timezone.utc)


def test_as_epoch_accepts_datetime_like():
    from datetime import datetime, timezone

    from bigas.gateway.store import as_epoch

    dt = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    assert as_epoch(dt) == dt.timestamp()
    assert as_epoch(12.5) == 12.5
    assert as_epoch("12.5") == 12.5
    assert as_epoch(None) == 0.0
    assert as_epoch("nope") == 0.0
    assert as_epoch("2025-01-01T00:00:00Z") == datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp()
    assert as_epoch("2026-12-01T12:00:00+00:00") == dt.timestamp()


def test_gateway_run_indexes_cover_outcome_and_combined_filters():
    data = json.loads((Path(__file__).resolve().parents[1] / "firestore.indexes.json").read_text())
    groups = [
        tuple((field["fieldPath"], field["order"]) for field in idx["fields"])
        for idx in data["indexes"]
        if idx.get("collectionGroup") == "gateway_agent_runs"
    ]
    needed = [
        (("outcome", "ASCENDING"), ("started_at", "DESCENDING")),
        (("agent_id", "ASCENDING"), ("status", "ASCENDING"), ("started_at", "DESCENDING")),
        (("agent_id", "ASCENDING"), ("card_id", "ASCENDING"), ("started_at", "DESCENDING")),
        (("agent_id", "ASCENDING"), ("outcome", "ASCENDING"), ("started_at", "DESCENDING")),
        (("card_id", "ASCENDING"), ("outcome", "ASCENDING"), ("started_at", "DESCENDING")),
        (
            ("agent_id", "ASCENDING"),
            ("card_id", "ASCENDING"),
            ("outcome", "ASCENDING"),
            ("started_at", "DESCENDING"),
        ),
    ]
    for fields in needed:
        assert fields in groups
