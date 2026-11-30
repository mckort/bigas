"""OKR revenue evidence and heuristic currents."""

from __future__ import annotations

import json

from bigas.okr.plan import apply_current_updates, heuristic_revenue_currents
from bigas.okr.revenue import (
    fetch_accounted_metrics,
    fetch_store_metrics,
    fetch_stripe_metrics,
    format_revenue_evidence,
    gather_revenue_evidence,
)


def test_store_metrics_unconfigured(monkeypatch):
    for name in (
        "GPW_STORE_OKR_METRICS_URL",
        "GPW_STORE_API_URL",
        "GPW_STORE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    out = fetch_store_metrics()
    assert out["status"] == "unconfigured"
    assert "note" in out


def test_store_metrics_from_orders_list():
    from bigas.okr import revenue as mod

    orders = [
        {"status": "PAID", "owner_email": "a@example.com"},
        {"status": "PAID", "owner_email": "b@example.com"},
        {"status": "PAID", "owner_email": "a@example.com"},
        {"status": "DRAFT", "owner_email": "c@example.com"},
    ]
    metrics = mod._metrics_from_orders(orders)
    assert metrics["paying_customers"] == 2
    assert metrics["paid_orders"] == 3


def test_store_metrics_success(monkeypatch):
    class Resp:
        status_code = 200

        @staticmethod
        def json():
            return {
                "orders": [
                    {"status": "COMMITTED", "customer_email": "one@x.com"},
                    {"status": "COMMITTED", "customer_email": "two@x.com"},
                    {"status": "COMMITTED", "customer_email": "one@x.com"},
                ]
            }

    monkeypatch.setenv("GPW_STORE_OKR_METRICS_URL", "https://store.example/internal/okr-metrics")
    monkeypatch.setattr("bigas.okr.revenue.requests.get", lambda *a, **k: Resp())
    out = fetch_store_metrics()
    assert out["status"] == "ok"
    assert out["data"]["paying_customers"] == 2
    assert out["data"]["paid_orders"] == 3


def test_stripe_missing_config(monkeypatch):
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    out = fetch_stripe_metrics()
    assert out["status"] == "unconfigured"


def test_accounted_missing_config(monkeypatch):
    monkeypatch.delenv("ACCOUNTED_API_KEY", raising=False)
    monkeypatch.delenv("ACCOUNTED_CFO_COMPANIES", raising=False)
    out = fetch_accounted_metrics(project_key="GPWW")
    assert out["status"] == "unconfigured"


def test_gpww_17_kr_update():
    block = {
        "store": {
            "status": "ok",
            "data": {"paying_customers": 3, "paid_orders": 4},
            "fetched_at": "2026-01-15T12:00:00Z",
        },
        "stripe": {"status": "unconfigured", "note": "STRIPE_API_KEY is not set"},
        "accounted": {"status": "unconfigured", "note": "ACCOUNTED_CFO_COMPANIES is not set"},
    }
    krs = [
        {
            "id": "kr-testgpww",
            "title": "10 paying customers before the end of the year",
            "metric": "paying customers",
            "measurable": True,
            "source": "store",
            "baseline": 0,
            "target": 10,
            "current": 0,
        }
    ]
    updates = heuristic_revenue_currents(krs, block)
    assert len(updates) == 1
    assert updates[0]["current"] == 3
    assert updates[0]["source"] == "store"
    assert updates[0]["updated_at"].endswith("Z")

    merged = apply_current_updates([dict(krs[0])], updates)
    assert merged[0]["current"] == 3
    assert merged[0]["source"] == "store"
    assert merged[0]["updated_at"]


def test_gather_okr_evidence_includes_revenue_notes(monkeypatch):
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    monkeypatch.delenv("GPW_STORE_OKR_METRICS_URL", raising=False)
    monkeypatch.delenv("GPW_STORE_API_URL", raising=False)
    block = gather_revenue_evidence(project_key="GPWW")
    text = format_revenue_evidence(block)
    assert "store: not configured" in text.lower() or "store:" in text.lower()
    assert "stripe: not configured" in text.lower()
    payload = json.dumps(block)
    assert "unconfigured" in payload


def test_store_api_error_does_not_raise(monkeypatch):
    def _boom(*_a, **_k):
        raise TimeoutError("connection timed out")

    monkeypatch.setenv("GPW_STORE_OKR_METRICS_URL", "https://store.example/metrics")
    monkeypatch.setattr("bigas.okr.revenue.requests.get", _boom)
    out = fetch_store_metrics()
    assert out["status"] == "error"
    assert "timed out" in (out.get("note") or "").lower()
