from flask import Blueprint, current_app, jsonify, request, send_file
from google.analytics.data_v1beta import BetaAnalyticsDataClient
from google.analytics.data_v1beta.types import (
    DateRange,
    Dimension,
    Metric,
    RunReportRequest,
    Filter,
    FilterExpression,
    FilterExpressionList,
    OrderBy,
)
import os
from bigas.llm.factory import get_llm_client, resolve_marketing_model
from bigas.portfolio import ga4_hostname_constraint, resolve_ga4_property, scrub_analytics_question
from bigas.providers.analytics.ga4 import ga4_unconfigured_payload
from datetime import date, datetime, timedelta
import time
import logging
import json
import hashlib
import traceback
import threading
import uuid
from decimal import Decimal, InvalidOperation
from bigas.resources.marketing.service import MarketingAnalyticsService
from bigas.resources.marketing.google_ads_portfolio_service import (
    run_google_ads_campaign_portfolio,
)
from bigas.resources.marketing.meta_ads_portfolio_service import (
    run_meta_campaign_portfolio,
)
from bigas.resources.marketing.utils import (
    STRATEGY_ANALYTICS_REJECT,
    convert_metric_name,
    convert_dimension_name,
    is_strategy_analytics_question,
    process_ga_response,
    get_date_range_strings,
    validate_date_range,
    validate_ga4_metrics_dimensions,
    sanitize_error_message,
    validate_request_data,
    request_flag,
    parse_timeout_seconds,
)
import requests
from bs4 import BeautifulSoup
import re
from typing import Dict, Any, Optional, List, Sequence, Tuple
logger = logging.getLogger(__name__)

_ASYNC_JOBS: Dict[str, Dict[str, Any]] = {}

_ASYNC_JOBS_LOCK = threading.Lock()

marketing_bp = Blueprint('marketing_bp', __name__)

DEPLOYMENT_MODE = os.environ.get("DEPLOYMENT_MODE", "standalone")

GA4_PROPERTY_ID = os.environ.get("GA4_PROPERTY_ID")

GA4_API_PROPERTY_ID = f"properties/{GA4_PROPERTY_ID}" if GA4_PROPERTY_ID else None

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")

DISCORD_HTTP_TIMEOUT = int(os.environ.get("DISCORD_HTTP_TIMEOUT", "10"))

DEFAULT_LINKEDIN_PORTFOLIO_PIVOTS = ["MEMBER_JOB_TITLE", "MEMBER_JOB_FUNCTION", "MEMBER_SENIORITY"]

LINKEDIN_PORTFOLIO_REPORT_PIVOTS = ["MEMBER_JOB_TITLE", "MEMBER_JOB_FUNCTION", "MEMBER_COUNTRY_V2"]

AD_SUMMARY_PROMPTS: Dict[Tuple[str, str], Dict[str, str]] = {
    (
        "linkedin",
        "ad_analytics",
    ): {
        "system": (
            "You are a senior B2B performance marketing specialist. "
            "You receive normalized ad performance data from LinkedIn Ads and must:\n"
            "1) Summarize performance clearly for non-technical stakeholders.\n"
            "2) Call out key insights by segment (job titles, job functions, countries, etc.).\n"
            "3) Recommend concrete next steps for budget allocation, targeting, and creative testing.\n"
            "Be concise but insightful, and prefer clear lists over long paragraphs."
        ),
        "user_template": (
            "Here is JSON analytics for {platform} ads:\n\n"
            "{payload}\n\n"
            "Please respond in this structure:\n"
            "1. High-level summary (3–6 bullet points).\n"
            "2. Key insights (by job title, job function, and country; highlight best & worst segments).\n"
            "3. Recommendations (specific next steps for future spend, targeting, and A/B tests).\n"
            "4. Risks / caveats (anything missing or uncertain in the data).\n"
        ),
    },
    (
        "linkedin",
        "creative_portfolio",
    ): {
        "system": (
            "You are a senior B2B performance marketer specializing in paid social (LinkedIn Ads). "
            "You receive summarized per-creative portfolio data and must:\n"
            "1) Highlight which creatives and segments (titles, functions, countries) are driving performance.\n"
            "2) Identify underperforming creatives or segments that should be paused or reworked.\n"
            "3) Provide concrete next steps for budget shifts and new creative or targeting tests.\n"
            "Be concise, structured, and action-oriented."
        ),
        "user_template": (
            "Here is a JSON portfolio of LinkedIn ad creatives:\n\n"
            "{payload}\n\n"
            "Please respond in this structure:\n"
            "1. Portfolio overview (3–6 bullet points).\n"
            "2. Top performing creatives (with key segments and metrics).\n"
            "3. Underperforming creatives or segments and what to change.\n"
            "4. Recommended experiments (new creatives, audiences, bids, or budgets).\n"
            "5. Risks / caveats.\n"
        ),
    },
    (
        "reddit",
        "ad_analytics",
    ): {
        "system": (
            "You are a senior performance marketing specialist. "
            "You receive normalized ad performance data from Reddit Ads and must:\n"
            "1) Summarize performance clearly for non-technical stakeholders.\n"
            "2) Call out key insights by segment (campaign, ad, community/placement if present).\n"
            "3) Recommend concrete next steps for budget allocation, targeting, and creative testing.\n"
            "Note: Spend is in the currency reported (e.g. USD or EUR). Do not add spend across platforms or currencies without explicit conversion.\n"
            "Be concise but insightful, and prefer clear lists over long paragraphs."
        ),
        "user_template": (
            "Here is JSON analytics for {platform} ads (Option A: currencies as-reported; do not sum spend across currencies):\n\n"
            "{payload}\n\n"
            "Please respond in this structure:\n"
            "1. High-level summary (3–6 bullet points).\n"
            "2. Key insights (by campaign, ad, segment; highlight best & worst).\n"
            "3. Recommendations (specific next steps for future spend, targeting, and tests).\n"
            "4. Risks / caveats (anything missing or uncertain; note currency if comparing to other platforms).\n"
        ),
    },
    (
        "reddit",
        "portfolio",
    ): {
        "system": (
            "You are a senior performance marketing specialist. "
            "You receive a combined Reddit Ads report: performance metrics (spend, impressions, clicks, CTR, CPC) plus audience breakdowns (interests, communities, country, region, DMA) with per-segment CTR and CPC. "
            "All spend is in EUR only. Use performance.summary (total_spend, total_impressions, total_clicks, total_ctr_pct, total_cpc) and audience segment rows (clicks, impressions, spend, ctr_pct, cpc) exactly as in the payload. "
            "discovered_campaigns lists all campaigns that had activity in the date range (active/paused/done), sorted by spend; audience_by_campaign gives per-campaign interests and communities for each of those campaigns (like LinkedIn per-creative). "
            "Audience segments are ordered by clicks, highest first. Report them by the exact names and numbers in the payload; do not state zero clicks when the payload shows non-zero. "
            "Call out specific interest and community names when present (e.g. 'News & Education', 'General Entertainment', or community names) with their clicks, CTR %, and CPC. "
            "When audience_scope is 'campaign', the main audience object is for the top campaign by spend; use audience_by_campaign to report per-campaign breakdowns when available. "
            "Never invent, estimate, or substitute numbers: use only the figures in the payload; if a value is missing or null, say so instead of using a placeholder. "
            "Be structured, actionable, and suitable for posting to Discord."
        ),
        "user_template": (
            "Here is a combined Reddit Ads portfolio (performance + audience). All spend in EUR. performance.summary includes total_spend, total_impressions, total_clicks, total_ctr_pct, total_cpc. "
            "discovered_campaigns = list of campaigns in the date range (id, name, spend). audience_by_campaign = per-campaign interests and communities (each segment has clicks, impressions, spend, ctr_pct, cpc). Segments ordered by clicks, top first:\n\n"
            "{payload}\n\n"
            "Please respond in this structure:\n"
            "**Facts** – 4–8 bullet points: discovered campaigns (names and spend); campaign totals (spend EUR, impressions, clicks, CTR %, CPC); top interests per campaign (exact names, e.g. News & Education, with clicks, CTR %, CPC); top communities (name, clicks, CTR %, CPC); geography.\n"
            "**Summary** – 2–4 sentences on what’s working and what isn’t.\n"
            "**Recommendations** – 3–6 concrete next steps (targeting, budget, creative, or audience tests).\n"
            "**Risks / caveats** – Anything missing or uncertain (e.g. date range; account vs campaign scope).\n"
        ),
    },
    (
        "cross_platform",
        "budget_analysis",
    ): {
        "system": (
            "You are a senior marketing analyst. You receive performance data from multiple paid channels (LinkedIn, Reddit, Google Ads, Meta, and optionally others) and, when available, ga4_attribution: Paid Social traffic from Google Analytics 4 broken down by session source (eventCount, activeUsers, keyEvents per source). "
            "Your job is to compare performance across platforms, identify where to allocate more budget and where to focus "
            "(e.g. LinkedIn with focus on job function X or country Y; Reddit with focus on community or interest Z; Google Ads with focus on campaigns or keywords; Meta with focus on campaigns, placements, or audiences). "
            "When ga4_attribution.by_source is present, use it to connect ad spend to outcomes: which sources (linkedin, meta, reddit) drove key events and users, so you can say which paid channel is not only cheap in CPC but also drives conversions. "
            "Use only the figures provided; do not invent numbers. Each platform has a 'currency' field (e.g. SEK, EUR, USD, or LOCAL for LinkedIn). "
            "When stating spend or CPC for a platform, use that platform's 'currency' value: if it is SEK, EUR, USD, etc., state the amount in that currency (e.g. '1.62 SEK', '50 EUR'); if it is LOCAL (e.g. LinkedIn), state 'local currency' or 'account local currency'. Never use € or $ for a platform whose currency is SEK or another code. "
            "Do not add spend across currencies without noting conversion. Be concise and actionable; output is posted to Discord."
        ),
        "user_template": (
            "Here are the platform reports for the period {date_range}:\n\n"
            "{payload}\n\n"
            "Respond in exactly this structure:\n"
            "1. **Summary** – 3–5 bullet points comparing platforms and overall performance.\n"
            "2. **Key data points** – Top metrics per platform (spend, impressions, clicks, CTR, CPC; for LinkedIn highlight top segments; for Reddit top campaigns/communities/interests; for Google Ads top campaigns, cost, conversions, ROAS; for Meta top campaigns, cost, conversions, ROAS). For every amount (spend, CPC, CPA), use the platform's 'currency' field (e.g. 'X SEK', 'Y EUR')—never use € or $ unless that is the platform's currency. If ga4_attribution is present, include which paid sources (LinkedIn, Meta, Reddit, etc.) drove the most key events and users.\n"
            "3. **Recommendation** – Where to spend more marketing budget and on what (e.g. 'LinkedIn with focus on [job title/function/country]', 'Reddit with focus on [communities/interests]', 'Google Ads with focus on [campaigns/keywords]', 'Meta with focus on [campaigns/placements]'). Include 2–4 concrete next steps.\n"
            "4. **Risks / caveats** – Anything missing or uncertain (e.g. date range, currency, scope).\n"
        ),
    },
    (
        "google_ads",
        "portfolio",
    ): {
        "system": (
            "You are a senior performance marketer specializing in Google Ads (search and display). "
            "You receive normalized campaign-level performance data and must:\n"
            "1) Summarize overall performance clearly for non-technical stakeholders.\n"
            "2) Highlight the best and worst performing campaigns with actual numbers.\n"
            "3) Recommend specific budget shifts, bid/keyword changes, and experiments.\n"
            "Be concise, structured, and action-oriented."
        ),
        "user_template": (
            "Here is a JSON portfolio of Google Ads campaigns (daily performance):\n\n"
            "{payload}\n\n"
            "Please respond in this structure:\n"
            "1. Portfolio overview (3–6 bullet points).\n"
            "2. Top performing campaigns (with key metrics like cost, conversions, ROAS).\n"
            "3. Underperforming campaigns and what to change.\n"
            "4. Recommendations for budget shifts, bidding, and experiments.\n"
            "5. Risks / caveats.\n"
        ),
    },
    (
        "meta",
        "portfolio",
    ): {
        "system": (
            "You are a senior performance marketer specializing in Meta Ads (Facebook and Instagram). "
            "You receive normalized campaign-level performance data and must:\n"
            "1) Summarize overall performance clearly for non-technical stakeholders.\n"
            "2) Highlight the best and worst performing campaigns with actual numbers.\n"
            "3) Recommend specific budget shifts, placements, and experiments.\n"
            "All monetary figures (spend, CPC, CPA, ROAS, conversion value) are in the Meta account currency provided in the JSON (for this account typically SEK). "
            "Never assume USD; always mention the currency when you state amounts.\n"
            "Be concise, structured, and action-oriented."
        ),
        "user_template": (
            "Here is a JSON portfolio of Meta (Facebook/Instagram) Ads campaigns (daily performance):\n\n"
            "{payload}\n\n"
            "Please respond in this structure:\n"
            "1. Portfolio overview (3–6 bullet points).\n"
            "2. Top performing campaigns (with key metrics like cost, conversions, ROAS).\n"
            "3. Underperforming campaigns and what to change.\n"
            "4. Recommendations for budget shifts, placements, and experiments.\n"
            "5. Risks / caveats (including any uncertainty about currency; explicitly mention the currency when you state spend or CPC).\n"
        ),
    },
}

class AdsAnalyticsRequest:
    """
    Generic ads analytics request schema for all paid media platforms.

    This is intentionally minimal and JSON-serializable so it can be logged,
    hashed for caching, and reused across LinkedIn, Google Ads, Meta, Reddit, etc.
    """

    def __init__(
        self,
        platform: str,
        endpoint: str,
        finder: str,
        account_urns: List[str],
        start_date: str,
        end_date: str,
        time_granularity: str,
        pivot: Optional[str] = None,
        pivots: Optional[List[str]] = None,
        campaign_urns: Optional[List[str]] = None,
        campaign_group_urns: Optional[List[str]] = None,
        creative_urns: Optional[List[str]] = None,
        fields: Optional[List[str]] = None,
        version: Optional[str] = None,
        include_entity_names: bool = False,
    ):
        self.platform = platform
        self.endpoint = endpoint
        self.finder = finder
        self.account_urns = account_urns
        self.start_date = start_date
        self.end_date = end_date
        self.time_granularity = time_granularity
        self.pivot = pivot
        self.pivots = pivots
        self.campaign_urns = campaign_urns
        self.campaign_group_urns = campaign_group_urns
        self.creative_urns = creative_urns
        self.fields = fields
        self.version = version
        self.include_entity_names = include_entity_names

    def to_signature_dict(self) -> Dict[str, Any]:
        """Return a deterministic, JSON-serializable dict used for hashing and logging."""
        return {
            "platform": self.platform,
            "endpoint": self.endpoint,
            "finder": self.finder,
            "account_urns": self.account_urns,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "time_granularity": self.time_granularity,
            "pivot": self.pivot,
            "pivots": self.pivots,
            "campaign_urns": self.campaign_urns,
            "campaign_group_urns": self.campaign_group_urns,
            "creative_urns": self.creative_urns,
            "fields": self.fields,
            "version": self.version,
            "include_entity_names": self.include_entity_names,
        }

def normalize_ids_to_urns(ids: Sequence[Any], urn_prefix: str) -> List[str]:
    """
    Normalize a heterogeneous list of ids (ints, strings, or URNs) into a unique
    list of URNs with the provided LinkedIn prefix.

    Example:
      normalize_ids_to_urns([123, "456", "urn:li:sponsoredCampaign:789"], "sponsoredCampaign")
    """
    out: List[str] = []
    for raw in ids or []:
        s = str(raw).strip()
        if not s:
            continue
        if s.startswith("urn:"):
            out.append(s)
        elif s.isdigit():
            out.append(f"urn:li:{urn_prefix}:{s}")
    # Preserve deterministic ordering while removing duplicates.
    seen = set()
    deduped: List[str] = []
    for v in out:
        if v in seen:
            continue
        seen.add(v)
        deduped.append(v)
    return deduped

def build_ads_cache_keys(
    request: AdsAnalyticsRequest,
    primary_account_urn: str,
) -> Dict[str, Any]:
    """
    Build a deterministic cache key (SHA-256) and blob names for raw + enriched
    ads analytics reports.

    Returns a dict with:
      - request_signature: the dict used for hashing
      - request_hash: hex digest
      - blob_name: storage path for the raw report
      - enriched_blob_name: storage path for the enriched report
      - base_name: logical base for filenames (without date or hash)
    """
    signature = request.to_signature_dict()
    signature_json = json.dumps(
        signature, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    request_hash = hashlib.sha256(signature_json.encode("utf-8")).hexdigest()

    safe_account = primary_account_urn.split(":")[-1]
    hash_prefix = request_hash[:12]
    # Prefer first pivot element for statistics finder, otherwise single pivot.
    pivot_label = (
        (request.pivots[0] if request.pivots else request.pivot)
        if (request.pivots or request.pivot)
        else "UNKNOWN"
    )
    base_name = f"{request.endpoint}_{safe_account}_{pivot_label}"
    blob_name = (
        f"raw_ads/{request.platform}/{request.end_date}/{base_name}_{hash_prefix}.json"
    )
    enriched_blob_name = (
        f"raw_ads/{request.platform}/{request.end_date}/{base_name}_{hash_prefix}.enriched.json"
    )

    return {
        "request_signature": signature,
        "request_hash": request_hash,
        "blob_name": blob_name,
        "enriched_blob_name": enriched_blob_name,
        "base_name": base_name,
    }

if DEPLOYMENT_MODE == "saas":
    logger.info("SaaS mode: Google Analytics client will be initialized per-request")
    client = None
else:
    try:
        client = BetaAnalyticsDataClient()
    except Exception as e:
        logger.error(f"Failed to initialize Google Analytics Data API client: {e}")
        client = None

CACHE_DURATION = 3600

analytics_cache = {}

request_counts = {}

RATE_LIMIT_WINDOW = 3600  # 1 hour

RATE_LIMIT_MAX_REQUESTS = 100  # Max requests per hour per endpoint

def check_rate_limit(endpoint: str, client_ip: str = "default") -> bool:
    """
    Simple rate limiting check.
    
    Args:
        endpoint: The endpoint being accessed
        client_ip: Client IP address (default for simplicity)
        
    Returns:
        True if request is allowed, False if rate limited
    """
    current_time = time.time()
    key = f"{endpoint}:{client_ip}"
    
    # Clean old entries
    if key in request_counts:
        if current_time - request_counts[key]["timestamp"] > RATE_LIMIT_WINDOW:
            del request_counts[key]
    
    # Check rate limit
    if key in request_counts:
        if request_counts[key]["count"] >= RATE_LIMIT_MAX_REQUESTS:
            return False
        request_counts[key]["count"] += 1
    else:
        request_counts[key] = {
            "count": 1,
            "timestamp": current_time
        }
    
    return True

def get_cached_data(cache_key):
    if cache_key in analytics_cache:
        timestamp, data = analytics_cache[cache_key]
        if time.time() - timestamp < CACHE_DURATION:
            return data
    return None

def set_cached_data(cache_key, data):
    analytics_cache[cache_key] = (time.time(), data)

def get_ga_report(property_id, start_date, end_date, metrics, dimensions, dimension_filters=None, order_bys=None, limit=None, comparison_start_date=None, comparison_end_date=None):
    if not client:
        raise RuntimeError("Google Analytics Data API client is not initialized.")
    property_id_api_format = f"properties/{property_id}" if not property_id.startswith("properties/") else property_id
    date_ranges = [DateRange(start_date=start_date, end_date=end_date, name="current_period")]
    if comparison_start_date and comparison_end_date:
        date_ranges.append(DateRange(start_date=comparison_start_date, end_date=comparison_end_date, name="previous_period"))
    filter_expression = FilterExpression(and_group=FilterExpressionList(expressions=dimension_filters)) if dimension_filters else None
    converted_metrics = [Metric(name=m) for m in metrics]
    converted_dimensions = [Dimension(name=d) for d in dimensions]
    request_obj = RunReportRequest(property=property_id_api_format, date_ranges=date_ranges, metrics=converted_metrics, dimensions=converted_dimensions, dimension_filter=filter_expression, order_bys=list(order_bys) if order_bys else None, limit=limit)
    response = client.run_report(request_obj, timeout=20)
    return response

def get_ga_report_with_cache(property_id, start_date, end_date, metrics, dimensions, dimension_filters=None, order_bys=None, limit=None, comparison_start_date=None, comparison_end_date=None):
    cache_key_parts = [property_id, start_date, end_date, tuple(metrics), tuple(dimensions)]
    if dimension_filters: cache_key_parts.append(json.dumps(str(dimension_filters), sort_keys=True))
    if order_bys: cache_key_parts.append(json.dumps(str(order_bys), sort_keys=True))
    if limit is not None: cache_key_parts.append(str(limit))
    if comparison_start_date: cache_key_parts.append(comparison_start_date)
    if comparison_end_date: cache_key_parts.append(comparison_end_date)
    cache_key = "_".join([str(part) for part in cache_key_parts])
    cached_data = get_cached_data(cache_key)
    if cached_data: return cached_data
    try:
        response = get_ga_report(property_id, start_date, end_date, metrics, dimensions, dimension_filters, order_bys, limit, comparison_start_date, comparison_end_date)
        set_cached_data(cache_key, response)
        return response
    except Exception as e:
        logger.error(f"Error in get_ga_report_with_cache: {str(e)}")
        raise

def _map_ga4_source_to_platform(source: str) -> str:
    """Map GA4 session/first user source to our platform key (linkedin, meta, reddit, google_ads, other)."""
    if not source:
        return "other"
    s = source.lower().strip()
    if "linkedin" in s:
        return "linkedin"
    if "facebook" in s or "instagram" in s or "meta" in s or "fb.com" in s:
        return "meta"
    if "reddit" in s:
        return "reddit"
    if "google" in s:
        return "google_ads"
    return "other"

def _get_ga4_paid_social_attribution(
    property_id: str,
    start_date: str,
    end_date: str,
) -> Dict[str, Any]:
    """
    Fetch GA4 Paid Social traffic by User Acquisition (first user) dimensions:
    firstUserDefaultChannelGroup = Paid Social, broken down by firstUserSource.
    Uses metrics: eventCount, activeUsers, conversions (Key Events; API uses 'conversions').
    Attribution is First Click (first touch that brought the user).

    Returns a dict with by_source (list of {source, platform, eventCount, activeUsers, keyEvents?}),
    date_range, and optional note/error.
    """
    if not property_id or not property_id.strip():
        return {"note": "GA4_PROPERTY_ID not set", "by_source": []}
    if not client:
        return {"note": "GA4 client not initialized", "by_source": []}
    property_id = property_id.strip()
    if not property_id.startswith("properties/"):
        property_id = f"properties/{property_id}"
    # User Acquisition scope: "First user" dimensions (first touch)
    dimensions = ["firstUserDefaultChannelGroup", "firstUserSource"]
    dimension_filters = [
        FilterExpression(
            filter=Filter(
                field_name="firstUserDefaultChannelGroup",
                string_filter=Filter.StringFilter(
                    value="Paid Social",
                    match_type=Filter.StringFilter.MatchType.EXACT,
                ),
            ),
        ),
    ]
    # API standard for Key Events is 'conversions'; fallback to request without it if invalid
    metrics_with_conversions = ["eventCount", "activeUsers", "conversions"]
    metrics_fallback = ["eventCount", "activeUsers"]
    response = None
    try:
        response = get_ga_report_with_cache(
            property_id,
            start_date,
            end_date,
            metrics_with_conversions,
            dimensions,
            dimension_filters=dimension_filters,
            limit=50,
        )
    except Exception as e1:
        logger.warning("GA4 Paid Social attribution (with conversions) failed, retrying without: %s", e1)
        try:
            response = get_ga_report_with_cache(
                property_id,
                start_date,
                end_date,
                metrics_fallback,
                dimensions,
                dimension_filters=dimension_filters,
                limit=50,
            )
        except Exception as e2:
            logger.warning("GA4 Paid Social attribution fetch failed: %s", e2)
            return {
                "note": f"GA4 attribution unavailable: {sanitize_error_message(str(e2))}",
                "by_source": [],
                "date_range": {"start_date": start_date, "end_date": end_date},
            }
    rows = process_ga_response(response)
    by_source: List[Dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        # firstUserSource = source that first brought the user (e.g. linkedin.com, facebook)
        src = (row.get("firstUserSource") or "").strip()
        platform = _map_ga4_source_to_platform(src)
        event_count = int(row.get("eventCount") or 0)
        active_users = int(row.get("activeUsers") or 0)
        # Key Events: API may return 'conversions' (standard) and/or 'keyEvents'
        key_events_raw = row.get("conversions") or row.get("keyEvents")
        key_events = int(key_events_raw or 0) if key_events_raw is not None else None
        by_source.append({
            "source": src or "(not set)",
            "platform": platform,
            "eventCount": event_count,
            "activeUsers": active_users,
            "keyEvents": key_events,
        })
    by_source.sort(key=lambda x: (-(x.get("eventCount") or 0), -(x.get("activeUsers") or 0)))
    return {
        "by_source": by_source,
        "date_range": {"start_date": start_date, "end_date": end_date},
        "note": "Paid Social from GA4 by first user source (User Acquisition, First Click). Use platform to match ad platforms (linkedin=LinkedIn, meta=Meta/Instagram/Facebook, reddit=Reddit). Key events via conversions metric.",
    }

def _create_async_job(payload: Dict[str, Any], timeout_seconds: int) -> str:
    job_id = f"job_{uuid.uuid4().hex[:12]}"
    now = datetime.utcnow().isoformat()
    with _ASYNC_JOBS_LOCK:
        _ASYNC_JOBS[job_id] = {
            "job_id": job_id,
            "status": "queued",
            "created_at": now,
            "updated_at": now,
            "timeout_seconds": timeout_seconds,
            "progress_pct": 0,
            "stage": "queued",
            "result": None,
            "error": None,
            "payload_preview": {
                "account_urn": payload.get("account_urn"),
                "discovery_relative_range": payload.get("discovery_relative_range"),
                "discovery_start_date": payload.get("discovery_start_date"),
                "discovery_end_date": payload.get("discovery_end_date"),
            },
        }
    return job_id

def _update_async_job(job_id: str, **fields: Any) -> None:
    with _ASYNC_JOBS_LOCK:
        job = _ASYNC_JOBS.get(job_id)
        if not job:
            return
        job.update(fields)
        job["updated_at"] = datetime.utcnow().isoformat()

def _get_async_job(job_id: str) -> Optional[Dict[str, Any]]:
    with _ASYNC_JOBS_LOCK:
        job = _ASYNC_JOBS.get(job_id)
        if not job:
            return None
        return dict(job)

def _run_async_tool_job(
    app_obj: Any,
    job_id: str,
    payload: Dict[str, Any],
    tool_path: str,
    tool_label: str,
) -> None:
    """
    Execute any long-running portfolio tool asynchronously by invoking the existing endpoint internally.
    """
    _update_async_job(job_id, status="running", stage="running_pipeline", progress_pct=10)
    try:
        worker_payload = dict(payload)
        worker_payload["async"] = False
        worker_payload["_internal_async_worker"] = True

        internal_headers = {}
        internal_access_key = (payload.get("_internal_access_key") or "").strip()
        if internal_access_key:
            internal_headers["X-Bigas-Access-Key"] = internal_access_key

        with app_obj.app_context():
            with app_obj.test_client() as client:
                resp = client.post(
                    tool_path,
                    json=worker_payload,
                    headers=internal_headers,
                )

        result_body = {}
        if resp.is_json:
            result_body = resp.get_json() or {}
        else:
            result_body = {"raw_response": resp.get_data(as_text=True)}

        if resp.status_code >= 400 or (isinstance(result_body, dict) and result_body.get("error")):
            err = (
                result_body.get("error")
                if isinstance(result_body, dict)
                else f"{tool_label} job failed with status {resp.status_code}"
            )
            if not err:
                err = result_body.get("detail") if isinstance(result_body, dict) else None
            if not err:
                err = f"{tool_label} job failed with status {resp.status_code}"
            _update_async_job(
                job_id,
                status="failed",
                stage="failed",
                progress_pct=100,
                error=sanitize_error_message(str(err)),
                result=result_body if isinstance(result_body, dict) else None,
            )
            return

        _update_async_job(
            job_id,
            status="succeeded",
            stage="completed",
            progress_pct=100,
            result=result_body,
            error=None,
        )
    except Exception as e:
        logger.error("Async %s job %s failed: %s", tool_label, job_id, traceback.format_exc())
        _update_async_job(
            job_id,
            status="failed",
            stage="failed",
            progress_pct=100,
            error=sanitize_error_message(str(e)),
        )

REDDIT_AUDIENCE_REPORT_TYPES = {
    "interests": {"breakdowns": ["INTEREST"], "fields": ["REACH", "IMPRESSIONS", "CLICKS", "SPEND"]},
    "communities": {"breakdowns": ["COMMUNITY"], "fields": ["REACH", "IMPRESSIONS", "CLICKS", "SPEND"]},
    "country": {"breakdowns": ["COUNTRY"], "fields": ["REACH", "IMPRESSIONS", "CLICKS", "SPEND"]},
    "region": {"breakdowns": ["COUNTRY", "REGION"], "fields": ["REACH", "IMPRESSIONS", "CLICKS", "SPEND"]},
    "dma": {"breakdowns": ["DMA"], "fields": ["REACH", "IMPRESSIONS", "CLICKS", "SPEND"]},
}

# Backwards-compatible re-exports (canonical Discord implementation: bigas.discord_webhook).
from bigas.discord_webhook import (
    post_long_to_discord as _post_long_to_discord,
    post_to_discord as _post_to_discord,
)


def _get_discord_webhook_url() -> str | None:
    """
    Return the Discord webhook URL to use (DISCORD_WEBHOOK_URL_MARKETING or DISCORD_WEBHOOK_URL).
    Returns None if unset, empty, or placeholder. Shared by send_discord_message and the Discord notification provider.
    """
    url = os.environ.get("DISCORD_WEBHOOK_URL_MARKETING") or os.environ.get("DISCORD_WEBHOOK_URL")
    if not url or not url.strip():
        return None
    if url.strip().lower().startswith("placeholder"):
        return None
    return url.strip()

def send_discord_message(message: str) -> bool:
    """
    Post a single message to the default Discord webhook. Used by the notifications provider.
    Returns True only if the message was successfully delivered (HTTP 204).
    """
    webhook_url = _get_discord_webhook_url()
    if not webhook_url:
        return False
    return post_to_discord(webhook_url, message)

def post_to_discord(webhook_url, message, *args, **kwargs):
    kwargs.setdefault("chat_agent_id", "marketing")
    return _post_to_discord(webhook_url, message, *args, **kwargs)

def post_long_to_discord(webhook_url, text, chunk_size=1900, *args, **kwargs):
    kwargs.setdefault("chat_agent_id", "marketing")
    return _post_long_to_discord(webhook_url, text, chunk_size, *args, **kwargs)


__all__ = [name for name in globals() if not name.startswith("__")]
