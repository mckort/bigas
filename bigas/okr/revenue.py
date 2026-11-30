"""Optional revenue sources for OKR evidence (store, Stripe, Accounted)."""

from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urljoin

import requests

logger = logging.getLogger(__name__)

_UA = "bigas-okr-revenue/1.0"
_DEFAULT_STORE_METRICS_PATH = "internal/okr-metrics"
_PAID_ORDER_STATUSES = frozenset(
    {
        "PAID",
        "COMMITTED",
        "FULFILLED",
        "SHIPPED",
        "DELIVERED",
        "COMPLETE",
        "COMPLETED",
    }
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _result(
    *,
    status: str,
    data: Optional[Dict[str, Any]] = None,
    note: Optional[str] = None,
    fetched_at: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "status": status,
        "data": data or {},
        "note": note,
        "fetched_at": fetched_at or _utc_now_iso(),
    }


def _store_metrics_url() -> tuple[Optional[str], Optional[str]]:
    explicit = (os.environ.get("GPW_STORE_OKR_METRICS_URL") or "").strip()
    if explicit:
        return explicit, None
    base = (os.environ.get("GPW_STORE_API_URL") or "").strip().rstrip("/")
    key = (os.environ.get("GPW_STORE_API_KEY") or "").strip()
    if not base or not key:
        return None, "GPW_STORE_OKR_METRICS_URL or GPW_STORE_API_URL + GPW_STORE_API_KEY are not set"
    path = (os.environ.get("GPW_STORE_OKR_METRICS_PATH") or _DEFAULT_STORE_METRICS_PATH).strip().lstrip("/")
    return urljoin(f"{base}/", path), None


def _customer_key(order: Dict[str, Any]) -> Optional[str]:
    for field in (
        "customer_id",
        "customer_email",
        "owner_email",
        "payer_email",
        "owner_id",
        "payer_id",
    ):
        value = order.get(field)
        if value is not None and str(value).strip():
            return str(value).strip().lower()
    return None


def _order_is_paid(order: Dict[str, Any]) -> bool:
    if order.get("paid") is True or order.get("is_paid") is True:
        return True
    status = str(order.get("status") or "").strip().upper()
    if status in _PAID_ORDER_STATUSES:
        return True
    if "paid" in status or "commit" in status:
        return True
    return False


def _metrics_from_orders(orders: List[Any]) -> Dict[str, Any]:
    paid_orders = 0
    customers: Set[str] = set()
    for raw in orders:
        if not isinstance(raw, dict):
            continue
        if not _order_is_paid(raw):
            continue
        paid_orders += 1
        key = _customer_key(raw)
        if key:
            customers.add(key)
    return {
        "paying_customers": len(customers),
        "paid_orders": paid_orders,
    }


def fetch_store_metrics() -> Dict[str, Any]:
    """GPW store paying customers and paid order counts (optional REST metrics endpoint)."""
    url, note = _store_metrics_url()
    if not url:
        return _result(status="unconfigured", note=note or "Store metrics URL is not configured")
    key = (os.environ.get("GPW_STORE_API_KEY") or "").strip()
    headers = {"User-Agent": _UA, "Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        resp = requests.get(url, headers=headers, timeout=20)
        if resp.status_code >= 400:
            return _result(
                status="error",
                note=f"Store metrics HTTP {resp.status_code}: {resp.text[:200]}",
            )
        payload = resp.json()
        if not isinstance(payload, dict):
            return _result(status="error", note="Store metrics response was not a JSON object")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        paying = data.get("paying_customers")
        paid_orders = data.get("paid_orders")
        if paying is None or paid_orders is None:
            orders = data.get("orders") or payload.get("orders") or payload.get("result")
            if isinstance(orders, list):
                derived = _metrics_from_orders(orders)
                paying = derived["paying_customers"]
                paid_orders = derived["paid_orders"]
        if paying is None and paid_orders is None:
            return _result(
                status="error",
                note="Store metrics JSON missing paying_customers/paid_orders (or orders list)",
            )
        return _result(
            status="ok",
            data={
                "paying_customers": int(paying or 0),
                "paid_orders": int(paid_orders or 0),
            },
        )
    except Exception as exc:
        logger.warning("Store metrics fetch failed: %s", exc)
        return _result(status="error", note=str(exc))


def _stripe_request(path: str, *, params: Optional[Dict[str, Any]] = None) -> Any:
    key = (os.environ.get("STRIPE_API_KEY") or "").strip()
    if not key:
        raise ValueError("STRIPE_API_KEY missing")
    resp = requests.get(
        f"https://api.stripe.com/v1/{path.lstrip('/')}",
        auth=(key, ""),
        params=params or {},
        headers={"User-Agent": _UA},
        timeout=25,
    )
    if resp.status_code >= 400:
        raise ValueError(f"Stripe HTTP {resp.status_code}: {resp.text[:240]}")
    return resp.json()


def fetch_stripe_metrics() -> Dict[str, Any]:
    """Stripe customer count, active MRR (cents), and month-to-date charge volume (major units)."""
    if not (os.environ.get("STRIPE_API_KEY") or "").strip():
        return _result(status="unconfigured", note="STRIPE_API_KEY is not set")
    try:
        month_start = date.today().replace(day=1)
        month_start_ts = int(datetime.combine(month_start, datetime.min.time(), tzinfo=timezone.utc).timestamp())

        customer_count = 0
        starting_after: Optional[str] = None
        while True:
            params: Dict[str, Any] = {"limit": 100}
            if starting_after:
                params["starting_after"] = starting_after
            page = _stripe_request("customers", params=params)
            rows = page.get("data") if isinstance(page, dict) else []
            if not isinstance(rows, list):
                break
            customer_count += len(rows)
            if not page.get("has_more") or not rows:
                break
            starting_after = str(rows[-1].get("id") or "")
            if not starting_after:
                break
            if customer_count >= 10_000:
                break

        mrr_cents = 0
        starting_after = None
        while True:
            params = {"limit": 100, "status": "active"}
            if starting_after:
                params["starting_after"] = starting_after
            page = _stripe_request("subscriptions", params=params)
            rows = page.get("data") if isinstance(page, dict) else []
            if not isinstance(rows, list):
                break
            for sub in rows:
                if not isinstance(sub, dict):
                    continue
                for item in sub.get("items", {}).get("data", []) or []:
                    price = (item.get("price") or {}) if isinstance(item, dict) else {}
                    unit = price.get("unit_amount")
                    qty = item.get("quantity") or 1
                    try:
                        mrr_cents += int(unit) * int(qty)
                    except (TypeError, ValueError):
                        continue
            if not page.get("has_more") or not rows:
                break
            starting_after = str(rows[-1].get("id") or "")
            if not starting_after:
                break

        mtd_cents = 0
        starting_after = None
        while True:
            params = {
                "limit": 100,
                "created[gte]": month_start_ts,
            }
            if starting_after:
                params["starting_after"] = starting_after
            page = _stripe_request("charges", params=params)
            rows = page.get("data") if isinstance(page, dict) else []
            if not isinstance(rows, list):
                break
            for charge in rows:
                if not isinstance(charge, dict) or not charge.get("paid"):
                    continue
                try:
                    mtd_cents += int(charge.get("amount") or 0)
                except (TypeError, ValueError):
                    continue
            if not page.get("has_more") or not rows:
                break
            starting_after = str(rows[-1].get("id") or "")
            if not starting_after:
                break

        return _result(
            status="ok",
            data={
                "customer_count": customer_count,
                "mrr": round(mrr_cents / 100.0, 2),
                "mtd_payments": round(mtd_cents / 100.0, 2),
                "currency": "USD",
            },
        )
    except Exception as exc:
        logger.warning("Stripe metrics fetch failed: %s", exc)
        return _result(status="error", note=str(exc))


def _accounted_company_for_project(project_key: str) -> Optional[str]:
    from bigas.portfolio import brand_name
    from bigas.resources.cto.usage.accounted_books import parse_cfo_companies

    brand = brand_name(project_key or "")
    companies = parse_cfo_companies(os.environ.get("ACCOUNTED_CFO_COMPANIES") or "")
    if not companies:
        return None
    brand_l = brand.lower()
    for label, _cid in companies:
        if label.lower() == brand_l or brand_l in label.lower() or label.lower() in brand_l:
            return label
    return companies[0][0] if len(companies) == 1 else None


def fetch_accounted_metrics(*, project_key: str = "") -> Dict[str, Any]:
    """Month-to-date net revenue from Accounted books (reuses cockpit money helpers)."""
    from bigas.cockpit_money import _books

    companies_raw = os.environ.get("ACCOUNTED_CFO_COMPANIES") or ""
    key = (os.environ.get("ACCOUNTED_API_KEY") or "").strip()
    if not companies_raw.strip():
        return _result(status="unconfigured", note="ACCOUNTED_CFO_COMPANIES is not set")
    if not key:
        return _result(status="unconfigured", note="ACCOUNTED_API_KEY is not set")
    try:
        snapshot = _books(date.today())
        if not snapshot.get("configured"):
            return _result(status="unconfigured", note="Accounted books are not configured")
        wanted = _accounted_company_for_project(project_key)
        companies = snapshot.get("companies") or []
        row = None
        for item in companies:
            if not isinstance(item, dict):
                continue
            if wanted and item.get("label") == wanted:
                row = item
                break
        if row is None and companies:
            row = companies[0] if isinstance(companies[0], dict) else None
        if row is None:
            return _result(status="error", note="Accounted returned no company rows")
        if row.get("error"):
            return _result(status="error", note=str(row.get("error")))
        revenue = row.get("revenue")
        if revenue is None:
            return _result(status="error", note="Accounted books missing net revenue for the month")
        return _result(
            status="ok",
            data={
                "mtd_revenue": float(revenue),
                "currency": "SEK",
                "company": row.get("label") or wanted or "",
                "month": row.get("month") or "",
            },
        )
    except Exception as exc:
        logger.warning("Accounted metrics fetch failed: %s", exc)
        return _result(status="error", note=str(exc))


def gather_revenue_evidence(*, project_key: str = "") -> Dict[str, Any]:
    """Structured metrics for store, Stripe, and Accounted. Never raises."""
    return {
        "store": fetch_store_metrics(),
        "stripe": fetch_stripe_metrics(),
        "accounted": fetch_accounted_metrics(project_key=project_key),
    }


def format_revenue_evidence(block: Dict[str, Any]) -> str:
    lines = ["Revenue sources (optional — do not invent numbers missing here)."]
    for name in ("store", "stripe", "accounted"):
        item = block.get(name) if isinstance(block, dict) else {}
        if not isinstance(item, dict):
            lines.append(f"{name}: unavailable (invalid payload).")
            continue
        status = str(item.get("status") or "unknown")
        note = str(item.get("note") or "").strip()
        fetched = str(item.get("fetched_at") or "").strip()
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        if status == "ok":
            if name == "store":
                lines.append(
                    f"Store: paying_customers={data.get('paying_customers')} "
                    f"paid_orders={data.get('paid_orders')} (updated {fetched})."
                )
            elif name == "stripe":
                lines.append(
                    f"Stripe: customers={data.get('customer_count')} "
                    f"mrr={data.get('mrr')} {data.get('currency', 'USD')} "
                    f"mtd_payments={data.get('mtd_payments')} (updated {fetched})."
                )
            else:
                lines.append(
                    f"Accounted ({data.get('company') or 'books'}): "
                    f"mtd_revenue={data.get('mtd_revenue')} {data.get('currency', 'SEK')} "
                    f"month={data.get('month')} (updated {fetched})."
                )
        elif status == "unconfigured":
            lines.append(f"{name}: not configured ({note or 'credentials missing'}).")
        else:
            lines.append(f"{name}: error ({note or 'fetch failed'}).")
    return "\n".join(lines)


def revenue_evidence_json(block: Dict[str, Any]) -> str:
    return json.dumps(block, ensure_ascii=False)
