"""Money tiles for the cockpit: month-to-date books per company and AI spend.

Slow sources (Accounted, usage providers such as BigQuery billing), so the
cockpit loads this separately from ``/api/cockpit`` and the result is cached
for ``CACHE_SECONDS`` (daily). Cards shipped / releases stay on the live week
stats. Each source fails on its own; the tile shows the error.

The process keeps an L1 memory cache. Production also persists the snapshot in
Firestore (``bigas_cockpit_money/latest``) so a Cloud Run cold start can serve
the last fetch without hitting Accounted or usage providers again. Local /
test mode uses an in-memory store. ``?refresh=1`` bypasses both layers.

Books need ``ACCOUNTED_API_KEY`` and ``ACCOUNTED_CFO_COMPANIES`` (one
``Label:company-uuid`` per line). AI spend uses ``BIGAS_USAGE_PROVIDERS``.
"""
from __future__ import annotations

import copy
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

CACHE_SECONDS = 24 * 60 * 60
_DOC_ID = "latest"
_cache: Dict[str, Any] = {"at": 0.0, "value": None}
_lock = threading.Lock()
_store = None
_store_lock = threading.Lock()


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


_PROVIDER_LABELS = {
    "cursor": "Cursor",
    "llm_logs": "LLM logs",
    "tavily": "Tavily",
    "gcp_billing": "Google Cloud",
}
def _app_labels() -> Dict[str, str]:
    from bigas.portfolio import brand_name, usage_app_to_project

    labels: Dict[str, str] = {"bigas": "Bigas"}
    for app_id, project_key in usage_app_to_project().items():
        labels[app_id] = brand_name(project_key)
    return labels


def _project_labels() -> Dict[str, str]:
    from bigas.portfolio import brand_name, known_project_keys, usage_shared_vm_board_key

    labels: Dict[str, str] = {}
    shared = usage_shared_vm_board_key()
    labels[shared] = "Shared VM (multi-site)"
    for key in known_project_keys():
        labels[key] = brand_name(key)
    return labels
_TIER_LABELS = {
    "judgment": "Pro",
    "helper": "Flash",
}
_FEATURE_LABELS = {
    "cto_pr_review": "PR review",
    "cto_autofix": "Autofix",
    "cto_implement": "Implement",
    "jira_research": "Research",
    "jira_design": "Design",
    "llm.living_analysis": "Living analysis",
    "llm.analysis": "Company analysis",
}
_AREA_LABELS = {
    "Engineering (PR + autofix)": "Engineering (PR + autofix)",
    "Product analysis": "Product analysis",
    "Search (Tavily)": "Search (Tavily)",
    "Ops / chat / other": "Ops / chat / other",
}
_FEATURE_BUCKET_RULES = (
    ("Engineering (PR + autofix)", ("cto_pr_review", "cto_autofix")),
    ("Product analysis", ("llm.living_analysis", "llm.analysis")),
)
_TAVILY_BUCKET = "Search (Tavily)"
_OTHER_BUCKET = "Ops / chat / other"
_FEATURE_LIMIT = 12
# Named feature series per day before the rest roll into "other".
# SpendCharts.jsx uses the same cap (STACKED_SERIES_LIMIT).
_SERIES_FEATURE_LIMIT = 6


def _feature_area(feature: str) -> str:
    name = str(feature or "").strip()
    for label, members in _FEATURE_BUCKET_RULES:
        if name in members:
            return label
    if name.startswith("tavily"):
        return _TAVILY_BUCKET
    return _OTHER_BUCKET


def _event_day(event: Dict[str, Any]) -> Optional[str]:
    raw = str(event.get("started_at") or "").strip()
    if not raw:
        return None
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw[:10] if len(raw) >= 10 and raw[4:5] == "-" else None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).date().isoformat()


def _label(name: str, known: Dict[str, str]) -> str:
    key = str(name or "").strip()
    if key in known:
        return known[key]
    text = key.replace(".", " · ").replace("_", " ")
    return text[:1].upper() + text[1:] if text else "Other"


def _rows(mapping: Any, *, known: Dict[str, str], calls: Optional[Dict[str, int]] = None, limit: Optional[int] = None):
    rows = []
    if not isinstance(mapping, dict):
        return rows, None
    for name, value in mapping.items():
        amount = _num(value)
        if amount is None or abs(amount) < 0.005:
            continue
        row: Dict[str, Any] = {"name": str(name), "label": _label(str(name), known), "amount": amount}
        if calls is not None and calls.get(str(name)):
            row["calls"] = calls[str(name)]
        rows.append(row)
    rows.sort(key=lambda row: -abs(row["amount"]))
    more = None
    if limit is not None and len(rows) > limit:
        rest = rows[limit:]
        rows = rows[:limit]
        more = {"count": len(rest), "amount": round(sum(item["amount"] for item in rest), 2)}
    return rows, more


def _event_cost(event: Dict[str, Any]) -> Optional[float]:
    if event.get("est_cost_usd") is None:
        return None
    try:
        return float(event["est_cost_usd"])
    except (TypeError, ValueError):
        return None


def _is_invoice(event: Dict[str, Any]) -> bool:
    meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
    if str(meta.get("cost_kind") or "").strip() == "invoice":
        return True
    return event.get("cost_estimate") is False


def _board_project(event: Dict[str, Any], *, repos, gcp_projects) -> str:
    from bigas.providers.usage.base import UsageEvent
    from bigas.resources.cto.usage.project_attribution import board_project_for_event

    meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
    try:
        ev = UsageEvent(
            provider=str(event.get("provider") or "other"),
            source_id=str(event.get("source_id") or "cockpit"),
            started_at=str(event.get("started_at") or ""),
            feature=str(event.get("feature") or "other"),
            est_cost_usd=_event_cost(event),
            cost_estimate=not _is_invoice(event),
            meta=meta,
        )
    except TypeError:
        return "BIG"
    return board_project_for_event(ev, repos=repos, gcp_projects=gcp_projects)


def _sum_events(events: list, *, invoice: bool) -> Dict[str, Dict[str, float]]:
    from bigas.resources.cto.usage.project_attribution import (
        gcp_project_to_board_map,
        repo_to_board_map,
    )

    by_provider: Dict[str, float] = {}
    by_feature: Dict[str, float] = {}
    by_app: Dict[str, float] = {}
    by_tier: Dict[str, float] = {}
    by_project: Dict[str, float] = {}
    by_area: Dict[str, float] = {}
    repos = repo_to_board_map()
    gcp_projects = gcp_project_to_board_map()
    for event in events:
        if not isinstance(event, dict) or _is_invoice(event) != invoice:
            continue
        cost = _event_cost(event)
        if cost is None:
            continue
        provider = str(event.get("provider") or "other")
        feature = str(event.get("feature") or "other")
        meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
        app = str(meta.get("app") or "").strip() or "bigas"
        project = _board_project(event, repos=repos, gcp_projects=gcp_projects)
        area = _feature_area(feature)
        by_provider[provider] = by_provider.get(provider, 0.0) + cost
        by_feature[feature] = by_feature.get(feature, 0.0) + cost
        by_app[app] = by_app.get(app, 0.0) + cost
        by_project[project] = by_project.get(project, 0.0) + cost
        by_area[area] = by_area.get(area, 0.0) + cost
        tier = str(meta.get("model_tier") or "").strip()
        if tier:
            by_tier[tier] = by_tier.get(tier, 0.0) + cost
    return {
        "providers": by_provider,
        "features": by_feature,
        "apps": by_app,
        "tiers": by_tier,
        "projects": by_project,
        "areas": by_area,
    }


def _daily_series(events: list) -> Dict[str, Any]:
    """Compact day buckets for the spend dashboard (list-price vs invoice)."""
    from bigas.resources.cto.usage.project_attribution import (
        gcp_project_to_board_map,
        repo_to_board_map,
    )

    repos = repo_to_board_map()
    gcp_projects = gcp_project_to_board_map()
    days: Dict[str, Dict[str, Any]] = {}
    feature_totals: Dict[str, float] = {}

    for event in events:
        if not isinstance(event, dict):
            continue
        cost = _event_cost(event)
        if cost is None or abs(cost) < 0.0005:
            continue
        day = _event_day(event)
        if not day:
            continue
        bucket = days.setdefault(
            day,
            {
                "date": day,
                "list_price": 0.0,
                "invoice": 0.0,
                "by_project": {},
                "by_area": {},
                "by_feature": {},
                "by_app": {},
                "invoice_by_project": {},
            },
        )
        feature = str(event.get("feature") or "other")
        meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
        app = str(meta.get("app") or "").strip() or "bigas"
        project = _board_project(event, repos=repos, gcp_projects=gcp_projects)
        area = _feature_area(feature)
        if _is_invoice(event):
            bucket["invoice"] = float(bucket["invoice"]) + cost
            inv_projects = bucket["invoice_by_project"]
            inv_projects[project] = float(inv_projects.get(project) or 0) + cost
            continue
        bucket["list_price"] = float(bucket["list_price"]) + cost
        by_project = bucket["by_project"]
        by_area = bucket["by_area"]
        by_feature = bucket["by_feature"]
        by_app = bucket["by_app"]
        by_project[project] = float(by_project.get(project) or 0) + cost
        by_area[area] = float(by_area.get(area) or 0) + cost
        by_feature[feature] = float(by_feature.get(feature) or 0) + cost
        by_app[app] = float(by_app.get(app) or 0) + cost
        feature_totals[feature] = feature_totals.get(feature, 0.0) + cost

    top_features = {
        name
        for name, _ in sorted(feature_totals.items(), key=lambda kv: -kv[1])[:_SERIES_FEATURE_LIMIT]
    }
    rows = []
    for day in sorted(days):
        bucket = days[day]
        by_feature = bucket["by_feature"]
        if top_features:
            kept = {k: v for k, v in by_feature.items() if k in top_features}
            other = sum(v for k, v in by_feature.items() if k not in top_features)
            if other:
                # Events often use feature "other". Add the tail to that bucket
                # instead of replacing spend that already ranked in the top.
                kept["other"] = round(float(kept.get("other") or 0.0) + other, 4)
            by_feature = kept
        rows.append(
            {
                "date": day,
                "list_price": _num(bucket["list_price"]),
                "invoice": _num(bucket["invoice"]),
                "by_project": {k: _num(v) for k, v in bucket["by_project"].items()},
                "by_area": {k: _num(v) for k, v in bucket["by_area"].items()},
                "by_feature": {k: _num(v) for k, v in by_feature.items()},
                "by_app": {k: _num(v) for k, v in bucket["by_app"].items()},
                "invoice_by_project": {
                    k: _num(v) for k, v in bucket["invoice_by_project"].items()
                },
            }
        )
    return {"days": rows}


def _invoice_gcp_project_amounts(events: list) -> Dict[str, float]:
    """Sum invoice cost by raw ``meta.gcp_project`` when totals omit the map."""
    buckets: Dict[str, float] = {}
    for event in events:
        if not isinstance(event, dict) or not _is_invoice(event):
            continue
        cost = _event_cost(event)
        if cost is None:
            continue
        meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
        project = str(meta.get("gcp_project") or "").strip()
        if not project:
            continue
        buckets[project] = buckets.get(project, 0.0) + cost
    return buckets


def _invoice_lines(events: list) -> list:
    buckets: Dict[tuple, float] = {}
    for event in events:
        if not isinstance(event, dict) or not _is_invoice(event):
            continue
        cost = _event_cost(event)
        if cost is None or abs(cost) < 0.005:
            continue
        meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
        sku = str(meta.get("gcp_sku") or "").strip()
        service = str(meta.get("gcp_service") or "").strip()
        name = sku or service or str(event.get("feature") or "Cloud")
        project = str(meta.get("gcp_project") or "").strip()
        key = (name, project)
        buckets[key] = buckets.get(key, 0.0) + cost
    rows = [
        {"name": name, "label": name, "project": project, "amount": _num(amount)}
        for (name, project), amount in buckets.items()
    ]
    rows.sort(key=lambda row: -abs(row["amount"] or 0))
    return rows[:12]


def _call_counts(raw: Any) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    if not isinstance(raw, dict):
        return counts
    for name, value in raw.items():
        try:
            counts[str(name)] = int(value)
        except (TypeError, ValueError):
            continue
    return counts


def _pull_requests(report: Dict[str, Any]) -> list:
    rows = []
    for row in report.get("top_prs") or []:
        if not isinstance(row, dict):
            continue
        url = str(row.get("pr_url") or "").strip()
        amount = _num(row.get("est_cost_usd"))
        if not url or amount is None:
            continue
        rows.append({"url": url, "amount": amount})
    return rows[:8]


def _spend_breakdown(report: Dict[str, Any]) -> Dict[str, Any]:
    """List-price lines that add up to the tile, plus the cloud invoice kept apart.

    Prefer ``totals.list_price_by_*`` / ``totals.daily`` from fetch_ai_usage so the
    dashboard does not depend on re-scanning (or truncating) the raw event list.
    Fall back to events, then to mixed totals.
    """
    totals = report.get("totals") if isinstance(report.get("totals"), dict) else {}
    events = report.get("events") if isinstance(report.get("events"), list) else []
    from bigas.providers.usage.gcp_billing import shared_vm_billing_monitored

    calls = _call_counts(totals.get("activity_by_feature"))
    project_calls = _call_counts(totals.get("activity_by_project"))

    list_providers = totals.get("list_price_by_provider")
    list_features = totals.get("list_price_by_feature")
    list_apps = totals.get("list_price_by_app")
    list_projects = totals.get("list_price_by_project")
    list_areas = totals.get("list_price_by_area")
    list_tiers = totals.get("list_price_by_model_tier")
    daily = totals.get("daily")

    if isinstance(list_providers, dict) or isinstance(list_features, dict):
        providers, _ = _rows(list_providers, known=_PROVIDER_LABELS)
        features, more = _rows(list_features, known=_FEATURE_LABELS, calls=calls, limit=_FEATURE_LIMIT)
        apps, _ = _rows(list_apps or {}, known=_app_labels())
        tiers, _ = _rows(list_tiers or {}, known=_TIER_LABELS)
        projects, _ = _rows(list_projects or {}, known=_project_labels(), calls=project_calls)
        areas, _ = _rows(list_areas or {}, known=_AREA_LABELS)
        if isinstance(daily, list):
            series = {
                "days": [
                    {
                        "date": str(row.get("date") or ""),
                        "list_price": _num(row.get("list_price")),
                        "invoice": _num(row.get("invoice")),
                        "by_project": {
                            str(k): _num(v)
                            for k, v in (row.get("by_project") or {}).items()
                            if _num(v) is not None
                        },
                        "by_area": {
                            str(k): _num(v)
                            for k, v in (row.get("by_area") or {}).items()
                            if _num(v) is not None
                        },
                        "by_feature": {
                            str(k): _num(v)
                            for k, v in (row.get("by_feature") or {}).items()
                            if _num(v) is not None
                        },
                        "by_app": {
                            str(k): _num(v)
                            for k, v in (row.get("by_app") or {}).items()
                            if _num(v) is not None
                        },
                        "invoice_by_project": {
                            str(k): _num(v)
                            for k, v in (row.get("invoice_by_project") or {}).items()
                            if _num(v) is not None
                        },
                    }
                    for row in daily
                    if isinstance(row, dict) and row.get("date")
                ]
            }
        else:
            series = _daily_series(events) if events else {"days": []}
        lines = _invoice_lines(events) if events else []
        invoice_projects, _ = _rows(
            totals.get("invoice_by_project") or {},
            known=_project_labels(),
        )
        if not invoice_projects and events:
            inv_grouped = _sum_events(events, invoice=True)
            invoice_projects, _ = _rows(
                inv_grouped.get("projects") or {},
                known=_project_labels(),
            )
    elif events:
        grouped = _sum_events(events, invoice=False)
        providers, _ = _rows(grouped["providers"], known=_PROVIDER_LABELS)
        features, more = _rows(grouped["features"], known=_FEATURE_LABELS, calls=calls, limit=_FEATURE_LIMIT)
        apps, _ = _rows(grouped["apps"], known=_app_labels())
        tiers, _ = _rows(grouped["tiers"], known=_TIER_LABELS)
        projects, _ = _rows(grouped["projects"], known=_project_labels(), calls=project_calls)
        areas, _ = _rows(grouped["areas"], known=_AREA_LABELS)
        lines = _invoice_lines(events)
        series = _daily_series(events)
        inv_grouped = _sum_events(events, invoice=True)
        invoice_projects, _ = _rows(
            inv_grouped.get("projects") or {},
            known=_project_labels(),
        )
    else:
        providers, _ = _rows(totals.get("by_provider"), known=_PROVIDER_LABELS)
        features, more = _rows(
            totals.get("by_feature"), known=_FEATURE_LABELS, calls=calls, limit=_FEATURE_LIMIT
        )
        apps, _ = _rows(totals.get("by_app"), known=_app_labels())
        tiers, _ = _rows(totals.get("by_model_tier"), known=_TIER_LABELS)
        projects, _ = _rows(totals.get("by_project"), known=_project_labels(), calls=project_calls)
        area_map: Dict[str, float] = {}
        raw_features = totals.get("by_feature")
        feature_totals = raw_features if isinstance(raw_features, dict) else {}
        for name, amount in feature_totals.items():
            value = _num(amount)
            if value is None:
                continue
            area = _feature_area(str(name))
            area_map[area] = area_map.get(area, 0.0) + value
        areas, _ = _rows(area_map, known=_AREA_LABELS)
        lines = []
        series = {"days": []}
        invoice_projects, _ = _rows(
            totals.get("invoice_by_project") or {},
            known=_project_labels(),
        )
    invoice_gcp = totals.get("invoice_by_gcp_project")
    if not isinstance(invoice_gcp, dict) or not invoice_gcp:
        invoice_gcp = _invoice_gcp_project_amounts(events) if events else {}
    return {
        "providers": providers,
        "features": features,
        "features_more": more,
        "apps": apps,
        "projects": projects,
        "areas": areas,
        "model_tiers": tiers,
        "invoice": {
            "amount": _num(totals.get("invoice_cost_usd")),
            "lines": lines,
            "projects": invoice_projects,
            "shared_vm_monitored": shared_vm_billing_monitored(),
            "gcp_projects": [
                {"name": name, "label": name, "amount": _num(amount)}
                for name, amount in sorted(
                    invoice_gcp.items(),
                    key=lambda kv: -(float(kv[1]) if isinstance(kv[1], (int, float)) else 0),
                )
                if _num(amount) is not None and abs(_num(amount) or 0) >= 0.005
            ],
        },
        "pull_requests": _pull_requests(report),
        "series": series,
    }


def _company(label: str, company_id: str, api_key: str, today: date) -> Dict[str, Any]:
    from bigas.resources.cto.usage.accounted_books import _top_costs, fetch_company_books

    try:
        snap = fetch_company_books(company_id, api_key=api_key, today=today)
        if not isinstance(snap, dict):
            raise TypeError("books snapshot was empty")
        raw_current = snap.get("current")
        raw_previous = snap.get("previous")
        current = raw_current if isinstance(raw_current, dict) else {}
        previous = raw_previous if isinstance(raw_previous, dict) else {}
        raw_year = snap.get("year")
        year = raw_year if isinstance(raw_year, dict) else {}
        raw_sections = current.get("expense_sections")
        sections = raw_sections if isinstance(raw_sections, list) else []
        cost_lines = [
            {"account": number, "name": name, "amount": _num(amount)}
            for number, name, amount in _top_costs(sections)
        ]
        month_start = snap.get("month_start")
        if isinstance(month_start, date):
            month = month_start.strftime("%Y-%m")
        elif isinstance(month_start, str) and len(month_start) >= 7 and month_start[4:5] == "-":
            month = month_start[:7]
        else:
            month = ""
        return {
            "label": label,
            "month": month,
            "revenue": _num(current.get("nettoomsattning")),
            "result": _num(current.get("net_result")),
            "costs": _num(current.get("total_expenses")),
            "prev_revenue": _num(previous.get("nettoomsattning")),
            "prev_costs": _num(previous.get("total_expenses")),
            "prev_result": _num(previous.get("net_result")),
            "cash": _num(snap.get("cash_now")),
            "receivables": _num(snap.get("receivables")),
            "payables": _num(snap.get("payables")),
            "cost_lines": cost_lines,
            "year_revenue": _num(year.get("nettoomsattning")),
            "year_costs": _num(year.get("total_expenses")),
            "year_result": _num(year.get("net_result")),
            "unbooked": snap.get("unbooked"),
            "inbox": snap.get("inbox"),
        }
    except Exception as exc:
        logger.warning("Cockpit books failed for %s", label, exc_info=True)
        return {"label": label, "error": str(exc)[:160]}


def _books(today: date) -> Dict[str, Any]:
    from bigas.resources.cto.usage.accounted_books import parse_cfo_companies

    from bigas.modules.finance.settings import get_finance_config

    finance = get_finance_config()
    companies = parse_cfo_companies(finance.accounted_cfo_companies or "")
    key = (finance.accounted_api_key or "").strip()
    if not companies:
        return {"configured": False, "companies": []}
    if not key:
        return {"configured": False, "companies": [], "error": "ACCOUNTED_API_KEY is not set"}
    with ThreadPoolExecutor(max_workers=min(4, len(companies))) as pool:
        rows = list(pool.map(lambda c: _company(c[0], c[1], key, today), companies))
    return {"configured": True, "companies": rows}


def _feature_amounts(raw: Any) -> Dict[str, float]:
    """Parse a name → number map, skipping values that are not numbers."""
    if not isinstance(raw, dict):
        return {}
    amounts: Dict[str, float] = {}
    for name, value in raw.items():
        amount = _num(value)
        if amount is not None:
            amounts[str(name)] = amount
    return amounts


def _feature_cost_map(
    report: Dict[str, Any],
    breakdown: Dict[str, Any],
    *,
    prefer_totals: bool = False,
) -> Dict[str, float]:
    """Map feature → USD.

    Breakdown rows are the top list-price features for the money drawer.
    Agent status needs every feature (including mid-ranked Cursor Implement /
    Autofix), so pass ``prefer_totals=True`` to read ``totals.by_feature``.
    """
    totals = report.get("totals") if isinstance(report.get("totals"), dict) else {}
    raw = totals.get("by_feature")
    if prefer_totals:
        from_totals = _feature_amounts(raw)
        if from_totals:
            return from_totals
    out: Dict[str, float] = {}
    for row in breakdown.get("features") or []:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        amount = _num(row.get("amount"))
        if name and amount is not None:
            out[name] = amount
    if out:
        return out
    return _feature_amounts(raw)


def _ai_spend() -> Dict[str, Any]:
    from bigas.cockpit_agents import build_agent_status
    from bigas.resources.cto.usage.service import enrich_with_prior_period, fetch_ai_usage

    from bigas.modules.finance.settings import get_finance_config

    if not get_finance_config().usage_providers_enabled():
        return {"configured": False}
    try:
        # Prior-period enrichment is optional for WoW %. Do not fail the whole
        # dashboard if the second usage fetch times out.
        report = fetch_ai_usage(days=7)
        if not isinstance(report, dict):
            raise TypeError("AI spend report was empty")
        try:
            report = enrich_with_prior_period(report)
        except Exception:
            logger.warning("Cockpit AI spend prior-period enrich failed", exc_info=True)
        raw_totals = report.get("totals")
        totals = raw_totals if isinstance(raw_totals, dict) else {}
        raw_prior_period = report.get("prior_period")
        prior_period = raw_prior_period if isinstance(raw_prior_period, dict) else {}
        raw_prior = prior_period.get("totals")
        prior = raw_prior if isinstance(raw_prior, dict) else {}
        week = _num(totals.get("est_cost_usd"))
        before = _num(prior.get("est_cost_usd"))
        change = None
        if week is not None and before:
            change = round((week - before) / before * 100)
        # Prefer list-price provider ranks for the tile (invoice is separate).
        raw_by_provider = totals.get("list_price_by_provider") or totals.get("by_provider")
        by_provider = raw_by_provider if isinstance(raw_by_provider, dict) else {}
        ranked = sorted(
            by_provider.items(),
            key=lambda kv: -(kv[1] or 0) if isinstance(kv[1], (int, float)) else 0,
        )
        raw_errors = report.get("errors") or []
        if not isinstance(raw_errors, list):
            raw_errors = [raw_errors]
        breakdown = _spend_breakdown(report)
        # Agent rows need full feature totals (not the top-N breakdown drawer).
        # Cursor Implement/Autofix costs are often mid-ranked and would drop out.
        agents = build_agent_status(
            feature_costs=_feature_cost_map(report, breakdown, prefer_totals=True),
            feature_calls=_call_counts(totals.get("activity_by_feature")),
            feature_avg_hours=totals.get("avg_duration_hours_by_feature"),
        )
        return {
            "configured": True,
            "currency": "USD",
            "days": report.get("days") or 7,
            "start": report.get("start"),
            "end": report.get("end"),
            "week": week,
            "prior_week": before,
            "change_pct": change,
            "top": [{"name": k, "amount": _num(v)} for k, v in ranked[:3]],
            "breakdown": breakdown,
            "agents": agents,
            "errors": [e.get("provider") if isinstance(e, dict) else str(e) for e in raw_errors],
        }
    except Exception as exc:
        logger.warning("Cockpit AI spend failed", exc_info=True)
        return {"configured": True, "error": str(exc)[:160]}


class MemoryMoneyCacheStore:
    """Process-local durable layer for tests and CHAT_STORAGE_MODE=memory."""

    def __init__(self) -> None:
        self._doc: Optional[Dict[str, Any]] = None
        self._lock = threading.Lock()

    def load(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._doc) if self._doc is not None else None

    def save(self, *, at: float, value: Dict[str, Any]) -> None:
        with self._lock:
            self._doc = {
                "at": float(at),
                "value": copy.deepcopy(value),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }


def _firestore_ready(value: Any) -> Any:
    """Copy ``value`` into types the Firestore client can encode.

    ``datetime.date`` is not a Firestore value (the SDK raises ``ValueError``).
    ``datetime`` is a ``date`` subclass, so both become ISO 8601 strings.
    """
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _firestore_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_firestore_ready(item) for item in value]
    return value


class FirestoreMoneyCacheStore:
    """Collection ``bigas_cockpit_money`` — one document shared across instances."""

    def __init__(self, project_id: str) -> None:
        from google.cloud import firestore

        self._col = firestore.Client(project=project_id or None).collection("bigas_cockpit_money")

    def load(self) -> Optional[Dict[str, Any]]:
        snap = self._col.document(_DOC_ID).get()
        if not snap.exists:
            return None
        raw = snap.to_dict() or {}
        value = raw.get("value")
        at = raw.get("at")
        if not isinstance(value, dict) or not isinstance(at, (int, float)):
            return None
        return {"at": float(at), "value": value, "updated_at": raw.get("updated_at")}

    def save(self, *, at: float, value: Dict[str, Any]) -> None:
        self._col.document(_DOC_ID).set(
            {
                "at": float(at),
                "value": _firestore_ready(value),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        )


def get_money_cache_store():
    global _store
    with _store_lock:
        if _store is not None:
            return _store
        from bigas.storage_mode import firestore_project_id, open_firestore_store, use_memory_store

        if use_memory_store():
            _store = MemoryMoneyCacheStore()
        else:
            project_id = firestore_project_id()
            _store = open_firestore_store("cockpit_money", project_id, FirestoreMoneyCacheStore)
        return _store


def _load_persisted() -> Optional[Tuple[float, Dict[str, Any]]]:
    try:
        doc = get_money_cache_store().load()
    except Exception:
        logger.warning("Cockpit money persisted load failed", exc_info=True)
        return None
    if not doc:
        return None
    at = doc.get("at")
    value = doc.get("value")
    if not isinstance(at, (int, float)) or not isinstance(value, dict):
        return None
    return float(at), value


def _save_persisted(at: float, value: Dict[str, Any]) -> None:
    try:
        get_money_cache_store().save(at=at, value=value)
    except Exception:
        logger.warning("Cockpit money persisted save failed", exc_info=True)


def _set_l1(at: float, value: Dict[str, Any]) -> None:
    with _lock:
        _cache.update(at=at, value=value)


def clear_l1_for_tests() -> None:
    """Drop only the process cache (simulate a cold start; keep L2)."""
    with _lock:
        _cache.update(at=0.0, value=None)


def _ai_breakdown_has_dashboard(value: Dict[str, Any]) -> bool:
    """True when the money snapshot includes spend-dashboard fields.

    Pre-BIG-271 cache rows still have feature/provider totals but omit
    projects, areas, and daily series — the dashboard would look empty.
    Snapshots without ``invoice.shared_vm_monitored`` are rebuilt so the
    Shared VM status follows this install's billing-export hosts.
    """
    ai = value.get("ai") if isinstance(value.get("ai"), dict) else {}
    if not ai.get("configured") or ai.get("error"):
        return True
    breakdown = ai.get("breakdown") if isinstance(ai.get("breakdown"), dict) else {}
    invoice = breakdown.get("invoice") if isinstance(breakdown.get("invoice"), dict) else {}
    return (
        isinstance(breakdown.get("projects"), list)
        and isinstance(breakdown.get("areas"), list)
        and isinstance((breakdown.get("series") or {}).get("days"), list)
        and "shared_vm_monitored" in invoice
    )


def money_summary(*, refresh: bool = False, today: Optional[date] = None) -> Dict[str, Any]:
    now = time.time()
    with _lock:
        cached = _cache["value"]
        cached_at = _cache["at"]
        if (
            cached is not None
            and not refresh
            and now - cached_at < CACHE_SECONDS
            and _ai_breakdown_has_dashboard(cached)
        ):
            return cached

    if not refresh:
        persisted = _load_persisted()
        if persisted is not None:
            at, value = persisted
            if now - at < CACHE_SECONDS and _ai_breakdown_has_dashboard(value):
                _set_l1(at, value)
                return value

    day = today or date.today()
    with ThreadPoolExecutor(max_workers=2) as pool:
        books_f = pool.submit(_books, day)
        ai_f = pool.submit(_ai_spend)
        value = {
            "books": books_f.result(),
            "ai": ai_f.result(),
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }
    at = time.time()
    _save_persisted(at, value)
    _set_l1(at, value)
    return value


def reset_cache_for_tests() -> None:
    global _store
    with _lock:
        _cache.update(at=0.0, value=None)
    with _store_lock:
        _store = None
