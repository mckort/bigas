"""
Marketing HTTP and MCP tool routes split by integration area.
"""
import threading  # noqa: F401 — tests monkeypatch endpoints.threading.Thread

from bigas.resources.marketing.endpoints._common import marketing_bp
from bigas.resources.marketing.endpoints.reports import (
    analyze_page_content,
    get_manifest,
    weekly_analytics_report,
)
from bigas.resources.marketing.endpoints._common import (
    _get_discord_webhook_url,
    post_long_to_discord,
    post_to_discord,
    send_discord_message,
)
from bigas.resources.marketing.service import MarketingAnalyticsService
from bigas.llm.factory import get_llm_client, resolve_marketing_model

from bigas.resources.marketing.endpoints import (  # noqa: F401
    cross_platform,
    ga4,
    google_ads,
    linkedin,
    meta,
    reddit,
    reports,
)

__all__ = [
    "marketing_bp",
    "threading",
    "get_manifest",
    "weekly_analytics_report",
    "analyze_page_content",
    "send_discord_message",
    "post_to_discord",
    "post_long_to_discord",
    "_get_discord_webhook_url",
    "MarketingAnalyticsService",
    "get_llm_client",
    "resolve_marketing_model",
]
