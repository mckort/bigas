"""Gateway audit log API and pagination."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from unittest import mock

import pytest

os.environ.setdefault("CHAT_STORAGE_MODE", "memory")

from bigas.gateway import audit_api, service as gw
from bigas.gateway.store import (
    _AUDIT_QUERY_BATCH,
    _AUDIT_SCAN_BATCHES,
    _AuditRead,
    _audit_read_bounds,
    _cursor_parts,
    format_audit_cursor,
    get_gateway_store,
    reset_gateway_store_for_tests,
    valid_audit_cursor,
)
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


def test_audit_api_rejects_malformed_cursor(full_app):
    auth = {"Authorization": "Bearer dev-token"}
    client = full_app.test_client()
    for cursor in ("malformed", "nan:row", "inf:row"):
        resp = client.get("/api/gateway/audit", query_string={"cursor": cursor}, headers=auth)
        assert resp.status_code == 400
        assert "cursor" in (resp.get_json() or {}).get("error", "")
    ok = client.get("/api/gateway/audit", query_string={"cursor": "1.5:row"}, headers=auth)
    assert ok.status_code == 200


def test_audit_api_rejects_non_finite_since_and_until(full_app):
    auth = {"Authorization": "Bearer dev-token"}
    client = full_app.test_client()
    for param in ("since", "until"):
        for value in ("nan", "inf", "-inf", "NaN", "Infinity"):
            resp = client.get("/api/gateway/audit", query_string={param: value}, headers=auth)
            assert resp.status_code == 400, (param, value, resp.get_json())
            assert param in (resp.get_json() or {}).get("error", "")
    ok = client.get(
        "/api/gateway/audit",
        query_string={"since": "1", "until": "2"},
        headers=auth,
    )
    assert ok.status_code == 200


def _rounding_boundary() -> float:
    """A recent timestamp that ``:.6f`` rounds upward."""
    ts = float(int(time.time())) + 0.1234567
    assert float(f"{ts:.6f}") > ts
    return ts


def _walk_page(limit=50, **kwargs):
    seen = []
    cursor = None
    for _ in range(100):
        page, cursor = audit_api.list_audit_page(limit=limit, cursor=cursor, **kwargs)
        seen.extend(row["id"] for row in page)
        if not cursor:
            return seen
    raise AssertionError(f"pagination did not finish after {len(seen)} rows")


def test_format_audit_cursor_preserves_float_precision():
    ts = _rounding_boundary()
    cursor = format_audit_cursor({"ts": ts, "id": "edge"})
    assert _cursor_parts(cursor) == (ts, "edge")
    assert cursor.split(":", 1)[0] != f"{ts:.6f}"


def test_cursor_upper_bound_includes_same_timestamp():
    lower, upper, after_ts, after_id = _audit_read_bounds(
        since=None, until=50, cursor="40.5:abc"
    )
    assert upper == 40.5
    assert after_ts == 40.5
    assert after_id == "abc"
    assert lower <= time.time()
    _, tighter, _, _ = _audit_read_bounds(since=None, until=10, cursor="40:abc")
    assert tighter == 10
    _, open_ended, _, _ = _audit_read_bounds(since=None, until=None, cursor=None)
    assert open_ended is None


def test_malformed_cursor_does_not_close_the_window():
    assert _cursor_parts("malformed") is None
    assert _cursor_parts("nan:row") is None
    assert _cursor_parts("inf:row") is None
    assert valid_audit_cursor("malformed") is False
    assert valid_audit_cursor("") is True
    assert valid_audit_cursor("1.5:row") is True
    _, upper, after_ts, after_id = _audit_read_bounds(since=None, until=None, cursor="malformed")
    assert upper is None
    assert (after_ts, after_id) == (0.0, "")
    _, bounded, _, _ = _audit_read_bounds(since=None, until=50, cursor="not-a-cursor")
    assert bounded == 50


def test_page_boundary_does_not_repeat_rounded_timestamp():
    gw.connect_agent("alpha", "propose")
    boundary = _rounding_boundary()
    _seed_audit("alpha", "older", boundary - 10)
    _seed_audit("alpha", "edge", boundary)
    _seed_audit("alpha", "newer", boundary + 10)

    page1, cur1 = audit_api.list_audit_page(limit=1)
    assert page1[0]["id"] == "newer"
    page2, cur2 = audit_api.list_audit_page(limit=1, cursor=cur1)
    assert page2[0]["id"] == "edge"
    assert float(cur2.split(":", 1)[0]) == boundary
    page3, _ = audit_api.list_audit_page(limit=1, cursor=cur2)
    assert [row["id"] for row in page3] == ["older"]


def test_same_timestamp_pages_by_id():
    gw.connect_agent("alpha", "propose")
    ts = time.time()
    for audit_id in ("a", "c", "b"):
        _seed_audit("alpha", audit_id, ts)
    assert _walk_page(limit=1, agent_id="alpha") == ["c", "b", "a"]


def test_pagination_reaches_rows_past_the_first_window():
    gw.connect_agent("alpha", "propose")
    total = 600
    base = time.time()
    for i in range(total):
        _seed_audit("alpha", f"r{i:04d}", base - (total - 1 - i))
    assert _walk_page(limit=50, agent_id="alpha") == [f"r{i:04d}" for i in range(total - 1, -1, -1)]


def test_all_agents_pagination_is_not_capped_per_agent():
    base = time.time()
    expected = []
    for agent, offset in (("alpha", 0), ("beta", 1)):
        gw.connect_agent(agent, "look")
        for i in range(250):
            ts = base - (i * 2 + offset)
            audit_id = f"{agent}-{i:04d}"
            _seed_audit(agent, audit_id, ts)
            expected.append((ts, audit_id))
    expected.sort(key=lambda item: (item[0], item[1]), reverse=True)
    assert _walk_page(limit=40) == [audit_id for _, audit_id in expected]


def test_filters_reach_rows_behind_a_non_matching_prefix():
    gw.connect_agent("alpha", "propose")
    base = time.time()
    _seed_audit(
        "alpha",
        "denied-old",
        base - 800,
        decision="denied",
        exec_status="aborted",
        project_key="gpw",
        service="Gmail",
    )
    for i in range(550):
        _seed_audit("alpha", f"ok{i:04d}", base - 700 + i, decision="allowed", service="jira")

    denied, cursor = audit_api.list_audit_page(decision="denied")
    assert [row["id"] for row in denied] == ["denied-old"]
    assert cursor is None
    assert [row["id"] for row in audit_api.list_audit_page(service="gmail")[0]] == ["denied-old"]
    assert [row["id"] for row in audit_api.list_audit_page(project_key="gpw")[0]] == ["denied-old"]
    assert [row["id"] for row in audit_api.list_audit_page(exec_status="aborted")[0]] == ["denied-old"]


def test_since_and_until_bound_the_page():
    gw.connect_agent("alpha", "propose")
    base = time.time()
    stamps = [base - (9 - i) for i in range(10)]
    for i, ts in enumerate(stamps):
        _seed_audit("alpha", f"r{i}", ts)
    rows, cursor = audit_api.list_audit_page(since=stamps[3], until=stamps[5], limit=10)
    assert [row["id"] for row in rows] == ["r5", "r4", "r3"]
    assert cursor is None
    page, next_cursor = audit_api.list_audit_page(since=stamps[0], until=stamps[9], limit=2)
    assert [row["id"] for row in page] == ["r9", "r8"]
    rest, _ = audit_api.list_audit_page(since=stamps[0], until=stamps[9], limit=2, cursor=next_cursor)
    assert [row["id"] for row in rest] == ["r7", "r6"]


def test_gateway_audit_indexes_cover_ts_and_id():
    data = json.loads((Path(__file__).resolve().parents[1] / "firestore.indexes.json").read_text())
    scopes = {
        idx.get("queryScope")
        for idx in data["indexes"]
        if idx.get("collectionGroup") == "gateway_audit"
        and [(field["fieldPath"], field["order"]) for field in idx["fields"]]
        == [("ts", "DESCENDING"), ("id", "DESCENDING")]
    }
    assert scopes == {"COLLECTION", "COLLECTION_GROUP"}


class _Snap:
    def __init__(self, row):
        self._row = dict(row)
        self.id = str(self._row.get("id") or "")
        # Firestore document ids live on the snapshot. Some stored bodies omit
        # the id field; tests opt into that shape with ``_omit_body_id``.
        if self._row.pop("_omit_body_id", False):
            self._row.pop("id", None)

    def to_dict(self):
        return dict(self._row)


class _Query:
    def __init__(self, rows, log):
        self._rows = rows
        self._log = log
        self._lower = None
        self._upper = None
        self._start = None
        self._limit = None

    def _copy(self):
        copied = _Query(self._rows, self._log)
        copied._lower = self._lower
        copied._upper = self._upper
        copied._start = self._start
        copied._limit = self._limit
        return copied

    def order_by(self, field, direction=None):
        self._log.append(("order_by", field, direction))
        return self

    def where(self, field, op, value):
        copied = self._copy()
        if field == "ts" and op == ">=":
            copied._lower = value
        elif field == "ts" and op == "<=":
            copied._upper = value
        else:
            raise AssertionError((field, op, value))
        return copied

    def start_after(self, position):
        copied = self._copy()
        if isinstance(position, (list, tuple)):
            copied._start = (float(position[0]), str(position[1]))
        elif isinstance(position, dict):
            copied._start = (float(position["ts"]), str(position["id"]))
        else:
            row = position.to_dict() or {}
            doc_id = row.get("id") or getattr(position, "id", "")
            copied._start = (float(row["ts"]), str(doc_id))
        return copied

    def limit(self, count):
        copied = self._copy()
        copied._limit = count
        return copied

    def stream(self):
        self._log.append(("stream", self._limit))
        rows = sorted(self._rows, key=lambda row: (float(row["ts"]), str(row["id"])), reverse=True)
        if self._lower is not None:
            rows = [row for row in rows if row["ts"] >= self._lower]
        if self._upper is not None:
            rows = [row for row in rows if row["ts"] <= self._upper]
        if self._start is not None:
            start_ts, start_id = self._start
            rows = [
                row
                for row in rows
                if row["ts"] < start_ts or (row["ts"] == start_ts and str(row["id"]) < start_id)
            ]
        if self._limit is not None:
            rows = rows[: self._limit]
        return [_Snap(row) for row in rows]


def _firestore_store(rows):
    from bigas.gateway.store import FirestoreGatewayStore

    store = object.__new__(FirestoreGatewayStore)
    log = []
    group = _Query(rows, log)
    sub = _Query(rows, log)
    doc = mock.Mock()
    doc.collection.return_value = sub
    store._db = mock.Mock()
    store._db.collection_group.return_value = group
    store._agents = mock.Mock()
    store._agents.document.return_value = doc
    store._firestore = mock.Mock()
    store._firestore.Query.DESCENDING = "DESCENDING"
    store.list_agents = mock.Mock(side_effect=AssertionError("list_agents"))
    store._log = log
    return store


def _audit_row(audit_id, ts, **extra):
    row = {
        "id": audit_id,
        "ts": ts,
        "agent_id": "alpha",
        "decision": "allowed",
        "exec_status": "success",
        "project_key": "BIG",
        "service": "jira",
        "expire_at": "drop-me",
    }
    row.update(extra)
    return row


def _walk_store(store, limit=50, **kwargs):
    seen = []
    cursor = None
    for _ in range(100):
        page = store.list_audits(limit=limit, cursor=cursor, **kwargs)
        chunk = page[:limit]
        seen.extend(row["id"] for row in chunk)
        if len(page) <= limit:
            return seen
        cursor = format_audit_cursor(chunk[-1])
    raise AssertionError(f"pagination did not finish after {len(seen)} rows")


def test_firestore_list_audits_uses_one_collection_group_query():
    base = time.time()
    total = _AUDIT_QUERY_BATCH + 40
    rows = [
        _audit_row(f"r{i:04d}", base - (total - 1 - i))
        for i in range(total)
    ]
    store = _firestore_store(rows)
    seen = _walk_store(store, limit=50)
    assert seen == [f"r{i:04d}" for i in range(total - 1, -1, -1)]
    assert len(seen) == len(set(seen))
    store._db.collection_group.assert_called_with("gateway_audit")
    store._agents.document.assert_not_called()
    orders = [entry for entry in store._log if entry[0] == "order_by"]
    assert ("order_by", "ts", "DESCENDING") in orders
    assert ("order_by", "id", "DESCENDING") in orders
    assert "expire_at" not in store.list_audits(limit=1)[0]


@pytest.mark.parametrize("agent_id", [None, "alpha"])
def test_firestore_filter_scans_past_non_matching_batch(agent_id):
    base = time.time()
    width = _AUDIT_QUERY_BATCH + 15
    rows = [_audit_row(f"a{i:04d}", base - (width - i)) for i in range(width)]
    rows.append(
        _audit_row(
            "denied-old",
            base - (width + 5),
            decision="denied",
            exec_status="aborted",
            project_key="gpw",
            service="Gmail",
        )
    )
    store = _firestore_store(rows)
    found = store.list_audits(agent_id=agent_id, decision="denied", limit=10)
    assert [row["id"] for row in found] == ["denied-old"]
    assert getattr(found, "resume_cursor", None) is None
    assert [row["id"] for row in store.list_audits(agent_id=agent_id, service="gmail", limit=10)] == [
        "denied-old"
    ]
    # Two filtered reads, each one query — not one query per agent, even when
    # the match sits past the first batch.
    if agent_id:
        assert store._db.collection_group.call_count == 0
        assert store._agents.document.call_count == 2
        store._agents.document.return_value.collection.assert_called_with("gateway_audit")
    else:
        assert store._agents.document.call_count == 0
        assert store._db.collection_group.call_count == 2


def test_firestore_cursor_does_not_repeat_boundary_row():
    boundary = _rounding_boundary()
    rows = [
        _audit_row("older", boundary - 10),
        _audit_row("edge", boundary),
        _audit_row("newer", boundary + 10),
    ]
    store = _firestore_store(rows)
    page = store.list_audits(limit=1)
    assert [row["id"] for row in page[:1]] == ["newer"]
    cursor = format_audit_cursor(page[0])
    assert store.list_audits(limit=1, cursor=cursor)[0]["id"] == "edge"
    edge_cursor = format_audit_cursor({"ts": boundary, "id": "edge"})
    assert [row["id"] for row in store.list_audits(limit=2, cursor=edge_cursor)] == ["older"]


def _stream_count(store) -> int:
    return sum(1 for entry in store._log if entry[0] == "stream")


def test_audit_scan_budget_defaults_to_five_batches():
    assert _AUDIT_SCAN_BATCHES == 5
    assert _AUDIT_SCAN_BATCHES * _AUDIT_QUERY_BATCH == 1500


def test_firestore_malformed_cursor_returns_newest_rows():
    base = time.time()
    rows = [_audit_row("older", base - 10), _audit_row("newer", base)]
    store = _firestore_store(rows)
    found = store.list_audits(limit=10, cursor="malformed")
    assert [row["id"] for row in found] == ["newer", "older"]


def test_firestore_scan_budget_returns_tail_cursor(monkeypatch):
    monkeypatch.setattr("bigas.gateway.store._AUDIT_SCAN_BATCHES", 1)
    base = time.time()
    rows = [_audit_row(f"a{i:04d}", base - i) for i in range(_AUDIT_QUERY_BATCH)]
    rows.append(_audit_row("denied-old", base - (_AUDIT_QUERY_BATCH + 5), decision="denied"))
    store = _firestore_store(rows)
    monkeypatch.setattr(audit_api, "get_gateway_store", lambda: store)

    items, cursor = audit_api.list_audit_page(decision="denied", limit=10)
    assert items == []
    assert cursor == format_audit_cursor(rows[_AUDIT_QUERY_BATCH - 1])
    assert _stream_count(store) == 1

    rest, done = audit_api.list_audit_page(decision="denied", limit=10, cursor=cursor)
    assert [row["id"] for row in rest] == ["denied-old"]
    assert done is None
    assert _stream_count(store) == 2


def test_firestore_resume_cursor_uses_snapshot_id_when_body_omits_it(monkeypatch):
    monkeypatch.setattr("bigas.gateway.store._AUDIT_SCAN_BATCHES", 1)
    base = time.time()
    rows = [
        _audit_row(f"a{i:04d}", base - i, _omit_body_id=True) for i in range(_AUDIT_QUERY_BATCH)
    ]
    rows.append(_audit_row("denied-old", base - (_AUDIT_QUERY_BATCH + 5), decision="denied"))
    store = _firestore_store(rows)
    tail_id = f"a{_AUDIT_QUERY_BATCH - 1:04d}"
    tail_ts = base - (_AUDIT_QUERY_BATCH - 1)

    first = store.list_audits(decision="denied", limit=10)
    assert list(first) == []
    assert first.resume_cursor == format_audit_cursor({"ts": tail_ts, "id": tail_id})
    assert not str(first.resume_cursor).endswith(":None")

    second = store.list_audits(decision="denied", limit=10, cursor=first.resume_cursor)
    assert [row["id"] for row in second] == ["denied-old"]


def test_firestore_same_timestamp_continues_when_body_omits_id(monkeypatch):
    monkeypatch.setattr("bigas.gateway.store._AUDIT_QUERY_BATCH", 2)
    ts = time.time()
    rows = [
        _audit_row(doc_id, ts, _omit_body_id=True, decision="denied" if doc_id == "a" else "allowed")
        for doc_id in ("e", "d", "c", "b", "a")
    ]
    store = _firestore_store(rows)
    found = store.list_audits(decision="denied", limit=10)
    assert [row["id"] for row in found] == ["a"]
    assert getattr(found, "resume_cursor", None) is None


def test_firestore_scan_budget_keeps_partial_matches(monkeypatch):
    monkeypatch.setattr("bigas.gateway.store._AUDIT_SCAN_BATCHES", 1)
    base = time.time()
    rows = [_audit_row(f"d{i}", base - i, decision="denied") for i in range(3)]
    rows.extend(_audit_row(f"a{i:04d}", base - 3 - i) for i in range(_AUDIT_QUERY_BATCH))
    rows.append(_audit_row("later", base - 3 - _AUDIT_QUERY_BATCH - 1, decision="denied"))
    store = _firestore_store(rows)

    first = store.list_audits(decision="denied", limit=10)
    assert [row["id"] for row in first] == ["d0", "d1", "d2"]
    assert first.resume_cursor == format_audit_cursor(rows[_AUDIT_QUERY_BATCH - 1])
    assert _stream_count(store) == 1

    second = store.list_audits(decision="denied", limit=10, cursor=first.resume_cursor)
    assert [row["id"] for row in second] == ["later"]
    assert getattr(second, "resume_cursor", None) is None


def test_full_page_cursor_ignores_resume_tail():
    page = _AuditRead(
        [
            {"id": "a", "ts": 3.0},
            {"id": "b", "ts": 2.0},
            {"id": "c", "ts": 1.0},
        ],
        resume_cursor="should-not-win",
    )
    store = mock.Mock()
    store.list_audits.return_value = page
    with mock.patch.object(audit_api, "get_gateway_store", lambda: store):
        items, cursor = audit_api.list_audit_page(limit=2)
    assert [row["id"] for row in items] == ["a", "b"]
    assert cursor == format_audit_cursor({"id": "b", "ts": 2.0})
