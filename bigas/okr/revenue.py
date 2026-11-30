"""Optional revenue sources for OKR evidence (store, Stripe, Accounted)."""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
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
# Letters-only forms that must not count as paid, including NOT_PAID and UNPAID.
_NEGATIVE_PAID_MARKERS = (
    "UNPAID",
    "NOTPAID",
    "NONPAID",
    "UNCOMMITTED",
    "NOTCOMMITTED",
    "NONCOMMITTED",
)
# PAID / COMMIT as their own token. Separators are not letters, so NOT_PAID is
# rejected by the markers above before this pattern runs.
_PAID_WORD_RE = re.compile(r"(?:^|[^A-Z])(?:PAID|COMMITTED|COMMIT)(?:[^A-Z]|$)")

# List endpoints have no total. Cap pages so evidence cannot walk a full history.
_STRIPE_PAGE_SIZE = 100
_STRIPE_MAX_PAGES = 5
_SOURCE_NAMES = ("store", "stripe", "accounted")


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


def _is_gpw_store_project(project_key: str) -> bool:
    return (project_key or "").strip().upper().startswith("GPW")


def _order_is_paid(order: Dict[str, Any]) -> bool:
    if order.get("paid") is True or order.get("is_paid") is True:
        return True
    status = str(order.get("status") or "").strip().upper()
    if not status:
        return False
    if status in _PAID_ORDER_STATUSES:
        return True
    compact = re.sub(r"[^A-Z]", "", status)
    if any(marker in compact for marker in _NEGATIVE_PAID_MARKERS):
        return False
    return _PAID_WORD_RE.search(status) is not None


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


def fetch_store_metrics(*, project_key: str = "") -> Dict[str, Any]:
    """GPW store paying customers and paid order counts (optional REST metrics endpoint).

    ``GPW_STORE_*`` is the Green Promo Wear store. Other projects do not query it.
    """
    if not _is_gpw_store_project(project_key):
        return _result(
            status="unconfigured",
            note="Store metrics are only collected for GPW projects",
        )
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


def _stripe_collect(path: str, params: Dict[str, Any]) -> Tuple[List[Any], bool]:
    """Return (rows, truncated). Stops after ``_STRIPE_MAX_PAGES`` when more exist."""
    collected: List[Any] = []
    starting_after: Optional[str] = None
    for _page in range(_STRIPE_MAX_PAGES):
        query = dict(params)
        query["limit"] = _STRIPE_PAGE_SIZE
        if starting_after:
            query["starting_after"] = starting_after
        page = _stripe_request(path, params=query)
        rows = page.get("data") if isinstance(page, dict) else []
        if not isinstance(rows, list) or not rows:
            return collected, False
        collected.extend(row for row in rows if isinstance(row, dict))
        if not page.get("has_more"):
            return collected, False
        starting_after = str(rows[-1].get("id") or "") if isinstance(rows[-1], dict) else ""
        if not starting_after:
            return collected, False
    return collected, True


def _stripe_customer_count() -> Tuple[int, bool]:
    """Customer total from Stripe search, or a capped list when search is unavailable."""
    try:
        page = _stripe_request(
            "customers/search",
            params={"query": "created>0", "limit": 1},
        )
        if isinstance(page, dict) and page.get("total_count") is not None:
            return int(page.get("total_count") or 0), False
    except Exception as exc:
        logger.info("Stripe customer search unavailable, using a capped list: %s", exc)
    rows, truncated = _stripe_collect("customers", {})
    return len(rows), truncated


def _monthly_recurring_cents(unit_amount: int, quantity: int, recurring: Dict[str, Any]) -> Optional[int]:
    """Normalize a recurring price to monthly cents. One-time prices are not MRR."""
    interval = str(recurring.get("interval") or "").strip().lower()
    try:
        interval_count = int(recurring.get("interval_count") or 1)
    except (TypeError, ValueError):
        return None
    if interval_count <= 0 or not interval:
        return None
    amount = unit_amount * quantity
    if interval == "month":
        return int(round(amount / interval_count))
    if interval == "year":
        return int(round(amount / (12 * interval_count)))
    if interval == "week":
        return int(round(amount * 52 / 12 / interval_count))
    if interval == "day":
        return int(round(amount * 365 / 12 / interval_count))
    return None


def _primary_currency(buckets: List[Dict[str, int]]) -> Tuple[str, List[str]]:
    combined: Dict[str, int] = {}
    for bucket in buckets:
        for currency, total in bucket.items():
            combined[currency] = combined.get(currency, 0) + total
    if not combined:
        return "", []
    currency = max(combined.items(), key=lambda item: (item[1], item[0]))[0]
    excluded = sorted(code for code in combined if code != currency)
    return currency, excluded


def fetch_stripe_metrics() -> Dict[str, Any]:
    """Stripe customer count, active MRR, and month-to-date net charge volume.

    Customer count uses the search total. Subscription and charge lists are
    capped. MRR follows ``price.recurring.interval``. Full refunds are excluded
    and partial refunds are netted. Amounts are not mixed across currencies.
    """
    if not (os.environ.get("STRIPE_API_KEY") or "").strip():
        return _result(status="unconfigured", note="STRIPE_API_KEY is not set")
    try:
        month_start = date.today().replace(day=1)
        month_start_ts = int(datetime.combine(month_start, datetime.min.time(), tzinfo=timezone.utc).timestamp())
        customer_count, customers_truncated = _stripe_customer_count()

        subs, subs_truncated = _stripe_collect("subscriptions", {"status": "active"})
        mrr_by_currency: Dict[str, int] = {}
        for sub in subs:
            items = sub.get("items") if isinstance(sub.get("items"), dict) else {}
            for item in items.get("data") or []:
                if not isinstance(item, dict):
                    continue
                raw_price = item.get("price")
                price = raw_price if isinstance(raw_price, dict) else {}
                raw_recurring = price.get("recurring")
                recurring = raw_recurring if isinstance(raw_recurring, dict) else None
                currency = str(price.get("currency") or "").strip().upper()
                unit_amount = price.get("unit_amount")
                if not currency or recurring is None or unit_amount is None:
                    continue
                try:
                    monthly = _monthly_recurring_cents(
                        int(unit_amount),
                        int(item.get("quantity") or 1),
                        recurring,
                    )
                except (TypeError, ValueError):
                    continue
                if monthly is None:
                    continue
                mrr_by_currency[currency] = mrr_by_currency.get(currency, 0) + monthly

        charges, charges_truncated = _stripe_collect("charges", {"created[gte]": month_start_ts})
        mtd_by_currency: Dict[str, int] = {}
        for charge in charges:
            if not charge.get("paid") or charge.get("refunded"):
                continue
            currency = str(charge.get("currency") or "").strip().upper()
            if not currency:
                continue
            try:
                amount = int(charge.get("amount") or 0)
                refunded_amount = int(charge.get("amount_refunded") or 0)
            except (TypeError, ValueError):
                continue
            net = amount - max(refunded_amount, 0)
            if net <= 0:
                continue
            mtd_by_currency[currency] = mtd_by_currency.get(currency, 0) + net

        currency, excluded = _primary_currency([mrr_by_currency, mtd_by_currency])
        notes: List[str] = []
        if customers_truncated:
            notes.append(f"customer count capped at {_STRIPE_MAX_PAGES} pages")
        if subs_truncated:
            notes.append(f"MRR capped at {_STRIPE_MAX_PAGES} pages")
        if charges_truncated:
            notes.append(f"month-to-date payments capped at {_STRIPE_MAX_PAGES} pages")
        if excluded:
            notes.append("excluded other currencies: " + ", ".join(excluded))
        data: Dict[str, Any] = {
            "customer_count": customer_count,
            "mrr": round(mrr_by_currency.get(currency, 0) / 100.0, 2),
            "mtd_payments": round(mtd_by_currency.get(currency, 0) / 100.0, 2),
        }
        if currency:
            data["currency"] = currency
        return _result(status="ok", data=data, note="; ".join(notes) or None)
    except Exception as exc:
        logger.warning("Stripe metrics fetch failed: %s", exc)
        return _result(status="error", note=str(exc))


def _accounted_company_for_project(project_key: str) -> Optional[str]:
    from bigas.portfolio import brand_name
    from bigas.resources.cto.usage.accounted_books import parse_cfo_companies

    companies = parse_cfo_companies(os.environ.get("ACCOUNTED_CFO_COMPANIES") or "")
    if not companies:
        return None
    brand_l = (brand_name(project_key or "") or "").strip().lower()
    # "" in label is always true, so a blank brand would return the first company.
    # "Unknown brand" is what brand_name() returns when the project key is empty.
    if brand_l and brand_l != "unknown brand":
        for label, _cid in companies:
            label_l = label.lower()
            if label_l == brand_l or brand_l in label_l or label_l in brand_l:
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
        if wanted:
            for item in companies:
                if isinstance(item, dict) and item.get("label") == wanted:
                    row = item
                    break
        if row is None:
            if not wanted:
                return _result(
                    status="error",
                    note="No Accounted company matched this project",
                )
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
        "store": fetch_store_metrics(project_key=project_key),
        "stripe": fetch_stripe_metrics(),
        "accounted": fetch_accounted_metrics(project_key=project_key),
    }


def _format_source_line(name: str, item: Any) -> str:
    if not isinstance(item, dict):
        return f"{name}: unavailable (invalid payload)."
    status = str(item.get("status") or "unknown")
    note = str(item.get("note") or "").strip()
    fetched = str(item.get("fetched_at") or "").strip()
    raw_data = item.get("data")
    data = raw_data if isinstance(raw_data, dict) else {}
    note_suffix = f"; {note}" if note else ""
    if status == "ok":
        if name == "store":
            return (
                f"Store: paying_customers={data.get('paying_customers')} "
                f"paid_orders={data.get('paid_orders')} (updated {fetched}{note_suffix})."
            )
        if name == "stripe":
            return (
                f"Stripe: customers={data.get('customer_count')} "
                f"mrr={data.get('mrr')} {data.get('currency') or 'USD'} "
                f"mtd_payments={data.get('mtd_payments')} (updated {fetched}{note_suffix})."
            )
        return (
            f"Accounted ({data.get('company') or 'books'}): "
            f"mtd_revenue={data.get('mtd_revenue')} {data.get('currency') or 'SEK'} "
            f"month={data.get('month')} (updated {fetched}{note_suffix})."
        )
    if status == "unconfigured":
        return f"{name}: not configured ({note or 'credentials missing'})."
    return f"{name}: error ({note or 'fetch failed'})."


def format_revenue_evidence(block: Dict[str, Any]) -> str:
    lines = ["Revenue sources (optional — do not invent numbers missing here)."]
    for name in _SOURCE_NAMES:
        item = block.get(name) if isinstance(block, dict) else {}
        lines.append(_format_source_line(name, item))
    return "\n".join(lines)


def revenue_source_lines(block: Dict[str, Any]) -> Dict[str, str]:
    """One evidence line per source so KR inference can tell the numbers apart."""
    if not isinstance(block, dict):
        return {name: _format_source_line(name, None) for name in _SOURCE_NAMES}
    return {name: _format_source_line(name, block.get(name)) for name in _SOURCE_NAMES}


def revenue_evidence_json(block: Dict[str, Any]) -> str:
    return json.dumps(block, ensure_ascii=False)
