"""Aggregate AI usage from UsageProvider implementations + Discord helpers."""
from __future__ import annotations

import json
import logging
import os
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from bigas.providers.usage.base import UsageEvent, UsageProvider
from bigas.resources.cto.autofix.cursor_client import (
    CursorCloudAgentClient,
    CursorCloudAgentError,
)
from bigas.resources.cto.usage.pricing import (
    CursorTokenUsage,
    default_autofix_escalation_model,
    default_autofix_model,
    default_implement_model,
    estimate_cursor_cost_usd,
    resolve_cursor_price_usd_per_mtok,
)
from bigas.resources.cto.usage.project_attribution import (
    board_project_for_event,
    gcp_project_to_board_map,
    repo_to_board_map,
)

logger = logging.getLogger(__name__)


def _registry_usage_providers() -> List[UsageProvider]:
    try:
        from bigas.registry import registry

        return list(registry.get_all("usage") or [])
    except Exception:
        logger.warning("Could not load usage providers from registry", exc_info=True)
        return []


def format_token_counts(
    *,
    input_tokens: Optional[int] = None,
    output_tokens: Optional[int] = None,
    cache_read_tokens: Optional[int] = None,
    cache_write_tokens: Optional[int] = None,
    total_tokens: Optional[int] = None,
) -> str:
    parts: List[str] = []
    if input_tokens is not None:
        parts.append(f"in {input_tokens:,}")
    if output_tokens is not None:
        parts.append(f"out {output_tokens:,}")
    if cache_write_tokens:
        parts.append(f"cacheWrite {cache_write_tokens:,}")
    if cache_read_tokens:
        parts.append(f"cacheRead {cache_read_tokens:,}")
    detail = " / ".join(parts)
    if total_tokens is None:
        total = (input_tokens or 0) + (output_tokens or 0) + (cache_read_tokens or 0) + (
            cache_write_tokens or 0
        )
        if total == 0 and not parts:
            return ""
        total_tokens = total
    if detail:
        return f"{total_tokens:,} tokens ({detail})"
    return f"{total_tokens:,} tokens"


def format_cursor_usage_discord_lines(
    *,
    usage: CursorTokenUsage,
    model: str,
    est_cost_usd: Optional[float],
) -> List[str]:
    # Empty metering is common right after an agent finishes — omit rather than
    # post "0 tokens" / "unknown model" which looks like the run did no work.
    if usage.total_tokens <= 0:
        return []
    token_line = format_token_counts(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens or None,
        cache_write_tokens=usage.cache_write_tokens or None,
        total_tokens=usage.total_tokens or None,
    )
    lines: List[str] = []
    if token_line:
        lines.append(f"Cursor usage: {token_line}")
    if est_cost_usd is not None:
        lines.append(f"Estimated list-price: {_approx_money(est_cost_usd, digits=4)} ({model})")
    elif token_line:
        if resolve_cursor_price_usd_per_mtok(model) is None:
            lines.append(f"Estimated list-price: n/a (unknown model {model})")
        else:
            lines.append(f"Estimated list-price: n/a ({model})")
    return lines


def fetch_cursor_run_usage(
    *,
    agent_id: str,
    run_id: Optional[str] = None,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    retries: int = 8,
    retry_delay_seconds: float = 2.5,
) -> Dict[str, Any]:
    """
    Fetch Cursor token usage for one agent/run with retries for metering lag.

    Blocks the caller: a miss sleeps ``retry_delay_seconds`` between attempts
    (about 20s with the defaults). HTTP and chat handlers must not run the
    full retry budget on the request thread.

    Never raises — returns ``{"ok": False, ...}`` on failure.
    """
    aid = (agent_id or "").strip()
    if not aid:
        return {"ok": False, "reason": "agent_id missing"}

    key = (api_key or "").strip()
    import os

    key = key or (os.environ.get("CURSOR_API_KEY") or "").strip()
    if not key:
        return {"ok": False, "reason": "CURSOR_API_KEY not set"}

    model_id = (model or "").strip() or default_autofix_model()
    client = CursorCloudAgentClient(api_key=key)
    last_err = ""
    usage = CursorTokenUsage()

    for attempt in range(max(1, retries)):
        try:
            payload = client.get_usage(aid, run_id=run_id)
        except CursorCloudAgentError as e:
            last_err = str(e)
            if attempt + 1 < retries:
                time.sleep(retry_delay_seconds)
            continue

        total = payload.get("totalUsage") or payload.get("total_usage") or {}
        if isinstance(total, dict) and total:
            usage = CursorTokenUsage.from_mapping(total)
        else:
            runs = payload.get("runs") or []
            if isinstance(runs, list) and runs:
                # Prefer matching run_id when present.
                chosen = None
                rid = (run_id or "").strip()
                for run in runs:
                    if isinstance(run, dict) and rid and run.get("id") == rid:
                        chosen = run
                        break
                if chosen is None:
                    chosen = runs[0] if isinstance(runs[0], dict) else None
                if chosen is not None:
                    usage = CursorTokenUsage.from_mapping(chosen.get("usage") or {})

        if usage.total_tokens > 0:
            break
        if attempt + 1 < retries:
            time.sleep(retry_delay_seconds)

    if usage.total_tokens <= 0 and last_err:
        return {"ok": False, "reason": last_err, "model": model_id}

    est = estimate_cursor_cost_usd(model_id, usage)
    return {
        "ok": True,
        "model": model_id,
        "usage": {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_write_tokens": usage.cache_write_tokens,
            "cache_read_tokens": usage.cache_read_tokens,
            "total_tokens": usage.total_tokens,
        },
        "est_cost_usd": est,
        "cost_estimate": est is not None,
        "discord_lines": format_cursor_usage_discord_lines(
            usage=usage, model=model_id, est_cost_usd=est
        ),
    }


def _resolve_providers(
    *,
    provider: str = "all",
    providers: Optional[Sequence[UsageProvider]] = None,
) -> List[UsageProvider]:
    active = list(providers) if providers is not None else _registry_usage_providers()
    want = (provider or "all").strip().lower()
    if want in {"", "all", "*"}:
        return active
    return [p for p in active if p.name == want]


def fetch_ai_usage(
    *,
    days: int = 7,
    provider: str = "all",
    feature_prefix: Optional[str] = None,
    providers: Optional[Sequence[UsageProvider]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    days_n = max(1, min(int(days or 7), 90))
    end = now or datetime.now(timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    start = end - timedelta(days=days_n)

    selected = _resolve_providers(provider=provider, providers=providers)
    events: List[UsageEvent] = []
    errors: List[Dict[str, str]] = []

    for p in selected:
        try:
            events.extend(
                p.fetch_usage(
                    start=start,
                    end=end,
                    feature_prefix=feature_prefix,
                )
            )
        except Exception as e:
            logger.warning("Usage provider %s failed: %s", p.name, e, exc_info=True)
            errors.append({"provider": p.name, "error": str(e)})

    by_provider: Dict[str, float] = defaultdict(float)
    by_feature: Dict[str, float] = defaultdict(float)
    by_app: Dict[str, float] = defaultdict(float)
    by_project: Dict[str, float] = defaultdict(float)
    by_model_tier: Dict[str, float] = defaultdict(float)
    list_price_by_provider: Dict[str, float] = defaultdict(float)
    list_price_by_feature: Dict[str, float] = defaultdict(float)
    list_price_by_app: Dict[str, float] = defaultdict(float)
    list_price_by_project: Dict[str, float] = defaultdict(float)
    list_price_by_area: Dict[str, float] = defaultdict(float)
    list_price_by_model_tier: Dict[str, float] = defaultdict(float)
    invoice_by_project: Dict[str, float] = defaultdict(float)
    invoice_by_gcp_project: Dict[str, float] = defaultdict(float)
    daily: Dict[str, Dict[str, Any]] = {}
    activity_by_feature: Dict[str, int] = defaultdict(int)
    activity_by_project: Dict[str, int] = defaultdict(int)
    duration_ms_by_feature: Dict[str, List[float]] = defaultdict(list)
    list_price_total = 0.0
    invoice_total = 0.0
    cost_known = 0
    empty_fallback_events = 0
    empty_response_events = 0
    repos = repo_to_board_map()
    gcp_projects = gcp_project_to_board_map()
    for ev in events:
        activity_by_feature[ev.feature or "unknown"] += 1
        board = board_project_for_event(ev, repos=repos, gcp_projects=gcp_projects)
        activity_by_project[board] += 1
        meta = ev.meta if isinstance(ev.meta, dict) else {}
        if meta.get("empty_fallback") in (True, "true", 1):
            empty_fallback_events += 1
        if meta.get("empty_response") in (True, "true", 1):
            empty_response_events += 1
        duration_ms = getattr(ev, "duration_ms", None)
        if duration_ms is None and isinstance(meta, dict):
            raw_ms = meta.get("duration_ms")
            try:
                duration_ms = int(raw_ms) if raw_ms is not None else None
            except (TypeError, ValueError):
                duration_ms = None
        if duration_ms is not None and duration_ms > 0:
            duration_ms_by_feature[ev.feature or "unknown"].append(float(duration_ms))
        if ev.est_cost_usd is None:
            continue
        usd = float(ev.est_cost_usd)
        cost_known += 1
        by_provider[ev.provider] += usd
        by_feature[ev.feature] += usd
        by_project[board] += usd
        app = str(meta.get("app") or "").strip() or (
            "vcfieldassistant" if str(meta.get("gcp_project") or "") == "vcfieldassistant" else "bigas"
        )
        by_app[app] += usd
        kind = str(meta.get("cost_kind") or "").strip()
        is_invoice = kind == "invoice" or ev.cost_estimate is False
        feature_name = ev.feature or "unknown"
        area = _feature_bucket(feature_name)
        day_key = ""
        raw_started = str(getattr(ev, "started_at", "") or "").strip()
        if raw_started:
            try:
                when = datetime.fromisoformat(raw_started.replace("Z", "+00:00"))
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                day_key = when.astimezone(timezone.utc).date().isoformat()
            except ValueError:
                day_key = raw_started[:10] if len(raw_started) >= 10 and raw_started[4:5] == "-" else ""
        if day_key:
            bucket = daily.setdefault(
                day_key,
                {
                    "date": day_key,
                    "list_price": 0.0,
                    "invoice": 0.0,
                    "by_project": defaultdict(float),
                    "by_area": defaultdict(float),
                    "by_feature": defaultdict(float),
                    "by_app": defaultdict(float),
                    "invoice_by_project": defaultdict(float),
                },
            )
        if is_invoice:
            invoice_total += usd
            invoice_by_project[board] += usd
            gcp_id = str(meta.get("gcp_project") or "").strip() or "unknown"
            invoice_by_gcp_project[gcp_id] += usd
            if day_key:
                bucket["invoice"] = float(bucket["invoice"]) + usd
                bucket["invoice_by_project"][board] += usd
        else:
            list_price_total += usd
            list_price_by_provider[ev.provider] += usd
            list_price_by_feature[feature_name] += usd
            list_price_by_app[app] += usd
            list_price_by_project[board] += usd
            list_price_by_area[area] += usd
            if day_key:
                bucket["list_price"] = float(bucket["list_price"]) + usd
                bucket["by_project"][board] += usd
                bucket["by_area"][area] += usd
                bucket["by_feature"][feature_name] += usd
                bucket["by_app"][app] += usd
        tier = str(meta.get("model_tier") or "").strip()
        if tier:
            by_model_tier[tier] += usd
            if not is_invoice:
                list_price_by_model_tier[tier] += usd

    # Top PRs by estimated cost (cursor meta.pr_url).
    pr_costs: Dict[str, float] = defaultdict(float)
    for ev in events:
        pr_url = ""
        if isinstance(ev.meta, dict):
            pr_url = (ev.meta.get("pr_url") or "").strip()
        if pr_url and ev.est_cost_usd is not None:
            pr_costs[pr_url] += float(ev.est_cost_usd)
    top_prs = sorted(pr_costs.items(), key=lambda kv: kv[1], reverse=True)[:10]

    top_feature_names = {
        name
        for name, _ in sorted(list_price_by_feature.items(), key=lambda kv: -kv[1])[:8]
    }
    daily_rows = []
    for day_key in sorted(daily):
        bucket = daily[day_key]
        by_feature_day = {
            k: round(float(v), 6) for k, v in bucket["by_feature"].items() if k in top_feature_names
        }
        other = sum(
            float(v) for k, v in bucket["by_feature"].items() if k not in top_feature_names
        )
        if other:
            by_feature_day["other"] = round(
                float(by_feature_day.get("other") or 0.0) + other, 6
            )
        daily_rows.append(
            {
                "date": day_key,
                "list_price": round(float(bucket["list_price"]), 6),
                "invoice": round(float(bucket["invoice"]), 6),
                "by_project": {k: round(float(v), 6) for k, v in bucket["by_project"].items()},
                "by_area": {k: round(float(v), 6) for k, v in bucket["by_area"].items()},
                "by_feature": by_feature_day,
                "by_app": {k: round(float(v), 6) for k, v in bucket["by_app"].items()},
                "invoice_by_project": {
                    k: round(float(v), 6) for k, v in bucket["invoice_by_project"].items()
                },
            }
        )

    return {
        "success": True,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days": days_n,
        "providers": [p.name for p in selected],
        "totals": {
            "est_cost_usd": round(list_price_total, 6),
            "list_price_usd": round(list_price_total, 6),
            "invoice_cost_usd": round(invoice_total, 6),
            "events": len(events),
            "events_with_cost": cost_known,
            "by_provider": {k: round(v, 6) for k, v in sorted(by_provider.items())},
            "by_feature": {k: round(v, 6) for k, v in sorted(by_feature.items())},
            "by_app": {k: round(v, 6) for k, v in sorted(by_app.items())},
            "by_project": {k: round(v, 6) for k, v in sorted(by_project.items())},
            "by_model_tier": {k: round(v, 6) for k, v in sorted(by_model_tier.items())},
            "list_price_by_provider": {
                k: round(v, 6) for k, v in sorted(list_price_by_provider.items())
            },
            "list_price_by_feature": {
                k: round(v, 6) for k, v in sorted(list_price_by_feature.items())
            },
            "list_price_by_app": {k: round(v, 6) for k, v in sorted(list_price_by_app.items())},
            "list_price_by_project": {
                k: round(v, 6) for k, v in sorted(list_price_by_project.items())
            },
            "list_price_by_area": {
                k: round(v, 6) for k, v in sorted(list_price_by_area.items())
            },
            "list_price_by_model_tier": {
                k: round(v, 6) for k, v in sorted(list_price_by_model_tier.items())
            },
            "invoice_by_project": {
                k: round(v, 6) for k, v in sorted(invoice_by_project.items())
            },
            "invoice_by_gcp_project": {
                k: round(v, 6) for k, v in sorted(invoice_by_gcp_project.items())
            },
            "daily": daily_rows,
            "activity_by_feature": dict(sorted(activity_by_feature.items())),
            "activity_by_project": dict(sorted(activity_by_project.items())),
            "avg_duration_hours_by_feature": {
                k: round((sum(vals) / len(vals)) / 3_600_000.0, 4)
                for k, vals in sorted(duration_ms_by_feature.items())
                if vals
            },
            "duration_sample_count_by_feature": {
                k: len(vals) for k, vals in sorted(duration_ms_by_feature.items()) if vals
            },
            "empty_fallback_events": empty_fallback_events,
            "empty_response_events": empty_response_events,
        },
        "top_prs": [{"pr_url": u, "est_cost_usd": round(c, 6)} for u, c in top_prs],
        "events": [e.as_dict() for e in events],
        "errors": errors,
        "gemini_reconciliation": _gemini_reconciliation_summary(events),
    }


def _gemini_reconciliation_summary(events: List[UsageEvent]) -> Dict[str, Any]:
    from bigas.resources.cto.usage.gemini_reconcile import summarize_gemini_gap

    return summarize_gemini_gap({"events": [e.as_dict() for e in events]})


# Feature → cost bucket for the executive rollup (unlisted → Ops / other).
_FEATURE_BUCKET_RULES: Sequence[Tuple[str, Sequence[str]]] = (
    ("Engineering (PR + autofix)", ("cto_pr_review", "cto_autofix")),
    ("VCFA analysis", ("llm.living_analysis", "llm.analysis")),
)
_TAVILY_BUCKET = "Search (Tavily)"
_OTHER_BUCKET = "Ops / chat / other"
_TOP_FEATURES = 5


def _pct(part: float, whole: float) -> str:
    if whole <= 0:
        return "n/a"
    return f"{100.0 * part / whole:.0f}%"


def _money(value: Optional[float], *, digits: int = 2) -> str:
    if value is None:
        return "n/a"
    return f"${float(value):.{digits}f}"


def _approx_money(value: Optional[float], *, digits: int = 2) -> str:
    """List-price estimate marker that will not trigger markdown strikethrough.

    Chat renders remark-gfm; a literal ASCII ``~`` before amounts pairs as
    ``~…~`` strikethrough. Use the approximation sign instead.
    """
    money = _money(value, digits=digits)
    if money == "n/a":
        return money
    return f"≈{money}"


def _invoice_sku_lines(report: Dict[str, Any]) -> List[str]:
    """Top Cloud Billing SKUs. The SKU name wins over the service name."""
    ranked: List[Tuple[float, str]] = []
    for ev in report.get("events") or []:
        if not isinstance(ev, dict) or ev.get("provider") != "gcp_billing":
            continue
        meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}
        sku = str(meta.get("gcp_sku") or "").strip()
        service = str(meta.get("gcp_service") or "").strip()
        label = sku or service or str(ev.get("feature") or "invoice")
        try:
            cost = float(ev.get("est_cost_usd") or 0)
        except (TypeError, ValueError):
            continue
        if cost < 0.5:
            continue
        project = str(meta.get("gcp_project") or "").strip()
        feature = str(ev.get("feature") or "").strip()
        billed_as = ""
        if sku and service and service.lower() not in sku.lower():
            billed_as = f", billed as {service}"
        where = f" ({project}{billed_as})" if project or billed_as else ""
        mapped = f" → {feature}" if feature else ""
        ranked.append((cost, f"- {label}{where}: {_approx_money(cost)}{mapped}"))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [line for _, line in ranked[:8]]


def _gemini_invoice_gap_line(report: Dict[str, Any]) -> str:
    """Invoice Gemini dollars next to llm_logs list-price and token volume."""
    from bigas.resources.cto.usage.gemini_reconcile import format_gemini_reconciliation_block

    return format_gemini_reconciliation_block(report)


def _billing_export_console_url() -> str:
    from bigas.modules.finance.settings import get_finance_config

    account = get_finance_config().billing_account_with_default()
    project = (
        os.environ.get("GOOGLE_CLOUD_PROJECT")
        or os.environ.get("GCP_PROJECT")
        or "bigas-503008"
    ).strip()
    return (
        f"https://console.cloud.google.com/billing/{account}/export"
        f"?project={project}"
    )


def _feature_bucket(feature: str) -> str:
    name = (feature or "").strip()
    for label, members in _FEATURE_BUCKET_RULES:
        if name in members:
            return label
    if name.startswith("tavily"):
        return _TAVILY_BUCKET
    return _OTHER_BUCKET


def _bucket_costs(by_feature: Dict[str, float]) -> List[Tuple[str, float]]:
    buckets: Dict[str, float] = defaultdict(float)
    for feature, cost in (by_feature or {}).items():
        buckets[_feature_bucket(feature)] += float(cost or 0)
    order = [
        "Engineering (PR + autofix)",
        "VCFA analysis",
        _TAVILY_BUCKET,
        _OTHER_BUCKET,
    ]
    rows = [(label, buckets[label]) for label in order if buckets.get(label)]
    # Any unexpected labels last.
    for label, cost in sorted(buckets.items(), key=lambda kv: kv[1], reverse=True):
        if label not in order and cost:
            rows.append((label, cost))
    return rows


def _gcp_invoice_status(report: Dict[str, Any]) -> Tuple[str, Optional[str]]:
    """Return (status_line, short_blocker) for the GCP invoice row."""
    totals = report.get("totals") or {}
    invoice = totals.get("invoice_cost_usd")
    errors = report.get("errors") or []
    gcp_errs = [
        str(err.get("error") or "").strip()
        for err in errors
        if isinstance(err, dict) and err.get("provider") == "gcp_billing"
    ]
    gcp_errs = [e for e in gcp_errs if e]
    if gcp_errs:
        from bigas.modules.finance.settings import get_finance_config

        url = _billing_export_console_url()
        dataset = get_finance_config().bigas_gcp_billing_dataset.strip()
        project = (
            os.environ.get("GOOGLE_CLOUD_PROJECT")
            or os.environ.get("GCP_PROJECT")
            or "bigas-503008"
        ).strip()
        return (
            f"GCP invoice: unavailable — enable "
            f"[Standard usage cost export]({url}) to `{project}.{dataset}` "
            f"(first rows can take a few hours).",
            gcp_errs[0],
        )
    if invoice is None:
        return ("GCP invoice: n/a", None)
    if float(invoice) > 0:
        return (
            f"GCP invoice (Cloud Billing export): {_approx_money(invoice, digits=4)}",
            None,
        )
    return ("GCP invoice: $0.00 (no invoice rows in window)", None)


def _wow_line(report: Dict[str, Any]) -> Optional[str]:
    prior = report.get("prior_period") or {}
    prior_totals = prior.get("totals") if isinstance(prior, dict) else None
    if not isinstance(prior_totals, dict):
        return None
    cur = (report.get("totals") or {}).get("est_cost_usd")
    prev = prior_totals.get("est_cost_usd")
    if cur is None or prev is None:
        return None
    cur_f = float(cur)
    prev_f = float(prev)
    days = int(report.get("days") or prior.get("days") or 7)
    if prev_f <= 0:
        return f"vs prior {days}d: {_money(prev_f)} → {_money(cur_f)} (n/a)"
    delta_pct = 100.0 * (cur_f - prev_f) / prev_f
    sign = "+" if delta_pct >= 0 else ""
    return (
        f"vs prior {days}d: {_money(prev_f)} → {_money(cur_f)} "
        f"({sign}{delta_pct:.0f}%)"
    )


def enrich_with_prior_period(
    report: Dict[str, Any],
    *,
    providers: Optional[Sequence[UsageProvider]] = None,
) -> Dict[str, Any]:
    """Attach the previous equal-length window for week-over-week context."""
    if report.get("prior_period"):
        return report
    start_raw = report.get("start")
    if not start_raw:
        return report
    try:
        days = int(report.get("days") or 7)
        start = datetime.fromisoformat(str(start_raw).replace("Z", "+00:00"))
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        prior = fetch_ai_usage(
            days=days,
            provider="all",
            feature_prefix=None,
            providers=providers,
            now=start,
        )
        return {
            **report,
            "prior_period": {
                "start": prior.get("start"),
                "end": prior.get("end"),
                "days": days,
                "totals": prior.get("totals") or {},
            },
        }
    except Exception:
        logger.warning("Could not load prior-period usage for CFO report", exc_info=True)
        return report


def format_weekly_cto_ai_report(report: Dict[str, Any]) -> str:
    """Human-readable weekly usage brief: exec summary first, details below."""
    days = report.get("days") or 7
    totals = report.get("totals") or {}
    est = totals.get("est_cost_usd")
    est_f = float(est) if est is not None else 0.0
    by_feature = {
        str(k): float(v)
        for k, v in (totals.get("by_feature") or {}).items()
    }
    activity = {
        str(k): int(v)
        for k, v in (totals.get("activity_by_feature") or {}).items()
    }
    by_provider = totals.get("by_provider") or {}
    by_app = totals.get("by_app") or {}
    by_project = {
        str(k): float(v)
        for k, v in (totals.get("by_project") or {}).items()
    }
    activity_by_project = {
        str(k): int(v)
        for k, v in (totals.get("activity_by_project") or {}).items()
    }
    by_model_tier = totals.get("by_model_tier") or {}

    gcp_line, _gcp_blocker = _gcp_invoice_status(report)
    top_sorted = sorted(by_feature.items(), key=lambda kv: kv[1], reverse=True)
    top3 = top_sorted[:3]
    drivers = (
        " · ".join(
            f"{name} {_pct(cost, est_f)} ({_approx_money(cost)})" for name, cost in top3
        )
        if top3
        else "n/a"
    )

    lines: List[str] = [
        f"**Bigas AI + cloud usage (last {days} days)**",
        (
            f"List-price (LLM + Cursor + Tavily): {_approx_money(est_f)} · "
            f"Events: {totals.get('events') or 0}"
            if est is not None
            else f"List-price (LLM + Cursor + Tavily): n/a · Events: {totals.get('events') or 0}"
        ),
        gcp_line,
    ]
    wow = _wow_line(report)
    if wow:
        lines.append(wow)
    lines.append(f"Top drivers: {drivers}")

    if by_app:
        apps = " · ".join(
            f"{name} {_money(cost)}"
            for name, cost in sorted(by_app.items(), key=lambda kv: kv[1], reverse=True)
        )
        lines.append(f"Apps: {apps}")

    if by_project or activity_by_project:
        lines.append("")
        lines.append(
            "By board project (repo/GCP map; BIG = shared ops; SHARED_VM = multi-site VM):"
        )
        keys = sorted(
            set(by_project) | set(activity_by_project),
            key=lambda k: (-by_project.get(k, 0.0), -activity_by_project.get(k, 0), k),
        )
        for key in keys:
            cost = by_project.get(key)
            n = activity_by_project.get(key) or 0
            cost_txt = _approx_money(cost) if cost is not None and cost > 0 else "n/a"
            lines.append(f"- {key}: {cost_txt} · {n} events")

    buckets = _bucket_costs(by_feature)
    if buckets:
        lines.append("")
        lines.append("By area:")
        for label, cost in buckets:
            lines.append(f"- {label}: {_approx_money(cost)} ({_pct(cost, est_f)})")

    if by_provider:
        lines.append("")
        lines.append("By provider:")
        for name, cost in sorted(by_provider.items(), key=lambda kv: kv[1], reverse=True):
            lines.append(
                f"- {name}: {_approx_money(float(cost))} ({_pct(float(cost), est_f)})"
            )

    if top_sorted:
        lines.append("")
        lines.append("Top features (share · calls · $/call):")
        shown = top_sorted[:_TOP_FEATURES]
        for name, cost in shown:
            n = activity.get(name) or 0
            per = (cost / n) if n else None
            per_txt = _approx_money(per, digits=3) if per is not None else "n/a"
            lines.append(
                f"- {name}: {_approx_money(cost)} "
                f"({_pct(cost, est_f)} · {n} · {per_txt}/call)"
            )
        rest = top_sorted[_TOP_FEATURES:]
        if rest:
            rest_cost = sum(c for _, c in rest)
            lines.append(
                f"- (+ {len(rest)} more features totaling {_approx_money(rest_cost)})"
            )

    if by_model_tier:
        lines.append("")
        lines.append("Model tier (judgment=Pro, helper=Flash):")
        for name, cost in sorted(
            by_model_tier.items(), key=lambda kv: kv[1], reverse=True
        ):
            lines.append(
                f"- {name}: {_approx_money(float(cost))} ({_pct(float(cost), est_f)})"
            )

    empty_fb = totals.get("empty_fallback_events") or 0
    empty_rs = totals.get("empty_response_events") or 0
    if empty_fb or empty_rs:
        lines.append(
            f"Empty Pro responses: {empty_rs}; Flash fallbacks after Pro: {empty_fb}"
        )

    top_prs = report.get("top_prs") or []
    if top_prs:
        lines.append("")
        lines.append("Top PRs by est. cost:")
        for i, row in enumerate(top_prs[:5], start=1):
            lines.append(
                f"{i}. {row.get('pr_url')} — "
                f"{_approx_money(float(row.get('est_cost_usd') or 0), digits=4)}"
            )

    other_errors = [
        err
        for err in (report.get("errors") or [])
        if isinstance(err, dict) and err.get("provider") != "gcp_billing"
    ]
    # GCP already surfaced in the summary line; still list other provider failures.
    if other_errors:
        lines.append("")
        lines.append("Other provider errors:")
        for err in other_errors[:5]:
            lines.append(f"- {err.get('provider')}: {err.get('error')}")

    sku_lines = _invoice_sku_lines(report)
    if sku_lines:
        lines.append("")
        lines.append("Invoice SKUs (Cloud Billing, not list-price):")
        lines.extend(sku_lines)
    gap = _gemini_invoice_gap_line(report)
    if gap:
        lines.append("")
        lines.append(gap)

    lines.append("")
    lines.append(
        "_List-price: Cursor, llm_logs, Tavily. "
        "gcp_billing is the Cloud Billing invoice (about 1 day lag). "
        "SKU text is the billable line; a service name like App Engine can hide Firestore. "
        "Do not add gcp.gemini_invoice to llm_logs Gemini._"
    )
    return "\n".join(lines)


def _models_from_report(report: Dict[str, Any]) -> List[str]:
    seen: List[str] = []
    found = set()
    for ev in report.get("events") or []:
        if not isinstance(ev, dict):
            continue
        model = str(ev.get("model") or "").strip()
        if model and model not in found:
            found.add(model)
            seen.append(model)
    return seen


def _configured_stack_blurb() -> str:
    chat = (os.environ.get("BIGAS_CHAT_MODEL") or os.environ.get("LLM_MODEL") or "").strip()
    review = (os.environ.get("BIGAS_CTO_PR_REVIEW_MODEL") or "").strip()
    autofix = (os.environ.get("BIGAS_CTO_AUTOFIX_MODEL") or "").strip()
    marketing = (os.environ.get("BIGAS_MARKETING_LLM_MODEL") or "").strip()
    lines = [
        f"- Bigas default LLM: {chat or 'gemini-3.1-pro-preview'}",
        f"- Bigas PR review: {review or '(same as default)'}",
        f"- Cursor implement: {default_implement_model()}",
        f"- Cursor autofix: {autofix or default_autofix_model()}",
        f"- Cursor autofix when a Blocker remains: {default_autofix_escalation_model()}",
        f"- Bigas marketing: {marketing or '(same as default)'}",
        "- VCFA living-analysis judgment: gemini-3.1-pro-preview (thinking on)",
        "- VCFA living-analysis helper + Bigas Flash paths: gemini-2.5-flash",
    ]
    return "\n".join(lines)


CFO_WEEKLY_ANALYSIS_INSTRUCTIONS = (
    "You are the Bigas CFO. Write a short weekly cost briefing in English.\n"
    "Use only the usage numbers given. No preamble.\n\n"
    "Use exactly these headings:\n"
    "### Drivers\n"
    "3 bullets: what drove list-price (app / feature / Pro vs Flash). "
    "Mention GCP only if invoice rows exist or the report says invoice is unavailable.\n"
    "### Savings\n"
    "2–4 concrete actions with rough $ impact from the numbers. "
    "When Invoice SKUs are listed, name the SKU, not the GCP service, "
    "when they differ (Firestore reads billed as App Engine are Firestore). "
    "When a Gemini invoice vs list-price line is present, one action must "
    "address that gap (price table or real call volume), without adding the "
    "two figures together. List-price is not the GCP invoice.\n"
    "### Model\n"
    "1–3 bullets: stay / watch / switch for the stack we run "
    "(Gemini 2.5/3.x Pro+Flash, Claude, GPT, Cursor composer). "
    "You may challenge keeping Gemini Pro on living-analysis judgment "
    "(thesis, moats, replicability, landscape, deal memo) if a cheaper or newer "
    "model would match or beat that quality — state explicitly that living-analysis "
    "performance must not get worse and why quality would hold. "
    "Do not suggest Flash for judgment unless you can argue quality would not drop. "
    "Flag uncertainty. Do not invent list prices.\n\n"
    "The three sections stay within 180 words. Finish every section.\n"
    "After them, and outside the word limit, add one fence and nothing else:\n"
    "```actions\n"
    "[{\"id\":\"firestore-read-ops\",\"title\":\"Cut idle Firestore reads\","
    "\"detail\":\"Why this week, in one sentence.\",\"impact_usd\":140}]\n"
    "```\n"
    "id is a stable lowercase slug reused every week for the same saving. "
    "1–4 items. impact_usd is dollars per week taken from the report. "
    "Omit anything under $10. Titles stay the same week to week for the same id.\n"
)


_ACTIONS_FENCE_RE = re.compile(
    r"```actions\s*(.*?)```",
    re.DOTALL | re.IGNORECASE,
)
_SAVING_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SAVINGS_MIN_USD = 10.0
_SAVINGS_MAX_TICKETS = 4
_CLOSED_TICKET_STATUSES = frozenset(
    {"done", "closed", "resolved", "cancelled", "canceled", "completed"}
)


def _slug_from_title(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    return slug[:40].rstrip("-") or "cfo-saving"


def split_cfo_actions(text: str) -> Tuple[str, List[Dict[str, Any]]]:
    """Split the briefing from the machine-readable savings fence."""
    raw_text = text or ""
    match = _ACTIONS_FENCE_RE.search(raw_text)
    if not match:
        return raw_text.strip(), []
    prose = (raw_text[: match.start()] + raw_text[match.end() :]).strip()
    try:
        parsed = json.loads(match.group(1).strip())
    except json.JSONDecodeError:
        logger.warning("CFO actions fence was not valid JSON")
        return prose, []
    if isinstance(parsed, dict):
        parsed = parsed.get("actions") or []
    if not isinstance(parsed, list):
        return prose, []
    actions: List[Dict[str, Any]] = []
    seen = set()
    for item in parsed:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        raw_impact: Any = item.get("impact_usd")
        if isinstance(raw_impact, str):
            raw_impact = re.sub(r"[^\d.]", "", raw_impact.split("/")[0])
        try:
            impact = float(raw_impact)
        except (TypeError, ValueError):
            continue
        slug = str(item.get("id") or "").strip().lower()
        if not _SAVING_ID_RE.match(slug):
            slug = _slug_from_title(title)
        if slug in seen:
            continue
        seen.add(slug)
        actions.append(
            {
                "id": slug,
                "title": title[:140],
                "detail": str(item.get("detail") or "").strip()[:600],
                "impact_usd": impact,
            }
        )
    return prose, actions


def open_cfo_savings_ticket(action: Dict[str, Any]) -> Dict[str, Any]:
    """Open a BIG Improvement in To Do, or reuse the open card with this saving id."""
    from bigas.tickets.service import TicketService, ticket_to_api

    slug = str(action.get("id") or "").strip()
    marker = f"cfo-saving-id: {slug}"
    service = TicketService()
    for ticket in service._store.list_tickets_by_project("BIG", issue_type="Improvement"):
        status = (ticket.get("status") or "").strip().lower()
        if status in _CLOSED_TICKET_STATUSES:
            continue
        if marker in str(ticket.get("description") or ""):
            reused = ticket_to_api(ticket)
            reused["reused"] = True
            return reused
    detail = str(action.get("detail") or action.get("title") or "").strip()
    description = (
        f"{marker}\n\n"
        f"{detail}\n\n"
        f"About {_money(float(action.get('impact_usd') or 0))} per week in the CFO report. "
        "Opened from the weekly cost briefing. Leave this card in To Do."
    )
    return service.create_ticket_for_project(
        "BIG",
        title=str(action.get("title") or slug),
        description=description,
        issue_type="Improvement",
        status="To Do",
        start_automation=False,
    )


def savings_tickets_section(
    actions: Sequence[Dict[str, Any]],
    *,
    opener,
) -> str:
    """Create or reuse one board card per saving at or above the weekly floor."""
    chosen = [
        action
        for action in actions
        if float(action.get("impact_usd") or 0) >= _SAVINGS_MIN_USD
    ]
    chosen.sort(key=lambda action: float(action["impact_usd"]), reverse=True)
    chosen = chosen[:_SAVINGS_MAX_TICKETS]
    if not chosen:
        return ""
    lines = ["**Savings tickets**"]
    for action in chosen:
        try:
            ticket = opener(action)
        except Exception:
            logger.warning(
                "Could not open CFO savings ticket %s",
                action.get("id"),
                exc_info=True,
            )
            lines.append(
                f"- {action['title']} (~{_money(action['impact_usd'])}/week) — ticket was not created"
            )
            continue
        if not isinstance(ticket, dict):
            logger.warning(
                "CFO savings ticket opener returned %s for %s",
                type(ticket).__name__,
                action.get("id"),
            )
            lines.append(
                f"- {action['title']} (~{_money(action['impact_usd'])}/week) — ticket was not created"
            )
            continue
        key = str(ticket.get("key") or "").strip()
        url = str(ticket.get("url") or "").strip() or (
            f"/board?ticket={key}" if key else ""
        )
        reused = " (already open)" if ticket.get("reused") else ""
        prefix = f"[{key}]({url}) " if key and url else ""
        lines.append(
            f"- {prefix}{action['title']} (~{_money(float(action['impact_usd']))}/week){reused}"
        )
    return "\n".join(lines)


def analyze_weekly_ai_spend(report: Dict[str, Any]) -> Optional[str]:
    """LLM read of the week's usage plus a model-landscape check. Best-effort."""
    numbers = format_weekly_cto_ai_report(report)
    seen = _models_from_report(report)
    seen_txt = ", ".join(seen) if seen else "(none in this window's events)"
    prompt = (
        f"{CFO_WEEKLY_ANALYSIS_INSTRUCTIONS}\n"
        f"Configured stack:\n{_configured_stack_blurb()}\n\n"
        f"Models seen in this window: {seen_txt}\n\n"
        f"Usage report:\n{numbers}"
    )
    try:
        from bigas.llm.factory import get_llm_client

        llm, model = get_llm_client(feature="cfo_ai_usage")
        messages = [
            {"role": "system", "content": (
                "You are a concise CFO for AI/GCP spend. Challenge the stack when "
                "a better cost/quality trade exists, but never recommend a change "
                "that would worsen living-analysis performance. "
                "Always complete all three sections within the word limit."
            )},
            {"role": "user", "content": prompt},
        ]
        call_kwargs: Dict[str, Any] = {
            "max_tokens": 4_096,
            "temperature": 0.3,
        }
        # Gemini shares max_output_tokens between thinking and visible text.
        if str(model or "").lower().startswith("gemini"):
            call_kwargs["thinking_budget"] = 1_024

        text = (llm.complete(messages, **call_kwargs) or "").strip()
        prose, _actions = split_cfo_actions(text)
        if not prose or not _cfo_analysis_looks_complete(prose):
            # One retry with more output room and no thinking budget.
            retry_kwargs = {"max_tokens": 4_096, "temperature": 0.2}
            text2 = (llm.complete(messages, **retry_kwargs) or "").strip()
            prose2, _actions2 = split_cfo_actions(text2)
            if prose2 and (
                _cfo_analysis_looks_complete(prose2)
                or len(prose2) > len(prose)
            ):
                text = text2
        return text or None
    except Exception:
        logger.warning("CFO weekly AI spend analysis failed", exc_info=True)
        return None


def _cfo_analysis_looks_complete(text: str) -> bool:
    low = (text or "").lower()
    if "### drivers" not in low or "### savings" not in low or "### model" not in low:
        return False
    last = (text or "").rstrip().splitlines()[-1].strip() if text else ""
    if not last:
        return False
    if last.count("`") % 2 == 1 or last.count("**") % 2 == 1:
        return False
    if last[-1] in ".!?:;`\"')]":
        return True
    # No ending punctuation — truncated unless a complete list item.
    if last.startswith("#"):
        return False  # Heading-only last line implies an empty section.
    if last.startswith(("-", "*", "•")):
        return True
    i = 0
    while i < len(last) and last[i].isdigit():
        i += 1
    if (
        i > 0
        and i < len(last)
        and last[i] in ".)"
        and (i + 1 == len(last) or last[i + 1].isspace())
    ):
        return True
    return False


def build_weekly_cfo_ai_report(
    report: Dict[str, Any],
    *,
    include_prior_period: bool = True,
    providers: Optional[Sequence[UsageProvider]] = None,
) -> str:
    enriched = (
        enrich_with_prior_period(report, providers=providers)
        if include_prior_period
        else report
    )
    numbers = format_weekly_cto_ai_report(enriched).replace(
        "**Bigas AI + cloud usage",
        "**CFO: AI + cloud usage",
        1,
    )
    parts = [numbers]
    from bigas.resources.cto.usage.accounted_books import format_accounted_books_section

    books = format_accounted_books_section()
    if books:
        parts.append(books)
    from bigas.resources.cto.usage.gemini_reconcile import reconcile_gemini_saving_action

    analysis = analyze_weekly_ai_spend(enriched)
    prose = ""
    actions: List[Dict[str, Any]] = []
    if analysis:
        prose, actions = split_cfo_actions(analysis)
        if prose:
            parts.append(f"**CFO analysis**\n{prose}")
    gap_action = reconcile_gemini_saving_action(enriched)
    if gap_action and not any(a.get("id") == gap_action["id"] for a in actions):
        actions.append(gap_action)
    tickets = savings_tickets_section(actions, opener=open_cfo_savings_ticket)
    if tickets:
        parts.append(tickets)
    return "\n\n".join(parts)


def publish_weekly_cfo_ai_report(message: str) -> None:
    """Post the full weekly briefing to CFO chat (and Discord, chunked if needed).

    Uses ``post_long_to_discord`` so chat gets the entire message once while
    Discord receives newline-safe chunks under the 2k limit.
    """
    from bigas.discord_webhook import post_long_to_discord

    from bigas.modules.finance.settings import get_finance_config

    webhook = (get_finance_config().discord_webhook_url_cfo or "").strip()
    post_long_to_discord(webhook, message, chat_agent_id="cfo")
