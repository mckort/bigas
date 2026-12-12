"""Marketing MCP routes: reports."""
from bigas.resources.marketing.endpoints._common import *

def _run_weekly_analytics_job(app_obj: Any, job_id: str, payload: Dict[str, Any]) -> None:
    _run_async_tool_job(
        app_obj=app_obj,
        job_id=job_id,
        payload=payload,
        tool_path="/mcp/tools/weekly_analytics_report",
        tool_label="Weekly analytics report",
    )

def get_manifest():
    """Returns the manifest for the marketing tools."""
    from bigas.resources.marketing.passorfund_case_blog import passorfund_mcp_configured

    tools = [
            {
                "name": "lookup_board_releases",
                "description": (
                    "Required before opening a ACME pull request. Returns pr_base "
                    "(current unreleased staging-x.y.z), forbidden_pr_bases "
                    "(released or PR-locked cuts — never open or push there), and "
                    "releases[].released / releases[].pr_locked. Use pr_base. Ignore "
                    "ticket fix_version when that version is released or pr_locked, "
                    "unless the PR is a labeled hotfix. Do not guess from git "
                    "staging-* branches or the current checkout. If this tool is "
                    "unavailable, fail closed with `gh release list` instead of "
                    "targeting a released or PR-locked branch."
                ),
                "path": "/mcp/tools/lookup_board_releases",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Board project key, e.g. ACME or BIG.",
                        },
                    },
                    "required": ["project_key"],
                },
            },
            {
                "name": "publish_passorfund_case_blog",
                "description": (
                    "Biweekly Cloud Scheduler job: take the latest published Pass or Fund "
                    "case, load the full deal memo via authenticated ACME MCP (Pass or Fund "
                    "workspace), open a ACME content PR updating /passorfund + /blog, open a "
                    "companion PoF allowlist PR, and Discord-notify for deploy. No public API. "
                    "Body every_n_weeks=2 (epoch 2026-12-04). force=true bypasses cadence; "
                    "dry_run=true previews without opening PRs."
                ),
                "path": "/mcp/tools/publish_passorfund_case_blog",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "every_n_weeks": {
                            "type": "integer",
                            "default": 2,
                            "description": "Run only every N weeks from 2026-12-04 (Stockholm).",
                        },
                        "force": {
                            "type": "boolean",
                            "default": False,
                            "description": "Ignore cadence gate and run now.",
                        },
                        "dry_run": {
                            "type": "boolean",
                            "default": False,
                            "description": "Fetch + build preview without opening PRs.",
                        },
                        "slug": {
                            "type": "string",
                            "description": "Optional Pass or Fund article slug override.",
                        },
                        "post_to_discord": {
                            "type": "boolean",
                            "default": True,
                        },
                        "update_pof_allowlist": {
                            "type": "boolean",
                            "default": True,
                            "description": "Also open the companion pass-or-fund allowlist PR.",
                        },
                    },
                },
            },
            {"name": "fetch_analytics_report", "description": "Fetches a standard Google Analytics report.", "path": "/mcp/tools/fetch_analytics_report", "method": "POST"},
            {"name": "fetch_custom_report", "description": "Fetches a custom Google Analytics report with specific dimensions and metrics.", "path": "/mcp/tools/fetch_custom_report", "method": "POST"},
            {"name": "ask_analytics_question", "description": "Fetch a factual GA4 metric or breakdown only (sessions, users, sources, landing pages, event counts). Requires 'question' as a specific data question, e.g. 'Sessions last 28 days by sessionDefaultChannelGroup'. Optional 'project_key' (ACME, WAYW, BIG, REM, SHOP, ADVA, DEED) selects which site's GA4 property. Do not use this for strategy, SEO ideas, or 'how do we grow traffic' — gather numbers here, then write the plan yourself. Empty results are a valid finding (the event/metric is missing), not an error. Does not post to Discord.", "path": "/mcp/tools/ask_analytics_question", "method": "POST", "parameters": {"type": "object", "properties": {"question": {"type": "string", "description": "Factual GA4 question only, e.g. 'Sessions last 28 days' or 'outbound_store_click events last 7 days'. Not strategy or recommendations."}, "project_key": {"type": "string", "description": "Jira project key to select the GA4 property (e.g. SHOP, ACME)."}}, "required": ["question"]}},
            {"name": "analyze_trends", "description": "Trend analysis for a metric/date range. Set post_to_discord true to also post to the marketing Discord channel (default false).", "path": "/mcp/tools/analyze_trends", "method": "POST", "parameters": {"type": "object", "properties": {"metric": {"type": "string", "description": "Single GA4 metric, e.g. activeUsers or sessions"}, "metrics": {"type": "array", "items": {"type": "string"}, "description": "GA4 metrics (used if metric is omitted)"}, "dimensions": {"type": "array", "items": {"type": "string"}, "description": "GA4 dimensions", "default": ["country"]}, "date_range": {"type": "string", "enum": ["last_7_days", "last_30_days"], "default": "last_30_days"}, "post_to_discord": {"type": "boolean", "description": "Post the trend summary to Discord", "default": False}}}},
            {"name": "weekly_analytics_report", "description": "Full weekly GA4 report → Discord. Slow (several minutes). For MCP clients, prefer weekly_analytics_report_async.", "path": "/mcp/tools/weekly_analytics_report", "method": "POST", "parameters": {"type": "object", "properties": {"async": {"type": "boolean", "description": "If true, return job_id immediately and run in the background", "default": False}, "timeout_seconds": {"type": "integer", "default": 600, "minimum": 10, "maximum": 900}}}},
            {"name": "weekly_analytics_report_async", "description": "Async weekly GA4 report. Returns job_id immediately; poll with get_job_status and get_job_result.", "path": "/mcp/tools/weekly_analytics_report_async", "method": "POST", "parameters": {"type": "object", "properties": {"timeout_seconds": {"type": "integer", "default": 600, "minimum": 10, "maximum": 900}}}},
            {"name": "get_stored_reports", "description": "Retrieves a list of all available stored weekly reports.", "path": "/mcp/tools/get_stored_reports", "method": "GET"},
            {"name": "get_latest_report", "description": "Retrieves the most recent weekly analytics report with summary.", "path": "/mcp/tools/get_latest_report", "method": "GET"},
            {"name": "analyze_underperforming_pages", "description": "Analyzes underperforming pages from stored reports and generates AI-powered improvement suggestions.", "path": "/mcp/tools/analyze_underperforming_pages", "method": "POST"},
            {"name": "cleanup_old_reports", "description": "Cleans up old weekly reports to manage storage costs.", "path": "/mcp/tools/cleanup_old_reports", "method": "POST"},
            {"name": "linkedin_ads_health_check", "description": "Smoke test LinkedIn Ads API access by listing ad accounts.", "path": "/mcp/tools/linkedin_ads_health_check", "method": "GET"},
            {"name": "google_ads_health_check", "description": "Smoke test Google Ads API access via ADC + developer token; lists accessible customer IDs.", "path": "/mcp/tools/google_ads_health_check", "method": "GET"},
            {"name": "fetch_google_ads_recommendations", "description": "Read-only Google Ads Recommendations (Optimization Score suggestions): active recommendations with type, campaign, impact, and optimization score/uplift. Does not apply or dismiss.", "path": "/mcp/tools/fetch_google_ads_recommendations", "method": "POST", "parameters": {"type": "object", "properties": {"customer_id": {"type": "string"}, "login_customer_id": {"type": "string"}, "include_dismissed": {"type": "boolean", "default": False}, "recommendation_types": {"type": "array", "items": {"type": "string"}, "description": "Optional GAQL enum names, e.g. KEYWORD, CAMPAIGN_BUDGET"}, "include_optimization_score": {"type": "boolean", "default": True}}}},
            {"name": "fetch_linkedin_ad_analytics_report", "description": "Fetch LinkedIn adAnalytics and store raw data in GCS. Supports explicit date range via start_date/end_date or relative_range.", "path": "/mcp/tools/fetch_linkedin_ad_analytics_report", "method": "POST", "parameters": {"type": "object", "properties": {"account_urn": {"type": "string"}, "start_date": {"type": "string", "description": "YYYY-MM-DD"}, "end_date": {"type": "string", "description": "YYYY-MM-DD"}, "relative_range": {"type": "string", "enum": ["LAST_DAY", "LAST_7_DAYS", "LAST_30_DAYS"]}, "time_granularity": {"type": "string", "enum": ["DAILY", "MONTHLY", "ALL"], "default": "DAILY"}, "pivot": {"type": "string", "default": "ACCOUNT"}, "pivots": {"type": "array", "items": {"type": "string"}}, "store_raw": {"type": "boolean", "default": True}, "force_refresh": {"type": "boolean", "default": False}, "include_entity_names": {"type": "boolean", "default": False}}}},
            {"name": "linkedin_exchange_code", "description": "Exchange a LinkedIn OAuth authorization code for refresh token (does not log the code).", "path": "/mcp/tools/linkedin_exchange_code", "method": "POST"},
            {"name": "reddit_exchange_code", "description": "Exchange a Reddit OAuth authorization code for refresh token (does not log the code).", "path": "/mcp/tools/reddit_exchange_code", "method": "POST"},
            {"name": "fetch_reddit_ad_analytics_report", "description": "Fetch Reddit Ads performance report and store raw + enriched in GCS.", "path": "/mcp/tools/fetch_reddit_ad_analytics_report", "method": "POST"},
            {"name": "fetch_reddit_audience_report", "description": "Fetch Reddit Ads audience report: interests, communities, country, region, or DMA (reach and metrics per segment).", "path": "/mcp/tools/fetch_reddit_audience_report", "method": "POST", "parameters": {"type": "object", "properties": {"account_id": {"type": "string", "description": "Reddit ad account ID. Optional if REDDIT_AD_ACCOUNT_ID is configured."}, "report_type": {"type": "string", "enum": ["interests", "communities", "country", "region", "dma"], "description": "Audience report type (required)."}, "start_date": {"type": "string", "description": "YYYY-MM-DD"}, "end_date": {"type": "string", "description": "YYYY-MM-DD"}, "relative_range": {"type": "string", "enum": ["LAST_7_DAYS", "LAST_30_DAYS"]}, "campaign_id": {"type": "string", "description": "Optional campaign ID for campaign-scoped audience fetch."}, "store_raw": {"type": "boolean", "default": False}, "include_raw_response": {"type": "boolean", "default": False}}, "required": ["report_type"]}},
            {"name": "summarize_reddit_ad_analytics", "description": "Summarize Reddit ads from enriched GCS blob; post to Discord.", "path": "/mcp/tools/summarize_reddit_ad_analytics", "method": "POST", "parameters": {"type": "object", "properties": {"enriched_storage_path": {"type": "string", "description": "GCS path to Reddit enriched blob (required). Example: raw_ads/reddit/2026-02-19/ad_performance_...enriched.json"}, "webhook_url": {"type": "string", "description": "Optional Discord webhook URL override"}, "llm_model": {"type": "string", "description": "Optional. When omitted: BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model."}, "sample_limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 200}}, "required": ["enriched_storage_path"]}},
            {"name": "run_reddit_portfolio_report", "description": "One-command Reddit ads: fetch report, summarize, post to Discord. Supports async mode for MCP clients with short timeouts.", "path": "/mcp/tools/run_reddit_portfolio_report", "method": "POST", "parameters": {"type": "object", "properties": {"account_id": {"type": "string"}, "relative_range": {"type": "string", "enum": ["LAST_7_DAYS", "LAST_30_DAYS"], "default": "LAST_7_DAYS"}, "start_date": {"type": "string", "description": "YYYY-MM-DD"}, "end_date": {"type": "string", "description": "YYYY-MM-DD"}, "include_audience": {"type": "boolean", "default": True}, "post_to_discord": {"type": "boolean", "default": True}, "async": {"type": "boolean", "default": False}, "timeout_seconds": {"type": "integer", "default": 300, "minimum": 10, "maximum": 900}}}},
            {"name": "run_reddit_portfolio_report_async", "description": "Async Reddit portfolio report. Returns job_id immediately; poll with get_job_status and get_job_result.", "path": "/mcp/tools/run_reddit_portfolio_report_async", "method": "POST", "parameters": {"type": "object", "properties": {"account_id": {"type": "string"}, "relative_range": {"type": "string", "enum": ["LAST_7_DAYS", "LAST_30_DAYS"], "default": "LAST_7_DAYS"}, "start_date": {"type": "string", "description": "YYYY-MM-DD"}, "end_date": {"type": "string", "description": "YYYY-MM-DD"}, "include_audience": {"type": "boolean", "default": True}, "timeout_seconds": {"type": "integer", "default": 300, "minimum": 10, "maximum": 900}}}},
            {"name": "run_linkedin_portfolio_report", "description": "One-command LinkedIn portfolio: discover creatives, fetch demographics, summarize, post to Discord. Supports async mode for MCP clients with short timeouts.", "path": "/mcp/tools/run_linkedin_portfolio_report", "method": "POST", "parameters": {"type": "object", "properties": {"account_urn": {"type": "string"}, "discovery_relative_range": {"type": "string", "enum": ["LAST_7_DAYS", "LAST_30_DAYS", "LAST_90_DAYS"], "default": "LAST_30_DAYS"}, "discovery_start_date": {"type": "string", "description": "YYYY-MM-DD"}, "discovery_end_date": {"type": "string", "description": "YYYY-MM-DD"}, "max_creatives_per_run": {"type": "integer", "default": 10}, "llm_model": {"type": "string", "description": "Optional. When omitted: BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model."}, "async": {"type": "boolean", "default": False}, "timeout_seconds": {"type": "integer", "default": 300, "minimum": 10, "maximum": 900}}}},
            {"name": "run_linkedin_portfolio_report_async", "description": "Async LinkedIn portfolio report. Returns job_id immediately; poll with get_job_status and get_job_result.", "path": "/mcp/tools/run_linkedin_portfolio_report_async", "method": "POST", "parameters": {"type": "object", "properties": {"account_urn": {"type": "string"}, "discovery_relative_range": {"type": "string", "enum": ["LAST_7_DAYS", "LAST_30_DAYS", "LAST_90_DAYS"], "default": "LAST_30_DAYS"}, "discovery_start_date": {"type": "string", "description": "YYYY-MM-DD"}, "discovery_end_date": {"type": "string", "description": "YYYY-MM-DD"}, "max_creatives_per_run": {"type": "integer", "default": 10}, "llm_model": {"type": "string", "description": "Optional. When omitted: BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model."}, "timeout_seconds": {"type": "integer", "default": 300, "minimum": 10, "maximum": 900}}}},
            {"name": "get_job_status", "description": "Poll async job status for long-running MCP tools.", "path": "/mcp/tools/get_job_status", "method": "POST", "parameters": {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"]}},
            {"name": "get_job_result", "description": "Fetch async job result for long-running MCP tools.", "path": "/mcp/tools/get_job_result", "method": "POST", "parameters": {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"]}},
            {"name": "run_google_ads_portfolio_report", "description": "One-command Google Ads portfolio: campaign/ad/audience-breakdown performance, summary, optional Discord. Supports async mode for MCP clients with short timeouts.", "path": "/mcp/tools/run_google_ads_portfolio_report", "method": "POST", "parameters": {"type": "object", "properties": {"customer_id": {"type": "string"}, "login_customer_id": {"type": "string"}, "report_level": {"type": "string", "enum": ["campaign", "ad", "audience_breakdown"], "default": "campaign"}, "breakdowns": {"type": "array", "items": {"type": "string"}}, "start_date": {"type": "string", "description": "YYYY-MM-DD"}, "end_date": {"type": "string", "description": "YYYY-MM-DD"}, "post_to_discord": {"type": "boolean", "default": False}, "llm_model": {"type": "string", "description": "Optional. When omitted: BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model."}, "async": {"type": "boolean", "default": False}, "timeout_seconds": {"type": "integer", "default": 300, "minimum": 10, "maximum": 900}}}},
            {"name": "run_google_ads_portfolio_report_async", "description": "Async Google Ads portfolio report. Returns job_id immediately; poll with get_job_status and get_job_result.", "path": "/mcp/tools/run_google_ads_portfolio_report_async", "method": "POST", "parameters": {"type": "object", "properties": {"customer_id": {"type": "string"}, "login_customer_id": {"type": "string"}, "report_level": {"type": "string", "enum": ["campaign", "ad", "audience_breakdown"], "default": "campaign"}, "breakdowns": {"type": "array", "items": {"type": "string"}}, "start_date": {"type": "string", "description": "YYYY-MM-DD"}, "end_date": {"type": "string", "description": "YYYY-MM-DD"}, "post_to_discord": {"type": "boolean", "default": False}, "llm_model": {"type": "string", "description": "Optional. When omitted: BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model."}, "timeout_seconds": {"type": "integer", "default": 300, "minimum": 10, "maximum": 900}}}},
            {"name": "run_meta_portfolio_report", "description": "One-command Meta (Facebook/Instagram) Ads campaign portfolio: daily performance, summary, optional Discord. Supports async mode for MCP clients with short timeouts.", "path": "/mcp/tools/run_meta_portfolio_report", "method": "POST", "parameters": {"type": "object", "properties": {"account_id": {"type": "string"}, "report_level": {"type": "string", "enum": ["campaign", "ad", "audience_breakdown"], "default": "campaign"}, "breakdowns": {"type": "array", "items": {"type": "string"}}, "include_targeting": {"type": "boolean", "default": False}, "start_date": {"type": "string", "description": "YYYY-MM-DD"}, "end_date": {"type": "string", "description": "YYYY-MM-DD"}, "post_to_discord": {"type": "boolean", "default": False}, "llm_model": {"type": "string", "description": "Optional. When omitted: BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model."}, "async": {"type": "boolean", "default": False}, "timeout_seconds": {"type": "integer", "default": 300, "minimum": 10, "maximum": 900}}}},
            {"name": "run_meta_portfolio_report_async", "description": "Async Meta portfolio report. Returns job_id immediately; poll with get_job_status and get_job_result.", "path": "/mcp/tools/run_meta_portfolio_report_async", "method": "POST", "parameters": {"type": "object", "properties": {"account_id": {"type": "string"}, "report_level": {"type": "string", "enum": ["campaign", "ad", "audience_breakdown"], "default": "campaign"}, "breakdowns": {"type": "array", "items": {"type": "string"}}, "include_targeting": {"type": "boolean", "default": False}, "start_date": {"type": "string", "description": "YYYY-MM-DD"}, "end_date": {"type": "string", "description": "YYYY-MM-DD"}, "post_to_discord": {"type": "boolean", "default": False}, "llm_model": {"type": "string", "description": "Optional. When omitted: BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model."}, "timeout_seconds": {"type": "integer", "default": 300, "minimum": 10, "maximum": 900}}}},
            {"name": "run_cross_platform_marketing_analysis", "description": "Run LinkedIn, Reddit, Google Ads, and Meta portfolio reports (default last 30 days), then AI comparison: summary, key data, budget recommendation; post to Discord. For long runs use run_cross_platform_marketing_analysis_async or set Cloud Run timeout to 900s.", "path": "/mcp/tools/run_cross_platform_marketing_analysis", "method": "POST"},
            {"name": "run_cross_platform_marketing_analysis_async", "description": "Async cross-platform report. Returns job_id immediately; poll with get_job_status and get_job_result. Use when sync would time out.", "path": "/mcp/tools/run_cross_platform_marketing_analysis_async", "method": "POST", "parameters": {"type": "object", "properties": {"relative_range": {"type": "string", "enum": ["LAST_7_DAYS", "LAST_30_DAYS", "LAST_90_DAYS"], "default": "LAST_30_DAYS"}, "account_urn": {"type": "string"}, "account_id": {"type": "string"}, "customer_id": {"type": "string"}, "meta_account_id": {"type": "string"}, "llm_model": {"type": "string"}, "timeout_seconds": {"type": "integer", "default": 900, "minimum": 60, "maximum": 3600}}}},
            {"name": "reddit_ads_health_check", "description": "Smoke test Reddit Ads API and list ad accounts (verify REDDIT_AD_ACCOUNT_ID).", "path": "/mcp/tools/reddit_ads_health_check", "method": "GET"},
        ]
    if not passorfund_mcp_configured():
        tools = [t for t in tools if t.get("name") != "publish_passorfund_case_blog"]
    return {
        "name": "Marketing Tools",
        "description": "Tools for Google Analytics reporting, natural language queries, trend analysis, and report storage.",
        "tools": tools,
    }

@marketing_bp.route('/mcp/tools/get_job_status', methods=['POST'])
def get_job_status():
    data = request.json or {}
    job_id = (data.get("job_id") or "").strip()
    if not job_id:
        return jsonify({"error": "job_id is required"}), 400

    job = _get_async_job(job_id)
    if not job:
        return jsonify({"error": "job not found"}), 404

    return jsonify(
        {
            "job_id": job["job_id"],
            "status": job["status"],
            "progress_pct": job.get("progress_pct", 0),
            "stage": job.get("stage", "unknown"),
            "updated_at": job.get("updated_at"),
            "error": job.get("error"),
            "result_available": bool(job.get("result")) and job.get("status") == "succeeded",
        }
    )

@marketing_bp.route('/mcp/tools/get_job_result', methods=['POST'])
def get_job_result():
    data = request.json or {}
    job_id = (data.get("job_id") or "").strip()
    if not job_id:
        return jsonify({"error": "job_id is required"}), 400

    job = _get_async_job(job_id)
    if not job:
        return jsonify({"error": "job not found"}), 404

    if job["status"] != "succeeded":
        return jsonify(
            {
                "job_id": job["job_id"],
                "status": job["status"],
                "error": job.get("error"),
                "result": job.get("result"),
            }
        )

    return jsonify(
        {
            "job_id": job["job_id"],
            "status": "succeeded",
            "result": job.get("result"),
        }
    )

@marketing_bp.route('/mcp/tools/weekly_analytics_report_async', methods=['POST'])
def weekly_analytics_report_async():
    data = request.get_json(silent=True)
    if data is None:
        data = {}
    is_valid, error_msg = validate_request_data(data)
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    timeout_seconds, timeout_error = parse_timeout_seconds(data, default=600)
    if timeout_error:
        return jsonify({"error": timeout_error}), 400

    app_obj = current_app._get_current_object()
    access_header = app_obj.config.get("BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key")
    request_key = (request.headers.get(access_header) or "").strip()
    if request_key:
        data["_internal_access_key"] = request_key
    job_id = _create_async_job(data, timeout_seconds=timeout_seconds)
    t = threading.Thread(
        target=_run_weekly_analytics_job,
        args=(app_obj, job_id, data),
        daemon=True,
    )
    t.start()
    return jsonify(
        {
            "status": "accepted",
            "job_id": job_id,
            "poll_after_seconds": 10,
            "timeout_seconds": timeout_seconds,
        }
    )

@marketing_bp.route('/mcp/tools/weekly_analytics_report', methods=['POST'])
def weekly_analytics_report():
    import os  # Import os at function level to avoid UnboundLocalError

    data = request.get_json(silent=True)
    if data is None:
        data = {}
    is_valid, error_msg = validate_request_data(data)
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    timeout_seconds, timeout_error = parse_timeout_seconds(data, default=600)
    if timeout_error:
        return jsonify({"error": timeout_error}), 400

    run_async = request_flag(data, "async", False) and not bool(data.get("_internal_async_worker", False))
    if run_async:
        app_obj = current_app._get_current_object()
        access_header = app_obj.config.get("BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key")
        request_key = (request.headers.get(access_header) or "").strip()
        if request_key:
            data["_internal_access_key"] = request_key
        job_id = _create_async_job(data, timeout_seconds=timeout_seconds)
        t = threading.Thread(
            target=_run_weekly_analytics_job,
            args=(app_obj, job_id, data),
            daemon=True,
        )
        t.start()
        return jsonify(
            {
                "status": "accepted",
                "job_id": job_id,
                "poll_after_seconds": 10,
                "timeout_seconds": timeout_seconds,
            }
        )
    
    # Check deployment mode
    deployment_mode = os.environ.get("DEPLOYMENT_MODE", "standalone")
    
    if deployment_mode == "saas":
        # In SaaS mode, get credentials from request payload
        request_data = request.get_json() or {}
        credentials = request_data.get("credentials", {})
        webhook_url = credentials.get("discord_webhook_url", "")
        property_id = credentials.get("ga4_property_id")
        
        if not property_id:
            return jsonify({"error": "GA4_PROPERTY_ID not provided in request credentials."}), 400
            
        # Override environment variables with SaaS credentials
        os.environ["GA4_PROPERTY_ID"] = str(property_id)
        if webhook_url:
            os.environ["DISCORD_WEBHOOK_URL_MARKETING"] = webhook_url
    else:
        # Standalone mode - use environment variables
        webhook_url = os.environ.get("DISCORD_WEBHOOK_URL_MARKETING") or os.environ.get("DISCORD_WEBHOOK_URL")
        if not webhook_url:
            return jsonify({"error": "DISCORD_WEBHOOK_URL_MARKETING not set."}), 500
        property_id = os.environ.get("GA4_PROPERTY_ID")
        if not property_id:
            return jsonify({"error": "GA4_PROPERTY_ID not set."}), 500
    
    # Only post initial Discord message if webhook URL is provided and valid
    should_post_to_discord = webhook_url and webhook_url.strip() and not webhook_url.startswith("placeholder") and webhook_url != "placeholder"
    if should_post_to_discord:
        post_to_discord(webhook_url, "# 📊 Weekly Analytics Report on its way...")
    
    questions = [
      "What are the key trends in our website performance over the last 30 days, including user growth, session patterns, and any significant changes?",
      "What are the primary traffic sources (e.g., organic search, direct, referral, paid search, social, email) contributing to total sessions, and what is their respective share?",
      "What is the average session duration and pages per session across all users?",
      "Which pages are the most visited, and how do they contribute to conversions (e.g., product pages, category pages, blog posts)?",
      "Which pages or sections (e.g., blog, product pages, landing pages) drive the most engagement (e.g., time on page, low bounce rate)?",
      "Are there underperforming pages with high traffic but low conversions?",
      "How do blog posts or content pages contribute to conversions (e.g., assisted conversions, last-click conversions)?",
      "Where are new visitors coming from?"
    ]
    
    # Map questions to template keys for robust, deterministic analytics
    question_to_template = {
        questions[0]: "trend_analysis",  # Special handling for trend analysis
        questions[1]: "traffic_sources",
        questions[2]: "session_quality", 
        questions[3]: "top_pages_conversions",
        questions[4]: "engagement_pages",
        questions[5]: "underperforming_pages",
        questions[6]: "blog_conversion",
        questions[7]: "new_visitor_sources"
    }
    
    service = MarketingAnalyticsService(OPENAI_API_KEY)
    
    full_report = ""
    report_data = {
        "questions": [],
        "summary": "",
        "generated_at": datetime.now().isoformat(),
        "total_questions": len(questions)
    }

    # Get the current property ID (could be from SaaS request or environment)
    current_property_id = os.environ.get("GA4_PROPERTY_ID")
    
    for idx, q in enumerate(questions, 1):
        logger.info(f"Processing question {idx}/{len(questions)}: {q}")
        try:
            template_key = question_to_template[q]
            # Use template-driven approach for reliability
            if template_key == "traffic_sources":
                answer = service.answer_traffic_sources()
                raw_data = None  # Traffic sources doesn't need raw data
            elif template_key == "trend_analysis":
                # Special handling for trend analysis using service - use current property ID
                result = service.trend_analysis_service.get_weekly_trend_analysis(current_property_id)
                answer = result["ai_insights"]
                raw_data = result.get("data", {})  # Store trend data
            else:
                # For other templates, use the template service with OpenAI summarization - use current property ID
                raw_data = service.template_service.run_template_query(template_key, current_property_id)
                answer = service.marketing_llm_service.format_response_obj(raw_data, q)
            
            # Special handling for underperforming pages: scrape and analyze the page content
            page_content_analysis = None
            underperforming_page_url = None
            max_sessions = 0
            underperforming_metrics_snapshot = ""
            
            if template_key == "underperforming_pages" and raw_data:
                try:
                    print(f"🔍 Processing underperforming pages data for scraping")
                    # Extract the most underperforming page from raw_data
                    
                    # Look for page data in raw_data
                    if isinstance(raw_data, dict) and "rows" in raw_data:
                        print(f"🔍 Found {len(raw_data['rows'])} rows in raw_data")
                        # Build a small metrics snapshot for Discord (top pages by sessions)
                        try:
                            snapshot_rows = sorted(
                                raw_data["rows"],
                                key=lambda r: int((r.get("metric_values") or ["0"])[0] or 0),
                                reverse=True,
                            )[:5]
                            snapshot_lines = []
                            for r in snapshot_rows:
                                metric_values = r.get("metric_values", []) or []
                                dimension_values = r.get("dimension_values", []) or []
                                if len(metric_values) >= 2 and len(dimension_values) >= 2:
                                    sessions = int(metric_values[0])
                                    key_events = int(metric_values[1])
                                    page_path = dimension_values[0]
                                    hostname = dimension_values[1]
                                    page_url = f"https://{hostname}{page_path}" if (hostname and page_path) else (page_path or "")
                                    per_100 = (key_events / sessions * 100) if sessions else 0
                                    snapshot_lines.append(f"- {page_url} — {sessions} sessions, {key_events} key events ({per_100:.1f} per 100 sessions)")
                            if snapshot_lines:
                                underperforming_metrics_snapshot = "\n\n**Metrics snapshot (top pages)**\n" + "\n".join(snapshot_lines)
                        except Exception:
                            underperforming_metrics_snapshot = ""

                        for row in raw_data["rows"]:
                            try:
                                # GA4 returns metric_values and dimension_values as arrays of strings
                                metric_values = row.get("metric_values", [])
                                dimension_values = row.get("dimension_values", [])
                                
                                if len(metric_values) >= 2 and len(dimension_values) >= 2:
                                    sessions = int(metric_values[0])
                                    # Note: template uses keyEvents as the second metric.
                                    # We keep the variable name for minimal changes, but it represents key events.
                                    conversions = int(metric_values[1])
                                    
                                    # Find page with most sessions but low/no key events
                                    if sessions > max_sessions and conversions == 0:
                                        max_sessions = sessions
                                        page_path = dimension_values[0]
                                        hostname = dimension_values[1]
                                        
                                        # Construct full URL
                                        if page_path and hostname:
                                            underperforming_page_url = f"https://{hostname}{page_path}"
                                            print(f"🎯 Found underperforming page: {underperforming_page_url} ({sessions} sessions, 0 key events)")
                            except (ValueError, IndexError, KeyError, TypeError) as e:
                                print(f"⚠️ Error processing row: {e}")
                                continue
                    
                    # If we found an underperforming page, scrape and analyze it
                    if underperforming_page_url:
                        print(f"🔍 Scraping underperforming page: {underperforming_page_url}")
                        page_content_analysis = analyze_page_content(underperforming_page_url)
                        print(f"✅ Page content scraped: {page_content_analysis.get('title', 'Unknown')}")
                        print(f"   - CTAs: {len(page_content_analysis.get('cta_buttons', []))}, Forms: {len(page_content_analysis.get('forms', []))}")
                    else:
                        print(f"⚠️ No underperforming page URL found in raw_data")
                        
                except Exception as e:
                    print(f"⚠️ Failed to scrape underperforming page: {e}")
                    import traceback
                    traceback.print_exc()
                    page_content_analysis = None
            
            # Generate focused recommendation for this specific question
            try:
                # Get target keywords and company context based on deployment mode
                if deployment_mode == "saas":
                    request_data = request.get_json() or {}
                    credentials = request_data.get("credentials", {})
                    target_keywords_str = credentials.get("target_keywords", "")
                    target_keywords = [kw.strip() for kw in target_keywords_str.split(':') if kw.strip()] if target_keywords_str else []
                    
                    company_context = {
                        "name": request_data.get("company_name", "Unknown Company"),
                        "domain": request_data.get("company_domain", ""),
                        "description": "Business website requiring analytics optimization"
                    }
                else:
                    # Standalone mode
                    target_keywords_str = os.environ.get("TARGET_KEYWORDS", "")
                    target_keywords = [kw.strip() for kw in target_keywords_str.split(':') if kw.strip()] if target_keywords_str else []
                    
                    company_context = {
                        "name": "Your Business",
                        "domain": "your-website.com", 
                        "description": "Business website requiring analytics optimization"
                    }
                
                # Generate question-specific recommendation
                recommendation = None
                
                # Special handling for underperforming pages with page content analysis
                if template_key == "underperforming_pages" and page_content_analysis and not page_content_analysis.get('error'):
                    print(f"🔍 Using page content analysis for underperforming pages recommendation")
                    
                    # Extract page name from path for readability
                    page_name = "Homepage" if underperforming_page_url.endswith("//") or underperforming_page_url.split("/")[-1] == "" else underperforming_page_url.split("/")[-1].replace("-", " ").title()
                    if "/" in underperforming_page_url.rstrip("/"):
                        page_path = "/" + "/".join(underperforming_page_url.rstrip("/").split("/")[3:])
                    else:
                        page_path = "/"
                    
                    # Generate page-content-aware recommendation using OpenAI
                    page_analysis_prompt = f"""
You are an expert Digital Marketing Strategist. Analyze this underperforming page and provide ONE specific recommendation.

Page: {page_path} ({page_name})
Full URL: {underperforming_page_url}
Analytics: {max_sessions} sessions, 0 conversions (0% conversion rate)

Page Content Analysis:
- Title: {page_content_analysis.get('title', 'No title')}
- Meta Description: {page_content_analysis.get('meta_description', 'None')}
- H1 Tags: {page_content_analysis.get('seo_elements', {}).get('h1_count', 0)}
- CTA Buttons: {len(page_content_analysis.get('cta_buttons', []))}
- Forms: {len(page_content_analysis.get('forms', []))}
- Contact Info: {page_content_analysis.get('has_contact_info', False)}
- Testimonials: {page_content_analysis.get('ux_elements', {}).get('has_testimonials', False)}
- Social Proof: {page_content_analysis.get('has_social_proof', False)}

Generate ONE recommendation in this EXACT JSON format:
{{{{
  "fact": "Page path/name + what is wrong (include numbers: sessions, CTAs, forms, etc.)",
  "recommendation": "Concrete action to fix it (specific and implementable)",
  "category": "conversion",
  "priority": "high"
}}}}

CRITICAL: The fact MUST start with the page identifier (e.g., "Homepage" or the page path)

EXAMPLES:
{{{{
  "fact": "Homepage (/) has {max_sessions} sessions, 0 conversions, and 0 CTA buttons",
  "recommendation": "Add prominent 'Contact Us' button in hero section",
  "category": "conversion",
  "priority": "high"
}}}}

{{{{
  "fact": "/about-us page has {max_sessions} sessions, 0% conversion rate, no testimonials",
  "recommendation": "Add customer testimonials section below company story",
  "category": "conversion",
  "priority": "high"
}}}}

Return ONLY the JSON, no explanation.
"""
                    
                    try:
                        llm, _ = get_llm_client(feature="marketing")
                        content = llm.complete(
                            messages=[{"role": "user", "content": page_analysis_prompt}],
                            max_tokens=200,
                            temperature=0.3
                        )
                        # Extract JSON from response
                        if "```json" in content:
                            content = content.split("```json")[1].split("```")[0].strip()
                        elif "```" in content:
                            content = content.split("```")[1].split("```")[0].strip()
                        
                        recommendation = json.loads(content)
                        print(f"✅ Page-content-aware recommendation: {recommendation.get('fact', '')[:60]}...")
                    except Exception as e:
                        print(f"⚠️ Failed to generate page-content recommendation: {e}")
                        recommendation = None
                else:
                    # Generate question-specific recommendation based on answer and raw data
                    recommendation_prompt = f"""
You are a marketing analyst. Based on this analytics question and answer, generate ONE specific, actionable recommendation.

Question: {q}

Answer: {answer[:500]}

Raw Data Summary: {str(raw_data)[:300] if raw_data else 'No raw data'}

Generate ONE recommendation in this EXACT JSON format:
{{{{
  "fact": "Specific finding from the data with actual numbers",
  "recommendation": "Concrete, implementable action (max 80 chars)",
  "category": "traffic|content|conversion|seo|engagement",
  "priority": "high|medium|low"
}}}}

CRITICAL REQUIREMENTS:
- Include SPECIFIC NUMBERS from the data in the fact (percentages, counts, durations)
- If discussing specific pages, ALWAYS include the page name/path at the start of the fact
- Make recommendation ACTIONABLE and CONCRETE (not generic)
- Keep recommendation under 80 characters

EXAMPLES:
{{{{
  "fact": "Direct traffic is 62.5% while organic search is only 25% of total sessions",
  "recommendation": "Create 5 SEO-optimized blog posts targeting key product keywords",
  "category": "seo",
  "priority": "high"
}}}}

{{{{
  "fact": "/about-us page has 11 sessions but 0 conversions (0% conversion rate)",
  "recommendation": "Add customer testimonials and clear CTA in about section",
  "category": "conversion",
  "priority": "high"
}}}}

{{{{
  "fact": "Average session duration is 129 seconds vs 135 second industry benchmark",
  "recommendation": "Add FAQ section to high-traffic pages to increase engagement",
  "category": "engagement",
  "priority": "medium"
}}}}

Return ONLY the JSON, no explanation.
"""
                    
                    try:
                        llm, _ = get_llm_client(feature="marketing")
                        content = llm.complete(
                            messages=[{"role": "user", "content": recommendation_prompt}],
                            max_tokens=200,
                            temperature=0.3
                        )
                        # Extract JSON from response
                        if "```json" in content:
                            content = content.split("```json")[1].split("```")[0].strip()
                        elif "```" in content:
                            content = content.split("```")[1].split("```")[0].strip()
                        
                        recommendation = json.loads(content)
                        print(f"✅ Question-specific recommendation: {recommendation.get('fact', '')[:60]}...")
                    except Exception as e:
                        print(f"⚠️ Failed to generate recommendation for question: {e}")
                        recommendation = None
                
            except Exception as e:
                print(f"⚠️ Failed to generate recommendation for question: {e}")
                print(f"⚠️ Full error traceback:")
                import traceback
                traceback.print_exc()
                recommendation = None
            
            message = f"**Q: {q}**\nA: {answer}"
            if template_key == "underperforming_pages" and underperforming_metrics_snapshot:
                message += underperforming_metrics_snapshot
            if should_post_to_discord:
                post_long_to_discord(webhook_url, message)
            full_report += message + "\n\n"
            
            # Store question and answer in report data with recommendation
            report_data["questions"].append({
                "question": q,
                "answer": answer,
                "template_key": template_key,
                "raw_data": raw_data,
                "recommendation": recommendation  # Store the specific recommendation for this question
            })
            
        except Exception as e:
            error_message = f"Could not answer question '{q}': {e}"
            logger.error(error_message)
            if should_post_to_discord:
                post_long_to_discord(webhook_url, error_message)
            
            # Store error in report data
            report_data["questions"].append({
                "question": q,
                "answer": f"Error: {str(e)}",
                "template_key": question_to_template.get(q, "unknown"),
                "error": True,
                "raw_data": None
            })

    # Generate summary from individual question recommendations
    try:
        recommendations_text = []
        for question_data in report_data["questions"]:
            rec = question_data.get("recommendation")
            if rec:
                fact = rec.get("fact", "Analytics data available")
                recommendation = rec.get("recommendation", "Review data")
                priority = rec.get("priority", "medium")
                recommendations_text.append(f"• {fact} → {recommendation} (Priority: {priority.title()})")
        
        if recommendations_text:
            summary = "Executive Summary - Key Recommendations:\n\n" + "\n".join(recommendations_text)
        else:
            summary = "Executive Summary: Analytics data processed successfully. Individual recommendations generated for each question."
            
        if should_post_to_discord:
            post_long_to_discord(webhook_url, f"📊 Enhanced Analytics Summary:\n{summary}")
        
        # Store summary in report data
        report_data["summary"] = summary
        
    except Exception as e:
        logger.error(f"Could not generate summary from recommendations: {e}")
        if should_post_to_discord:
            post_to_discord(webhook_url, "Could not generate summary from recommendations.")
        report_data["summary"] = f"Error generating summary: {str(e)}"

    # Store the report in Google Cloud Storage
    try:
        stored_path = service.storage_service.store_weekly_report(report_data)
        logger.info(f"Weekly report stored successfully at: {stored_path}")
    except Exception as e:
        logger.error(f"Failed to store weekly report: {e}")
        # Don't fail the entire request if storage fails

    # Generate structured recommendations from individual question recommendations for SaaS mode
    if deployment_mode == "saas":
        structured_recommendations = []
        try:
            # Extract structured recommendations from individual question recommendations
            for question_data in report_data["questions"]:
                rec = question_data.get("recommendation")
                if rec:
                    structured_recommendations.append({
                        "title": rec.get("recommendation", "Review Analytics Data"),
                        "description": f"📊 {rec.get('fact', 'Analytics data available')} | Priority: {rec.get('priority', 'medium').title()} | Category: {rec.get('category', 'general').title()}"
                    })
            
            print(f"✅ Generated {len(structured_recommendations)} structured recommendations from individual questions")
            
            # Fallback if no recommendations generated
            if not structured_recommendations:
                structured_recommendations = [{
                    "title": "Analyze Website Performance",
                    "description": "📊 Analytics data collected successfully. Individual question analysis completed. | Priority: High | Category: General"
                }]
                
        except Exception as e:
            logger.error(f"Could not generate structured recommendations: {e}")
            structured_recommendations = [{
                "title": "Review Individual Question Analysis",
                "description": "📊 Analytics data processed. Check individual question recommendations for detailed insights. | Priority: High | Category: General"
            }]
        
        report_data["structured_recommendations"] = structured_recommendations
    
    # Prepare response based on deployment mode
    if deployment_mode == "saas":
        # Return full report data for SaaS consumption wrapped in "report" field
        return jsonify({
            "status": "Weekly report process completed successfully.",
            "stored": True,
            "storage_path": stored_path if 'stored_path' in locals() else None,
            "report": {
                "summary": report_data.get("summary", ""),
                "questions": report_data.get("questions", []),
                "structured_recommendations": structured_recommendations
            }
        })
    else:
        # Standalone mode - minimal response
        return jsonify({
            "status": "Weekly report process completed and sent to Discord.",
            "stored": True,
            "storage_path": stored_path if 'stored_path' in locals() else None
        })

@marketing_bp.route('/mcp/tools/get_stored_reports', methods=['GET'])
def get_stored_reports():
    """Retrieve a list of all available stored weekly reports."""
    try:
        service = MarketingAnalyticsService(OPENAI_API_KEY)
        reports = service.storage_service.list_available_reports()
        
        return jsonify({
            "status": "success",
            "reports": reports,
            "total_reports": len(reports)
        })
    except Exception as e:
        logger.error(f"Error retrieving stored reports: {traceback.format_exc()}")
        return jsonify({"error": str(e)}), 500

@marketing_bp.route('/mcp/tools/get_latest_report', methods=['GET'])
def get_latest_report():
    """Retrieve the most recent weekly analytics report."""
    try:
        service = MarketingAnalyticsService(OPENAI_API_KEY)
        report_data = service.storage_service.get_latest_weekly_report()
        
        if not report_data:
            return jsonify({"error": "No weekly reports found"}), 404
        
        # Create a summary of the report
        summary = service.storage_service.get_report_summary(report_data)
        
        return jsonify({
            "status": "success",
            "report": report_data,
            "summary": summary
        })
    except Exception as e:
        logger.error(f"Error retrieving latest report: {traceback.format_exc()}")
        return jsonify({"error": str(e)}), 500

@marketing_bp.route('/mcp/tools/analyze_underperforming_pages', methods=['POST'])
def analyze_underperforming_pages():
    """Analyze underperforming pages from stored reports and suggest improvements."""
    data = request.json or {}
    report_date = data.get('report_date')  # Optional: specific date, otherwise uses latest
    max_pages = data.get('max_pages', 3)  # Limit number of pages to analyze to prevent timeouts
    
    # Get target keywords from environment variable
    target_keywords_str = os.environ.get('TARGET_KEYWORDS', '')
    target_keywords = [kw.strip() for kw in target_keywords_str.split(':') if kw.strip()] if target_keywords_str else []
    
    try:
        service = MarketingAnalyticsService(OPENAI_API_KEY)
        
        # Get the report data
        if report_date:
            report_data = service.storage_service.get_weekly_report_by_date(report_date)
            if not report_data:
                return jsonify({"error": f"No report found for date: {report_date}"}), 404
        else:
            report_data = service.storage_service.get_latest_weekly_report()
            if not report_data:
                return jsonify({"error": "No weekly reports found"}), 404
        
        # Extract underperforming pages information
        underperforming_data = []
        page_urls_data = []
        
        for question_data in report_data.get("report", {}).get("questions", []):
            if "underperforming" in question_data.get("question", "").lower():
                underperforming_data.append({
                    "question": question_data.get("question"),
                    "answer": question_data.get("answer")
                })
                
                # Extract page URLs from the raw data if available
                raw_data = question_data.get("raw_data", {})
                if raw_data:
                    extracted_urls = service.storage_service._extract_page_urls_from_raw_data(raw_data)
                    page_urls_data.extend(extracted_urls)
        
        if not underperforming_data:
            return jsonify({
                "status": "success",
                "message": "No underperforming pages data found in the report",
                "underperforming_pages": [],
                "page_urls": []
            })
        
        # Limit the number of pages to analyze to prevent timeouts
        underperforming_pages = [p for p in page_urls_data if p.get('is_underperforming')][:max_pages]
        
        # Post to Discord if webhook is available (marketing channel)
        webhook_url = os.environ.get("DISCORD_WEBHOOK_URL_MARKETING") or os.environ.get("DISCORD_WEBHOOK_URL")
        discord_messages_sent = 0
        
        if webhook_url:
            # Send header message
            header_message = f"# 🔧 Underperforming Pages Analysis\n\n"
            header_message += f"📅 **Report Analyzed**: {report_data.get('metadata', {}).get('report_date', 'Unknown')} (when report was generated)\n"
            header_message += f"📊 **Pages to Analyze**: {len(underperforming_pages)} (limited to {max_pages} for performance)\n"
            if target_keywords:
                header_message += f"🎯 **Target Keywords**: {', '.join(target_keywords)}\n"
            
            # Metrics snapshot (top pages by sessions) so we can see sessions + key events in Discord
            try:
                snapshot = sorted(page_urls_data, key=lambda p: int(p.get("sessions", 0) or 0), reverse=True)[:8]
                if snapshot:
                    header_message += "\n\n## 📌 Metrics snapshot (top pages)\n"
                    for p in snapshot:
                        page_url = p.get("page_url", "")
                        sessions = int(p.get("sessions", 0) or 0)
                        key_events = int(p.get("key_events", 0) or 0)
                        per_100 = (key_events / sessions * 100) if sessions else 0
                        header_message += f"- {page_url} — {sessions} sessions, {key_events} key events ({per_100:.1f} per 100 sessions)\n"
            except Exception:
                # If snapshot fails, don't break the endpoint
                pass

            header_message += f"\nI'll analyze each page and provide specific improvement suggestions..."
            post_long_to_discord(webhook_url, header_message)
            discord_messages_sent += 1
            
            # If we have page URLs, analyze each underperforming page individually
            if underperforming_pages:
                for page in underperforming_pages:
                    try:
                        # Analyze the actual page content with timeout
                        page_content = analyze_page_content(page.get('page_url', ''))
                        
                        # Create a detailed analysis prompt using the actual page content
                        page_analysis_prompt = f"""
                        You are an expert Digital Marketing Strategist specializing in Conversion Rate Optimization (CRO), SEO, and User Experience (UX). Your goal is to analyze the provided webpage data and generate actionable recommendations to significantly increase both conversion rates and organic page visits.

                        Page Details:
                        - URL: {page.get('page_url', 'Unknown')}
                        - Sessions: {page.get('sessions', 0)}
                        - Conversions: {page.get('conversions', 0)}
                        - Conversion Rate: {page.get('conversion_rate', 0):.1%}
                        {f"- Target Keywords: {', '.join(target_keywords)}" if target_keywords else ""}

                        Page Content Analysis:
                        - Title: {page_content.get('title', 'No title')}
                        - Meta Description: {page_content.get('meta_description', 'No meta description')}
                        - Main Headings: {[h['text'] for h in page_content.get('headings', [])[:5]]}
                        - CTA Buttons Found: {len(page_content.get('cta_buttons', []))}
                        - Forms Found: {len(page_content.get('forms', []))}
                        - Has Contact Info: {page_content.get('has_contact_info', False)}
                        - Has Social Proof: {page_content.get('has_social_proof', False)}
                        - Word Count: {page_content.get('page_structure', {}).get('word_count', 0)}
                        - Main Content Preview: {page_content.get('text_content', '')[:200]}...

                        Page Structure:
                        - Navigation: {page_content.get('page_structure', {}).get('has_navigation', False)}
                        - Footer: {page_content.get('page_structure', {}).get('has_footer', False)}
                        - Responsive: {page_content.get('page_structure', {}).get('is_responsive', False)}
                        - Paragraphs: {page_content.get('page_structure', {}).get('paragraph_count', 0)}
                        - Lists: {page_content.get('page_structure', {}).get('list_count', 0)}
                        - Breadcrumbs: {page_content.get('page_structure', {}).get('has_breadcrumbs', False)}
                        - Search: {page_content.get('page_structure', {}).get('has_search', False)}

                        SEO Elements:
                        - Title Length: {page_content.get('seo_elements', {}).get('title_length', 0)} chars
                        - Meta Description Length: {page_content.get('seo_elements', {}).get('meta_desc_length', 0)} chars
                        - H1 Count: {page_content.get('seo_elements', {}).get('h1_count', 0)}
                        - H2 Count: {page_content.get('seo_elements', {}).get('h2_count', 0)}
                        - H3 Count: {page_content.get('seo_elements', {}).get('h3_count', 0)}
                        - Internal Links: {page_content.get('seo_elements', {}).get('internal_links', 0)}
                        - External Links: {page_content.get('seo_elements', {}).get('external_links', 0)}
                        - Canonical URL: {page_content.get('seo_elements', {}).get('has_canonical', False)}
                        - Open Graph: {page_content.get('seo_elements', {}).get('has_open_graph', False)}
                        - Schema Markup: {page_content.get('seo_elements', {}).get('has_schema_markup', False)}
                        {f"- Keyword Analysis: {json.dumps(page_content.get('seo_elements', {}).get('keyword_analysis', {}), indent=2)}" if target_keywords and page_content.get('seo_elements', {}).get('keyword_analysis') else ""}

                        UX Elements:
                        - Hero Section: {page_content.get('ux_elements', {}).get('has_hero_section', False)}
                        - Testimonials: {page_content.get('ux_elements', {}).get('has_testimonials', False)}
                        - Pricing: {page_content.get('ux_elements', {}).get('has_pricing', False)}
                        - FAQ: {page_content.get('ux_elements', {}).get('has_faq', False)}
                        - Newsletter Signup: {page_content.get('ux_elements', {}).get('has_newsletter_signup', False)}
                        - Live Chat: {page_content.get('ux_elements', {}).get('has_live_chat', False)}

                        Performance Indicators:
                        - Total Images: {page_content.get('performance_indicators', {}).get('total_images', 0)}
                        - Images Without Alt: {page_content.get('performance_indicators', {}).get('images_without_alt', 0)}
                        - Total Links: {page_content.get('performance_indicators', {}).get('total_links', 0)}
                        - Inline Styles: {page_content.get('performance_indicators', {}).get('inline_styles', 0)}
                        - External Scripts: {page_content.get('performance_indicators', {}).get('external_scripts', 0)}

                        Based on this comprehensive analysis of the actual page content, please provide:

                        ## 🎯 CONVERSION RATE OPTIMIZATION (CRO)
                        1. **Critical Issues**: What are the top 3-5 conversion killers on this page?
                        2. **CTA Optimization**: Specific improvements for calls-to-action (placement, copy, design)
                        3. **Trust & Credibility**: How to build trust and reduce friction
                        4. **Value Proposition**: How to make the value clearer and more compelling
                        5. **User Journey**: Optimize the path from visitor to conversion

                        ## 🔍 SEARCH ENGINE OPTIMIZATION (SEO)
                        1. **On-Page SEO**: Title, meta description, headings, and content optimization
                        {f"2. **Keyword Strategy**: How well does this page target the keywords '{', '.join(target_keywords)}'? What specific improvements are needed for these keywords?" if target_keywords else "2. **Keyword Strategy**: Target keywords and content gaps"}
                        3. **Technical SEO**: Page speed, mobile-friendliness, and technical issues
                        4. **Content Quality**: How to improve content depth and relevance
                        5. **Internal Linking**: Opportunities for better site structure

                        ## 👥 USER EXPERIENCE (UX)
                        1. **Visual Hierarchy**: How to improve content flow and readability
                        2. **Mobile Experience**: Mobile-specific optimizations
                        3. **Page Speed**: Performance improvements
                        4. **Accessibility**: Making the page more accessible
                        5. **User Intent**: Aligning content with user expectations

                        ## 📊 PRIORITY ACTION PLAN
                        - **High Priority** (Quick wins with high impact)
                        - **Medium Priority** (Moderate effort, good impact)
                        - **Low Priority** (Long-term improvements)

                        ## 🎯 EXPECTED IMPACT
                        - Specific metrics improvements to expect
                        - Timeline for implementation
                        - Resource requirements

                        Focus on practical, implementable recommendations based on the actual page content. Be specific about what to change, add, or remove. Provide concrete examples and actionable steps.
                        """
                        
                        llm, _ = get_llm_client(feature="marketing")
                        page_analysis = llm.complete(
                            messages=[{"role": "user", "content": page_analysis_prompt}],
                            max_tokens=800,
                            temperature=0.7,
                            timeout=30
                        )
                        
                        # Create a formatted Discord message for this page
                        page_message = f"## 📄 {page.get('page_url', 'Unknown Page')}\n\n"
                        page_message += f"📊 **Analytics**: {page.get('sessions', 0)} sessions, {page.get('conversions', 0)} conversions ({page.get('conversion_rate', 0):.1%})\n"
                        page_message += f"📝 **Page Title**: {page_content.get('title', 'No title')}\n"
                        page_message += f"🔗 **CTAs Found**: {len(page_content.get('cta_buttons', []))} | Forms: {len(page_content.get('forms', []))}\n"
                        page_message += f"📈 **SEO Score**: H1: {page_content.get('seo_elements', {}).get('h1_count', 0)}, Internal Links: {page_content.get('seo_elements', {}).get('internal_links', 0)}\n"
                        page_message += f"⚡ **Performance**: Images: {page_content.get('performance_indicators', {}).get('total_images', 0)}, Missing Alt: {page_content.get('performance_indicators', {}).get('images_without_alt', 0)}\n\n"
                        page_message += f"🎯 **Expert Analysis & Recommendations**:\n\n{page_analysis}\n\n"
                        page_message += "---\n💡 *This analysis is based on actual page content analysis by an expert Digital Marketing Strategist*"
                        
                        post_long_to_discord(webhook_url, page_message)
                        discord_messages_sent += 1
                        
                        # Add a small delay between messages to avoid rate limiting
                        time.sleep(1)
                        
                    except Exception as e:
                        logger.error(f"Error analyzing page {page.get('page_url')}: {e}")
                        
                        # Create clear error message with guidance on fixing coupling issues
                        error_message = f"## ❌ Page Analysis Failed: {page.get('page_url', 'Unknown Page')}\n\n"
                        error_message += f"📊 **Analytics Data Available**: {page.get('sessions', 0)} sessions, {page.get('conversions', 0)} conversions ({page.get('conversion_rate', 0):.1%})\n"
                        error_message += f"⚠️ **Analysis Status**: FAILED - Insufficient data for expert recommendations\n"
                        error_message += f"🔍 **Error Details**: {str(e)}\n\n"
                        
                        error_message += f"## 🚫 No Recommendations Available\n\n"
                        error_message += f"**Why no recommendations?**\n"
                        error_message += f"• Page content analysis failed due to timeout/access issues\n"
                        error_message += f"• Without actual page content, recommendations would be generic and not actionable\n"
                        error_message += f"• Expert analysis requires real data to provide specific, implementable improvements\n\n"
                        
                        error_message += f"## 🔧 How to Fix This Issue\n\n"
                        error_message += f"**Immediate Actions**:\n"
                        error_message += f"1. **Check Website Performance**: The site may be slow or experiencing issues\n"
                        error_message += f"2. **Verify URL Accessibility**: Ensure the page is publicly accessible\n"
                        error_message += f"3. **Check for Blocking**: The site may be blocking automated requests\n"
                        error_message += f"4. **Test Manually**: Visit the page manually to confirm it loads\n\n"
                        
                        error_message += f"**Technical Solutions**:\n"
                        error_message += f"• **Improve Site Speed**: Optimize page load times (current timeout: 10 seconds)\n"
                        error_message += f"• **Remove Bot Blocking**: Allow legitimate analysis tools\n"
                        error_message += f"• **Fix Server Issues**: Resolve any server-side problems\n"
                        error_message += f"• **Update DNS**: Ensure proper domain resolution\n"
                        error_message += f"• **CDN Optimization**: Use a CDN to improve global response times\n\n"
                        
                        error_message += f"**Alternative Analysis**:\n"
                        error_message += f"• **Manual Review**: Analyze the page manually using the analytics data\n"
                        error_message += f"• **Retry Later**: The issue may be temporary\n"
                        error_message += f"• **Contact Support**: If the issue persists\n\n"
                        
                        error_message += f"---\n💡 *Expert recommendations require actual page content analysis. Generic advice without real data is not actionable.*"
                        
                        post_long_to_discord(webhook_url, error_message)
                        discord_messages_sent += 1
            else:
                # If no page URLs extracted, send a general analysis
                general_analysis_prompt = f"""
                You are an expert Digital Marketing Strategist specializing in Conversion Rate Optimization (CRO), SEO, and User Experience (UX). Your goal is to analyze the provided analytics data and generate actionable recommendations to significantly increase both conversion rates and organic page visits.

                Underperforming Pages Data:
                {json.dumps(underperforming_data, indent=2)}

                Based on this analytics data, please provide:

                ## 🎯 CONVERSION RATE OPTIMIZATION (CRO)
                1. **Critical Issues**: What are the most common conversion killers across underperforming pages?
                2. **CTA Strategy**: How to optimize calls-to-action for better conversion rates
                3. **Trust Building**: Strategies to build credibility and reduce friction
                4. **Value Communication**: How to make value propositions clearer and more compelling
                5. **User Journey Optimization**: Improve the path from visitor to conversion

                ## 🔍 SEARCH ENGINE OPTIMIZATION (SEO)
                1. **Content Strategy**: How to improve content quality and relevance
                2. **Keyword Optimization**: Target keyword opportunities and content gaps
                3. **Technical Improvements**: Page speed, mobile-friendliness, and technical SEO
                4. **On-Page SEO**: Title, meta description, and heading optimization
                5. **Site Structure**: Internal linking and navigation improvements

                ## 👥 USER EXPERIENCE (UX)
                1. **Visual Design**: How to improve visual hierarchy and readability
                2. **Mobile Experience**: Mobile-specific optimization strategies
                3. **Performance**: Page speed and loading time improvements
                4. **Accessibility**: Making pages more accessible to all users
                5. **User Intent Alignment**: Better matching content with user expectations

                ## 📊 PRIORITY ACTION PLAN
                - **High Priority** (Quick wins with high impact)
                - **Medium Priority** (Moderate effort, good impact)
                - **Low Priority** (Long-term improvements)

                ## 🎯 EXPECTED IMPACT
                - Specific metrics improvements to expect
                - Timeline for implementation
                - Resource requirements

                Format your response as a structured analysis with clear action items. Focus on practical recommendations that a solo founder or small team can implement.
                """
                
                llm, _ = get_llm_client(feature="marketing")
                general_analysis = llm.complete(
                    messages=[{"role": "user", "content": general_analysis_prompt}],
                    max_tokens=800,
                    temperature=0.7,
                    timeout=30
                )
                
                general_message = f"## 📊 General Underperforming Pages Analysis\n\n"
                general_message += f"🎯 **Analysis & Recommendations**:\n\n{general_analysis}\n\n"
                general_message += "---\n💡 *This analysis is based on conversion data and best practices*"
                
                post_long_to_discord(webhook_url, general_message)
                discord_messages_sent += 1
        
        return jsonify({
            "status": "success",
            "report_date": report_data.get("metadata", {}).get("report_date"),
            "underperforming_pages": underperforming_data,
            "page_urls": page_urls_data,
            "pages_analyzed": len(underperforming_pages),
            "max_pages_limit": max_pages,
            "discord_posted": webhook_url is not None,
            "discord_messages_sent": discord_messages_sent
        })
        
    except Exception as e:
        logger.error(f"Error analyzing underperforming pages: {traceback.format_exc()}")
        return jsonify({"error": str(e)}), 500

def _cleanup_positive_int(value, default: int, *, upper: Optional[int] = None) -> int:
    try:
        n = int(value if value is not None else default)
    except (TypeError, ValueError):
        n = default
    n = max(1, n)
    if upper is not None:
        n = min(n, upper)
    return n

@marketing_bp.route('/mcp/tools/cleanup_old_reports', methods=['POST'])
def cleanup_old_reports():
    """Clean up old weekly reports and other storage artifacts to manage costs."""
    data = request.json or {}
    keep_days = _cleanup_positive_int(data.get('keep_days'), 30)
    keep_days_raw_ads = _cleanup_positive_int(data.get('keep_days_raw_ads'), 30)
    keep_days_eval = _cleanup_positive_int(data.get('keep_days_eval'), 90)
    keep_days_attachments = _cleanup_positive_int(data.get('keep_days_attachments'), 90)
    keep_days_messages = _cleanup_positive_int(data.get('keep_days_messages'), 7)
    max_raw = data.get('max_reports_to_delete', data.get('max_to_delete', 50))
    max_to_delete = _cleanup_positive_int(max_raw, 50, upper=500)

    results = {
        "deleted_reports": 0,
        "deleted_raw_ads": 0,
        "deleted_x_drafts": 0,
        "deleted_qa_drafts": 0,
        "deleted_eval_reports": 0,
        "deleted_ticket_attachments": 0,
        "deleted_chat_attachments": 0,
        "deleted_old_messages": 0,
    }
    errors: List[str] = []

    service = MarketingAnalyticsService(OPENAI_API_KEY)

    try:
        results["deleted_reports"] = service.storage_service.delete_old_reports(
            keep_days, max_to_delete
        )
    except Exception as exc:
        logger.warning("Failed to clean old weekly reports", exc_info=True)
        errors.append(f"weekly_reports: {exc}")

    try:
        results["deleted_raw_ads"] = service.storage_service.delete_old_raw_ads(
            keep_days_raw_ads, max_to_delete
        )
    except Exception as exc:
        logger.warning("Failed to clean old raw ads", exc_info=True)
        errors.append(f"raw_ads: {exc}")

    try:
        from bigas.resources.product.x_posts.service import XPostsService

        results["deleted_x_drafts"] = XPostsService().cleanup_expired_drafts(
            max_to_delete=max_to_delete
        )
    except Exception as exc:
        logger.warning("Failed to clean expired X drafts", exc_info=True)
        errors.append(f"x_drafts: {exc}")

    try:
        from bigas.resources.cto.qa_agent.service import QAAgentService

        results["deleted_qa_drafts"] = QAAgentService().cleanup_expired_drafts(
            max_to_delete=max_to_delete
        )
    except Exception as exc:
        logger.warning("Failed to clean expired QA drafts", exc_info=True)
        errors.append(f"qa_drafts: {exc}")

    try:
        from bigas.eval.storage import EvalStorage

        results["deleted_eval_reports"] = EvalStorage().delete_old_eval_reports(
            keep_days_eval, max_to_delete
        )
    except Exception as exc:
        logger.warning("Failed to clean old eval reports", exc_info=True)
        errors.append(f"eval_reports: {exc}")

    try:
        results["deleted_ticket_attachments"] = service.storage_service.delete_old_attachments(
            "ticket_attachments/", keep_days_attachments, max_to_delete
        )
    except Exception as exc:
        logger.warning("Failed to clean old ticket attachments", exc_info=True)
        errors.append(f"ticket_attachments: {exc}")

    try:
        results["deleted_chat_attachments"] = service.storage_service.delete_old_attachments(
            "chat_attachments/", keep_days_attachments, max_to_delete
        )
    except Exception as exc:
        logger.warning("Failed to clean old chat attachments", exc_info=True)
        errors.append(f"chat_attachments: {exc}")

    try:
        from bigas.chat.db import MAX_CLEANUP_DELETE_BATCHES, get_chat_store

        store = get_chat_store()
        if hasattr(store, "delete_old_messages"):
            deleted_messages = 0
            for _ in range(MAX_CLEANUP_DELETE_BATCHES):
                batch = store.delete_old_messages(
                    keep_days=keep_days_messages, max_to_delete=max_to_delete
                )
                deleted_messages += batch
                if batch < max_to_delete:
                    break
            results["deleted_old_messages"] = deleted_messages
    except Exception as exc:
        logger.warning("Failed to clean old chat messages", exc_info=True)
        errors.append(f"chat_messages: {exc}")

    total = sum(results.values())
    if errors and total == 0:
        status = "failed"
        http_status = 500
    elif errors:
        status = "partial_success"
        http_status = 207
    else:
        status = "success"
        http_status = 200

    message = f"Cleanup complete. Deleted {total} items total."
    if errors:
        message = f"{message} {len(errors)} cleanup step(s) reported errors."

    return jsonify({
        "status": status,
        **results,
        "total_deleted": total,
        "errors": errors,
        "keep_days": keep_days,
        "keep_days_raw_ads": keep_days_raw_ads,
        "keep_days_eval": keep_days_eval,
        "keep_days_attachments": keep_days_attachments,
        "keep_days_messages": keep_days_messages,
        "max_to_delete": max_to_delete,
        "message": message,
    }), http_status

@marketing_bp.route('/openapi.json', methods=['GET'])
def openapi_spec():
    # This should also be dynamically generated in a mature version
    try:
        return send_file('openapi.json', mimetype='application/json')
    except FileNotFoundError:
        return jsonify({"error": "openapi.json not found."}), 404

def analyze_page_content(page_url: str) -> Dict[str, Any]:
    """
    Scrape and analyze a web page for conversion optimization opportunities.
    
    Args:
        page_url: The URL of the page to analyze
        
    Returns:
        Dictionary containing page analysis data
    """
    try:
        # Validate URL format
        if not page_url.startswith(('http://', 'https://')):
            return {
                'url': page_url,
                'error': 'Invalid URL format. Must start with http:// or https://',
                'title': 'Error analyzing page',
                'meta_description': '',
                'headings': [],
                'cta_buttons': [],
                'forms': [],
                'images': [],
                'text_content': '',
                'has_contact_info': False,
                'has_social_proof': False,
                'page_structure': {}
            }
        
        # Basic URL security check
        if len(page_url) > 500:  # Prevent extremely long URLs
            return {
                'url': page_url,
                'error': 'URL too long',
                'title': 'Error analyzing page',
                'meta_description': '',
                'headings': [],
                'cta_buttons': [],
                'forms': [],
                'images': [],
                'text_content': '',
                'has_contact_info': False,
                'has_social_proof': False,
                'page_structure': {}
            }
        
        # Fetch the page content with shorter timeout and better error handling
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.5',
            'Accept-Encoding': 'gzip, deflate',
            'Connection': 'keep-alive',
            'Upgrade-Insecure-Requests': '1'
        }
        
        try:
            response = requests.get(page_url, headers=headers, timeout=10)  # Increased timeout to 10 seconds
            response.raise_for_status()
        except requests.exceptions.Timeout:
            return {
                'url': page_url,
                'error': 'Page request timed out - website may be slow or blocking requests',
                'title': 'Timeout Error',
                'meta_description': '',
                'headings': [],
                'cta_buttons': [],
                'forms': [],
                'images': [],
                'text_content': '',
                'has_contact_info': False,
                'has_social_proof': False,
                'page_structure': {},
                'seo_elements': {},
                'ux_elements': {},
                'performance_indicators': {}
            }
        except requests.exceptions.RequestException as e:
            return {
                'url': page_url,
                'error': f'Failed to fetch page: {str(e)}',
                'title': 'Fetch Error',
                'meta_description': '',
                'headings': [],
                'cta_buttons': [],
                'forms': [],
                'images': [],
                'text_content': '',
                'has_contact_info': False,
                'has_social_proof': False,
                'page_structure': {},
                'seo_elements': {},
                'ux_elements': {},
                'performance_indicators': {}
            }
        
        # Check content size to prevent memory issues (reduced limit)
        if len(response.content) > 2 * 1024 * 1024:  # 2MB limit (reduced from 5MB)
            return {
                'url': page_url,
                'error': 'Page content too large (max 2MB)',
                'title': 'Error analyzing page',
                'meta_description': '',
                'headings': [],
                'cta_buttons': [],
                'forms': [],
                'images': [],
                'text_content': '',
                'has_contact_info': False,
                'has_social_proof': False,
                'page_structure': {}
            }
        
        # Parse the HTML
        soup = BeautifulSoup(response.content, 'html.parser')
        
        # Extract key elements for analysis
        analysis = {
            'url': page_url,
            'title': soup.title.string if soup.title else 'No title found',
            'meta_description': '',
            'headings': [],
            'cta_buttons': [],
            'forms': [],
            'images': [],
            'text_content': '',
            'has_contact_info': False,
            'has_social_proof': False,
            'page_structure': {},
            'seo_elements': {},
            'ux_elements': {},
            'performance_indicators': {}
        }
        
        # Extract meta description
        meta_desc = soup.find('meta', attrs={'name': 'description'})
        if meta_desc:
            analysis['meta_description'] = meta_desc.get('content', '')[:200]  # Limit length
        
        # Extract SEO elements
        analysis['seo_elements'] = {
            'has_canonical': bool(soup.find('link', attrs={'rel': 'canonical'})),
            'has_robots_meta': bool(soup.find('meta', attrs={'name': 'robots'})),
            'has_open_graph': bool(soup.find('meta', attrs={'property': 'og:title'})),
            'has_twitter_card': bool(soup.find('meta', attrs={'name': 'twitter:card'})),
            'has_schema_markup': bool(soup.find(attrs={'itemtype': True})),
            'title_length': len(analysis['title']),
            'meta_desc_length': len(analysis['meta_description']),
            'h1_count': len(soup.find_all('h1')),
            'h2_count': len(soup.find_all('h2')),
            'h3_count': len(soup.find_all('h3')),
            'internal_links': len([a for a in soup.find_all('a', href=True) if not a['href'].startswith(('http://', 'https://'))]),
            'external_links': len([a for a in soup.find_all('a', href=True) if a['href'].startswith(('http://', 'https://'))])
        }
        
        # Add keyword analysis if target keywords are configured
        target_keywords_str = os.environ.get('TARGET_KEYWORDS', '')
        target_keywords = [kw.strip() for kw in target_keywords_str.split(':') if kw.strip()] if target_keywords_str else []
        
        if target_keywords:
            page_text = soup.get_text().lower()
            title_text = analysis['title'].lower()
            meta_text = analysis['meta_description'].lower()
            
            keyword_analysis = {}
            for keyword in target_keywords:
                keyword_lower = keyword.lower()
                keyword_analysis[keyword] = {
                    'in_title': keyword_lower in title_text,
                    'in_meta': keyword_lower in meta_text,
                    'in_content': keyword_lower in page_text,
                    'title_position': title_text.find(keyword_lower) if keyword_lower in title_text else -1,
                    'meta_position': meta_text.find(keyword_lower) if keyword_lower in meta_text else -1
                }
            
            analysis['seo_elements']['keyword_analysis'] = keyword_analysis
        
        # Extract headings (limit to first 10)
        for heading in soup.find_all(['h1', 'h2', 'h3', 'h4', 'h5', 'h6'])[:10]:
            analysis['headings'].append({
                'level': heading.name,
                'text': heading.get_text(strip=True)[:100]  # Limit heading text length
            })
        
        # Extract CTA buttons and links (limit to first 20)
        cta_keywords = ['buy', 'shop', 'order', 'get', 'start', 'sign up', 'subscribe', 'download', 'learn more', 'contact', 'call', 'try', 'demo', 'free', 'now', 'today']
        for link in soup.find_all('a', href=True)[:20]:  # Limit to first 20 links
            link_text = link.get_text(strip=True).lower()
            if any(keyword in link_text for keyword in cta_keywords):
                analysis['cta_buttons'].append({
                    'text': link.get_text(strip=True)[:50],  # Limit text length
                    'href': link.get('href'),
                    'type': 'link',
                    'is_primary': any(primary in link_text for primary in ['buy', 'order', 'sign up', 'start', 'get'])
                })
        
        # Extract buttons (limit to first 10)
        for button in soup.find_all('button')[:10]:
            button_text = button.get_text(strip=True).lower()
            if any(keyword in button_text for keyword in cta_keywords):
                analysis['cta_buttons'].append({
                    'text': button.get_text(strip=True)[:50],  # Limit text length
                    'type': 'button',
                    'is_primary': any(primary in button_text for primary in ['buy', 'order', 'sign up', 'start', 'get'])
                })
        
        # Extract forms (limit to first 5)
        for form in soup.find_all('form')[:5]:
            form_action = form.get('action', '')
            form_method = form.get('method', 'get')
            form_fields = []
            for input_field in form.find_all('input')[:10]:  # Limit fields per form
                field_type = input_field.get('type', 'text')
                field_name = input_field.get('name', '')
                if field_type != 'hidden':
                    form_fields.append({'type': field_type, 'name': field_name})
            
            analysis['forms'].append({
                'action': form_action,
                'method': form_method,
                'fields': form_fields,
                'field_count': len(form_fields)
            })
        
        # Extract images (limit to first 10)
        for img in soup.find_all('img')[:10]:
            src = img.get('src', '')
            alt = img.get('alt', '')
            if src:
                analysis['images'].append({
                    'src': src,
                    'alt': alt[:100],  # Limit alt text length
                    'has_alt': bool(alt.strip())
                })
        
        # Extract main text content (reduced limit)
        main_content = soup.find('main') or soup.find('article') or soup.find('div', class_=re.compile(r'content|main|body'))
        if main_content:
            analysis['text_content'] = main_content.get_text(strip=True)[:500]  # Reduced from 1000 chars
        else:
            # Fallback to body text
            body = soup.find('body')
            if body:
                analysis['text_content'] = body.get_text(strip=True)[:500]  # Reduced from 1000 chars
        
        # Check for contact information (use smaller text sample)
        contact_patterns = [r'\b\d{3}[-.]?\d{3}[-.]?\d{4}\b', r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b']
        page_text = soup.get_text()[:5000]  # Limit text for pattern matching
        analysis['has_contact_info'] = any(re.search(pattern, page_text) for pattern in contact_patterns)
        
        # Check for social proof elements (use smaller text sample)
        social_proof_keywords = ['testimonial', 'review', 'customer', 'client', 'trust', 'certified', 'award', 'rating', 'star', 'verified', 'guarantee', 'money-back']
        analysis['has_social_proof'] = any(keyword in page_text.lower() for keyword in social_proof_keywords)
        
        # Analyze page structure
        analysis['page_structure'] = {
            'has_navigation': bool(soup.find('nav')),
            'has_footer': bool(soup.find('footer')),
            'has_sidebar': bool(soup.find('aside')),
            'is_responsive': 'viewport' in str(soup.find('meta', attrs={'name': 'viewport'})),
            'word_count': len(page_text.split()),
            'paragraph_count': len(soup.find_all('p')),
            'list_count': len(soup.find_all(['ul', 'ol'])),
            'has_breadcrumbs': bool(soup.find(attrs={'class': re.compile(r'breadcrumb', re.I)})),
            'has_search': bool(soup.find('input', attrs={'type': 'search'})) or bool(soup.find(attrs={'class': re.compile(r'search', re.I)}))
        }
        
        # UX Elements analysis
        analysis['ux_elements'] = {
            'has_hero_section': bool(soup.find(attrs={'class': re.compile(r'hero|banner|header', re.I)})),
            'has_testimonials': bool(soup.find(attrs={'class': re.compile(r'testimonial|review', re.I)})),
            'has_pricing': bool(soup.find(attrs={'class': re.compile(r'pricing|price', re.I)})),
            'has_faq': bool(soup.find(attrs={'class': re.compile(r'faq|question', re.I)})),
            'has_newsletter_signup': bool(soup.find(attrs={'class': re.compile(r'newsletter|subscribe', re.I)})),
            'has_live_chat': bool(soup.find(attrs={'class': re.compile(r'chat|support', re.I)})),
            'has_progress_indicators': bool(soup.find(attrs={'class': re.compile(r'progress|step', re.I)})),
            'has_loading_states': bool(soup.find(attrs={'class': re.compile(r'loading|spinner', re.I)}))
        }
        
        # Performance indicators
        analysis['performance_indicators'] = {
            'total_images': len(soup.find_all('img')),
            'images_without_alt': len([img for img in soup.find_all('img') if not img.get('alt', '').strip()]),
            'total_links': len(soup.find_all('a')),
            'broken_links': 0,  # Would need to check each link
            'inline_styles': len(soup.find_all(attrs={'style': True})),
            'external_scripts': len(soup.find_all('script', attrs={'src': True})),
            'has_compression_hints': 'gzip' in str(soup) or 'deflate' in str(soup),
            'has_caching_hints': bool(soup.find('meta', attrs={'http-equiv': 'cache-control'}))
        }
        
        return analysis
        
    except Exception as e:
        logger.error(f"Error analyzing page {page_url}: {e}")
        return {
            'url': page_url,
            'error': str(e),
            'title': 'Error analyzing page',
            'meta_description': '',
            'headings': [],
            'cta_buttons': [],
            'forms': [],
            'images': [],
            'text_content': '',
            'has_contact_info': False,
            'has_social_proof': False,
            'page_structure': {}
        }


@marketing_bp.route('/mcp/tools/lookup_board_releases', methods=['POST'])
def lookup_board_releases():
    """
    Return board releases and the default unreleased version for a project.

    Request JSON: { "project_key": "ACME" }
    """
    data = request.json or {}
    project_key = str(data.get("project_key") or "").strip().upper()
    if not project_key:
        return jsonify({"ok": False, "error": "project_key is required"}), 400
    from bigas.tickets.releases import lookup_board_release_defaults

    result = lookup_board_release_defaults(project_key)
    return jsonify({"ok": True, **result})


@marketing_bp.route('/mcp/tools/publish_passorfund_case_blog', methods=['POST'])
def publish_passorfund_case_blog_endpoint():
    """
    Biweekly job: latest Pass or Fund case + full ACME deal memo → content PRs.

    Cloud Scheduler: Fridays 09:00 Europe/Stockholm with body
    ``{"every_n_weeks": 2}`` (epoch 2026-12-04). Auth: X-Bigas-Access-Key.

    Optional body:
      dry_run, force, slug, every_n_weeks, post_to_discord, update_pof_allowlist
    """
    data = request.get_json(silent=True) or {}
    is_valid, error_msg = validate_request_data(data if isinstance(data, dict) else {})
    if not is_valid:
        return jsonify({"ok": False, "error": error_msg}), 400
    try:
        every_n_weeks = int(data.get("every_n_weeks") or 2)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "every_n_weeks must be an integer"}), 400
    try:
        from bigas.resources.marketing.passorfund_case_blog import (
            PassOrFundBlogError,
            publish_passorfund_case_blog,
        )

        result = publish_passorfund_case_blog(
            dry_run=request_flag(data, "dry_run", False),
            force=request_flag(data, "force", False),
            every_n_weeks=every_n_weeks,
            slug=(str(data.get("slug") or "").strip() or None),
            post_to_discord_flag=request_flag(data, "post_to_discord", True),
            update_pof_allowlist=request_flag(data, "update_pof_allowlist", True),
        )
        status = 200
        if result.get("status") == "skipped_cadence":
            status = 200
        return jsonify(result), status
    except PassOrFundBlogError as exc:
        logger.warning("publish_passorfund_case_blog: %s", exc)
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        logger.error("publish_passorfund_case_blog failed: %s", traceback.format_exc())
        return jsonify({"ok": False, "error": sanitize_error_message(str(exc))}), 500

