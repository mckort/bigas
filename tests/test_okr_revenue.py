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
    out = fetch_store_metrics(project_key="GPWW")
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
    out = fetch_store_metrics(project_key="GPWW")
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
    out = fetch_store_metrics(project_key="GPW-PROD")
    assert out["status"] == "error"
    assert "timed out" in (out.get("note") or "").lower()


class _JsonResp:
    def __init__(self, payload, status_code=200):
        self.status_code = status_code
        self._payload = payload
        self.text = payload if isinstance(payload, str) else json.dumps(payload)

    def json(self):
        return self._payload


def test_negative_paid_statuses_are_not_orders():
    from bigas.okr import revenue as mod

    orders = [
        {"status": "UNPAID", "owner_email": "a@example.com"},
        {"status": "NOT_PAID", "owner_email": "b@example.com"},
        {"status": "not paid", "owner_email": "c@example.com"},
        {"status": "PAYMENT_PAID", "owner_email": "d@example.com"},
        {"status": "ORDER-COMMITTED", "owner_email": "d@example.com"},
        {"status": "DRAFT", "owner_email": "e@example.com"},
    ]
    metrics = mod._metrics_from_orders(orders)
    assert metrics["paid_orders"] == 2
    assert metrics["paying_customers"] == 1


def test_store_metrics_skip_non_gpw_projects(monkeypatch):
    monkeypatch.setenv("GPW_STORE_OKR_METRICS_URL", "https://store.example/metrics")

    def _boom(*_a, **_k):
        raise AssertionError("non-GPW project must not query the GPW store")

    monkeypatch.setattr("bigas.okr.revenue.requests.get", _boom)
    out = fetch_store_metrics(project_key="VFA")
    assert out["status"] == "unconfigured"
    assert "gpw" in (out.get("note") or "").lower()
    skipped = fetch_store_metrics(project_key="")
    assert skipped["status"] == "unconfigured"


def test_empty_brand_does_not_match_every_accounted_company(monkeypatch):
    from bigas.okr import revenue as mod

    monkeypatch.setenv(
        "ACCOUNTED_CFO_COMPANIES",
        "Scaleup Advisor:111\nGreen Promo Wear:222\n",
    )
    assert mod._accounted_company_for_project("") is None
    assert mod._accounted_company_for_project("VFA") is None
    assert mod._accounted_company_for_project("GPWW") == "Green Promo Wear"

    monkeypatch.setattr("bigas.portfolio.brand_name", lambda _key: "")
    assert mod._accounted_company_for_project("GPWW") is None

    monkeypatch.setenv("ACCOUNTED_CFO_COMPANIES", "Only Co:9\n")
    assert mod._accounted_company_for_project("NOPE") == "Only Co"


def test_accounted_metrics_do_not_leak_across_projects(monkeypatch):
    monkeypatch.setenv("ACCOUNTED_API_KEY", "test-key")
    monkeypatch.setenv(
        "ACCOUNTED_CFO_COMPANIES",
        "Scaleup Advisor:111\nGreen Promo Wear:222\n",
    )
    monkeypatch.setattr(
        "bigas.cockpit_money._books",
        lambda _today: {
            "configured": True,
            "companies": [
                {"label": "Scaleup Advisor", "revenue": 10, "month": "2026-11"},
                {"label": "Green Promo Wear", "revenue": 99, "month": "2026-11"},
            ],
        },
    )
    missed = fetch_accounted_metrics(project_key="VFA")
    assert missed["status"] == "error"
    assert missed["data"] == {}
    blank = fetch_accounted_metrics(project_key="")
    assert blank["status"] == "error"
    hit = fetch_accounted_metrics(project_key="GPWW")
    assert hit["status"] == "ok"
    assert hit["data"]["mtd_revenue"] == 99
    assert hit["data"]["company"] == "Green Promo Wear"
    assert hit["data"]["currency"] == "SEK"


def test_monthly_recurring_cents_normalizes_interval():
    from bigas.okr.revenue import _monthly_recurring_cents

    assert _monthly_recurring_cents(120000, 1, {"interval": "year", "interval_count": 1}) == 10000
    assert _monthly_recurring_cents(5000, 2, {"interval": "month", "interval_count": 1}) == 10000
    assert _monthly_recurring_cents(1200, 1, {"interval": "week", "interval_count": 1}) == int(round(1200 * 52 / 12))
    assert _monthly_recurring_cents(1000, 1, {"interval": "month", "interval_count": 3}) == int(round(1000 / 3))
    assert _monthly_recurring_cents(1000, 1, {}) is None


def test_stripe_mrr_refunds_and_currency(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test")

    def fake_get(url, **_kwargs):
        if url.endswith("/customers/search"):
            return _JsonResp({"data": [], "total_count": 2, "has_more": False})
        if url.endswith("/subscriptions"):
            return _JsonResp(
                {
                    "data": [
                        {
                            "id": "sub_1",
                            "items": {
                                "data": [
                                    {
                                        "quantity": 1,
                                        "price": {
                                            "unit_amount": 120000,
                                            "currency": "sek",
                                            "recurring": {"interval": "year", "interval_count": 1},
                                        },
                                    },
                                    {
                                        "quantity": 1,
                                        "price": {
                                            "unit_amount": 5000,
                                            "currency": "usd",
                                            "recurring": {"interval": "month", "interval_count": 1},
                                        },
                                    },
                                    {
                                        "quantity": 1,
                                        "price": {"unit_amount": 9000, "currency": "sek"},
                                    },
                                ]
                            },
                        }
                    ],
                    "has_more": False,
                }
            )
        if url.endswith("/charges"):
            return _JsonResp(
                {
                    "data": [
                        {
                            "id": "ch_1",
                            "paid": True,
                            "refunded": False,
                            "amount": 10000,
                            "amount_refunded": 2500,
                            "currency": "sek",
                        },
                        {
                            "id": "ch_2",
                            "paid": True,
                            "refunded": True,
                            "amount": 8000,
                            "amount_refunded": 8000,
                            "currency": "sek",
                        },
                        {
                            "id": "ch_3",
                            "paid": True,
                            "refunded": False,
                            "amount": 999,
                            "amount_refunded": 0,
                            "currency": "usd",
                        },
                    ],
                    "has_more": False,
                }
            )
        raise AssertionError(url)

    monkeypatch.setattr("bigas.okr.revenue.requests.get", fake_get)
    out = fetch_stripe_metrics()
    assert out["status"] == "ok"
    assert out["data"]["currency"] == "SEK"
    assert out["data"]["customer_count"] == 2
    assert out["data"]["mrr"] == 100.0
    assert out["data"]["mtd_payments"] == 75.0
    assert "USD" in (out.get("note") or "")


def test_stripe_pagination_is_capped(monkeypatch):
    from bigas.okr.revenue import _STRIPE_MAX_PAGES

    monkeypatch.setenv("STRIPE_API_KEY", "sk_test")
    counts = {"subscriptions": 0, "charges": 0, "customers": 0}

    def fake_get(url, **_kwargs):
        if url.endswith("/customers/search"):
            return _JsonResp({"data": [{"id": "cus_1"}], "total_count": 50, "has_more": False})
        if url.endswith("/subscriptions"):
            counts["subscriptions"] += 1
            n = counts["subscriptions"]
            return _JsonResp({"data": [{"id": f"sub_{n}", "items": {"data": []}}], "has_more": True})
        if url.endswith("/charges"):
            counts["charges"] += 1
            n = counts["charges"]
            return _JsonResp({"data": [{"id": f"ch_{n}", "paid": False}], "has_more": True})
        if url.endswith("/customers"):
            counts["customers"] += 1
            return _JsonResp({"data": [{"id": "cus_x"}], "has_more": True})
        raise AssertionError(url)

    monkeypatch.setattr("bigas.okr.revenue.requests.get", fake_get)
    out = fetch_stripe_metrics()
    assert out["status"] == "ok"
    assert counts["customers"] == 0
    assert counts["subscriptions"] == _STRIPE_MAX_PAGES
    assert counts["charges"] == _STRIPE_MAX_PAGES
    note = out.get("note") or ""
    assert "MRR capped" in note
    assert "month-to-date payments capped" in note


def test_stripe_customer_list_is_capped_when_search_fails(monkeypatch):
    from bigas.okr.revenue import _STRIPE_MAX_PAGES

    monkeypatch.setenv("STRIPE_API_KEY", "sk_test")
    counts = {"customers": 0}

    def fake_get(url, **_kwargs):
        if url.endswith("/customers/search"):
            return _JsonResp("search unavailable", status_code=400)
        if url.endswith("/customers"):
            counts["customers"] += 1
            n = counts["customers"]
            return _JsonResp({"data": [{"id": f"cus_{n}"}], "has_more": True})
        if url.endswith("/subscriptions"):
            return _JsonResp({"data": [{"id": "sub_1", "items": {"data": []}}], "has_more": False})
        if url.endswith("/charges"):
            return _JsonResp({"data": [{"id": "ch_1", "paid": False}], "has_more": False})
        raise AssertionError(url)

    monkeypatch.setattr("bigas.okr.revenue.requests.get", fake_get)
    out = fetch_stripe_metrics()
    assert out["status"] == "ok"
    assert counts["customers"] == _STRIPE_MAX_PAGES
    assert out["data"]["customer_count"] == _STRIPE_MAX_PAGES
    assert "customer count capped" in (out.get("note") or "")


def test_sek_and_generic_revenue_use_accounted_not_stripe():
    block = {
        "store": {"status": "ok", "data": {"paying_customers": 3, "paid_orders": 4}},
        "stripe": {
            "status": "ok",
            "data": {"customer_count": 9, "mrr": 20, "mtd_payments": 123, "currency": "USD"},
        },
        "accounted": {"status": "ok", "data": {"mtd_revenue": 456, "currency": "SEK"}},
    }
    krs = [
        {
            "id": "kr-sek",
            "title": "Increase net revenue",
            "metric": "net revenue",
            "unit": "SEK",
            "measurable": True,
            "source": "",
        },
        {
            "id": "kr-rev",
            "title": "Increase revenue",
            "metric": "revenue",
            "unit": "",
            "measurable": True,
            "source": "unknown",
        },
        {
            "id": "kr-pay",
            "title": "Stripe payments",
            "metric": "payments",
            "measurable": True,
            "source": "",
        },
        {
            "id": "kr-explicit",
            "title": "Stripe revenue",
            "metric": "revenue",
            "measurable": True,
            "source": "stripe",
        },
        {
            "id": "kr-ga4",
            "title": "Increase sessions",
            "metric": "revenue",
            "measurable": True,
            "source": "ga4",
        },
        {
            "id": "kr-manual",
            "title": "Manual revenue",
            "metric": "revenue",
            "measurable": True,
            "source": "manual",
        },
        {
            "id": "kr-mrr",
            "title": "MRR",
            "metric": "mrr",
            "measurable": True,
            "source": "revenue",
        },
    ]
    updates = {item["id"]: item for item in heuristic_revenue_currents(krs, block)}
    assert updates["kr-sek"]["source"] == "accounted"
    assert updates["kr-sek"]["current"] == 456
    assert updates["kr-rev"]["source"] == "accounted"
    assert updates["kr-rev"]["current"] == 456
    assert updates["kr-pay"]["source"] == "stripe"
    assert updates["kr-pay"]["current"] == 123
    assert updates["kr-explicit"]["source"] == "stripe"
    assert updates["kr-explicit"]["current"] == 123
    assert "kr-ga4" not in updates
    assert "kr-manual" not in updates
    assert updates["kr-mrr"]["source"] == "stripe"
    assert updates["kr-mrr"]["current"] == 20


def test_ga4_current_is_not_replaced_by_revenue():
    from bigas.okr.plan import heuristic_okr_currents

    krs = [
        {
            "id": "kr-sess",
            "metric": "website sessions",
            "title": "Increase revenue from sessions",
            "source": "ga4",
            "measurable": True,
        }
    ]
    evidence = {
        "ga4": "Traffic: sessions 80 (prev 43), users 20 (prev 5), pageviews 120 (prev 27).\n",
        "revenue_json": json.dumps(
            {
                "stripe": {"status": "ok", "data": {"mtd_payments": 999, "customer_count": 1, "mrr": 1}},
                "accounted": {"status": "ok", "data": {"mtd_revenue": 50}},
            }
        ),
    }
    updates = {item["id"]: item for item in heuristic_okr_currents(krs, evidence)}
    assert updates["kr-sess"]["current"] == 80
    assert updates["kr-sess"]["source"] == "ga4"


def test_infer_kr_source_splits_store_stripe_and_accounted():
    from bigas.okr.loop import GoalSnapshot, _infer_kr_source

    block = {
        "store": {
            "status": "ok",
            "data": {"paying_customers": 17, "paid_orders": 19},
            "fetched_at": "2026-01-02T00:00:00Z",
        },
        "stripe": {
            "status": "ok",
            "data": {"customer_count": 23, "mrr": 41.0, "mtd_payments": 53.0, "currency": "USD"},
            "fetched_at": "2026-01-02T00:00:00Z",
        },
        "accounted": {
            "status": "ok",
            "data": {
                "mtd_revenue": 640.0,
                "currency": "SEK",
                "company": "Green Promo Wear",
                "month": "2026-01",
            },
            "fetched_at": "2026-01-02T00:00:00Z",
        },
    }
    text = format_revenue_evidence(block)
    combined = GoalSnapshot(
        kind="objective",
        phase="research",
        key="GPWW-1",
        title="t",
        evidence={"revenue": text, "revenue_json": json.dumps(block)},
    )
    assert _infer_kr_source({"baseline": 17}, combined) == "store"
    assert _infer_kr_source({"baseline": 23}, combined) == "stripe"
    assert _infer_kr_source({"baseline": 41}, combined) == "stripe"
    assert _infer_kr_source({"baseline": 640}, combined) == "accounted"

    lined = GoalSnapshot(
        kind="objective",
        phase="research",
        key="GPWW-1",
        title="t",
        evidence={
            "store": "Store: paying_customers=17 paid_orders=19.",
            "stripe": "Stripe: customers=23 mrr=41.0 USD mtd_payments=53.0.",
            "accounted": "Accounted (Green Promo Wear): mtd_revenue=640.0 SEK.",
            "revenue": text,
            "revenue_json": json.dumps(block),
        },
    )
    assert _infer_kr_source({"baseline": 17}, lined) == "store"
    assert _infer_kr_source({"baseline": 23}, lined) == "stripe"
    assert _infer_kr_source({"baseline": 640}, lined) == "accounted"


def test_infer_kr_source_splits_board_and_jira():
    from bigas.okr.loop import GoalSnapshot, _infer_kr_source

    board = GoalSnapshot(
        kind="objective",
        phase="research",
        key="BIG-1",
        title="t",
        evidence={"board_tickets": "- BIG-9 [Task/Done]: Ship board source (count 3)"},
    )
    jira = GoalSnapshot(
        kind="objective",
        phase="research",
        key="BIG-1",
        title="t",
        evidence={"jira": "Open Jira issues: 3 in To Do"},
    )
    assert _infer_kr_source({"baseline": 3}, board) == "board"
    assert _infer_kr_source({"baseline": 3}, jira) == "jira"
    assert _infer_kr_source({"source": "board"}, board) == "board"


def test_gather_okr_evidence_exposes_each_revenue_source(monkeypatch):
    from bigas.okr.context import gather_okr_evidence

    block = {
        "store": {
            "status": "ok",
            "data": {"paying_customers": 17, "paid_orders": 19},
            "fetched_at": "2026-01-02T00:00:00Z",
        },
        "stripe": {"status": "unconfigured", "note": "STRIPE_API_KEY is not set"},
        "accounted": {"status": "unconfigured", "note": "ACCOUNTED_CFO_COMPANIES is not set"},
    }
    monkeypatch.setattr("bigas.okr.revenue.gather_revenue_evidence", lambda **_k: block)
    monkeypatch.setattr("bigas.okr.context.fetch_ga4_snapshot", lambda _key: "sessions 1")
    monkeypatch.setattr("bigas.okr.context.fetch_site_snapshot", lambda _urls: "site")
    monkeypatch.setattr("bigas.okr.context.fetch_repo_snapshot", lambda *_a, **_k: "repo")
    monkeypatch.setattr("bigas.okr.context.fetch_board_snapshot", lambda _ticket: "board")
    monkeypatch.setattr(
        "bigas.resources.product.jira_automation.web_research.fetch_web_snippets",
        lambda _query: "web",
    )
    evidence = gather_okr_evidence({"project_key": "GPWW", "title": "Win", "description": ""})
    assert "paying_customers=17" in evidence["store"]
    assert evidence["stripe"].lower().startswith("stripe:")
    assert evidence["accounted"].lower().startswith("accounted")
    assert "17" in evidence["revenue_json"]
    assert "revenue_struct" not in evidence
