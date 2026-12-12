"""Marketing MCP routes: cross_platform."""
from bigas.resources.marketing.endpoints._common import *
from bigas.resources.marketing.endpoints.google_ads import run_google_ads_portfolio_report
from bigas.resources.marketing.endpoints.linkedin import (
    _build_linkedin_compact_payload,
    fetch_linkedin_ad_analytics_report,
    run_linkedin_portfolio_report,
)
from bigas.resources.marketing.endpoints.meta import run_meta_portfolio_report
from bigas.resources.marketing.endpoints.reddit import (
    _build_reddit_compact_payload,
    run_reddit_portfolio_report,
)

def _run_cross_platform_job(app_obj: Any, job_id: str, payload: Dict[str, Any]) -> None:
    _run_async_tool_job(
        app_obj=app_obj,
        job_id=job_id,
        payload=payload,
        tool_path="/mcp/tools/run_cross_platform_marketing_analysis",
        tool_label="Cross-platform marketing",
    )

@marketing_bp.route('/mcp/tools/run_cross_platform_marketing_analysis_async', methods=['POST'])
def run_cross_platform_marketing_analysis_async():
    """
    Async cross-platform report. Returns job_id immediately; poll with get_job_status and get_job_result.
    Use this when the sync endpoint would time out (e.g. LinkedIn + Reddit + Google Ads + Meta + LLM can take 10+ min).
    """
    data = request.json or {}
    timeout_seconds = int(data.get("timeout_seconds") or 900)
    timeout_seconds = max(60, min(timeout_seconds, 3600))

    app_obj = current_app._get_current_object()
    access_header = app_obj.config.get("BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key")
    request_key = (request.headers.get(access_header) or "").strip()
    if request_key:
        data["_internal_access_key"] = request_key

    job_id = _create_async_job(data, timeout_seconds=timeout_seconds)

    t = threading.Thread(
        target=_run_cross_platform_job,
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

@marketing_bp.route('/mcp/tools/run_cross_platform_marketing_analysis', methods=['POST'])
def run_cross_platform_marketing_analysis():
    """
    Run fresh LinkedIn, Reddit, Google Ads, and Meta portfolio reports (default last 30 days), then compare
    them with an AI marketing analyst and post a single Discord report: summary, key data
    points, and recommendation on where to spend more budget (e.g. LinkedIn focus X, Reddit focus Y, Google Ads focus Z, Meta focus W).

    Request JSON:
      - relative_range: LAST_30_DAYS | LAST_7_DAYS | LAST_90_DAYS (default: LAST_30_DAYS)
      - account_urn: optional LinkedIn account (default: LINKEDIN_AD_ACCOUNT_URN)
      - account_id: optional Reddit account (default: REDDIT_AD_ACCOUNT_ID)
      - customer_id: optional Google Ads customer (default: GOOGLE_ADS_CUSTOMER_ID); if missing, Google Ads is skipped
      - meta_account_id: optional Meta ad account (default: META_AD_ACCOUNT_ID); if missing, Meta is skipped
      - llm_model: optional (optional; when omitted uses BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model)
      - sample_limit: optional max rows per platform for comparison (default: 50)

    Flow: run LinkedIn, Reddit, Google Ads, and Meta portfolio reports in parallel (each posts its report + progress),
    then build combined payload -> LLM analyst -> post cross-platform summary to Discord.
    Deploy uses request timeout 900s (15 min). For longer runs or to avoid timeouts, use
    run_cross_platform_marketing_analysis_async and poll get_job_status / get_job_result.
    """
    data = request.json or {}
    relative_range = (data.get("relative_range") or "LAST_30_DAYS").strip().upper()
    if relative_range not in ("LAST_7_DAYS", "LAST_30_DAYS", "LAST_90_DAYS"):
        relative_range = "LAST_30_DAYS"

    # Compute date range for Google Ads (and fallback) from relative_range
    _end = date.today()
    if relative_range == "LAST_7_DAYS":
        _start = _end - timedelta(days=6)
    elif relative_range == "LAST_90_DAYS":
        _start = _end - timedelta(days=89)
    else:
        _start = _end - timedelta(days=29)
    _start_s = _start.isoformat()
    _end_s = _end.isoformat()

    account_urn = (data.get("account_urn") or os.environ.get("LINKEDIN_AD_ACCOUNT_URN") or "").strip()
    if account_urn.isdigit():
        account_urn = f"urn:li:sponsoredAccount:{account_urn}"

    account_id = (data.get("account_id") or os.environ.get("REDDIT_AD_ACCOUNT_ID") or "").strip()
    if not account_id:
        return jsonify({"error": "account_id is required (or set REDDIT_AD_ACCOUNT_ID)."}), 400

    google_ads_customer_id = (data.get("customer_id") or os.environ.get("GOOGLE_ADS_CUSTOMER_ID") or "").strip()
    meta_account_id = (data.get("meta_account_id") or os.environ.get("META_AD_ACCOUNT_ID") or "").strip()

    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL_MARKETING") or os.environ.get("DISCORD_WEBHOOK_URL")
    sample_limit = int(data.get("sample_limit") or 50)
    model = resolve_marketing_model(data.get("llm_model"))

    try:
        import concurrent.futures

        from bigas.resources.marketing.storage_service import StorageService
        storage = StorageService()

        if not account_urn:
            return jsonify({"error": "account_urn is required (or set LINKEDIN_AD_ACCOUNT_URN)."}), 400

        linkedin_payload_req = {
            "account_urn": account_urn,
            "discovery_relative_range": relative_range,
            "store_raw": data.get("store_raw", True),
            "force_refresh": bool(data.get("force_refresh", False)),
            "llm_model": model,
            "post_to_discord": True,
        }
        reddit_payload_req = {
            "account_id": account_id,
            "relative_range": relative_range,
            "store_raw": data.get("store_raw", True),
            "force_refresh": bool(data.get("force_refresh", False)),
            "llm_model": model,
            "post_to_discord": True,
        }
        google_ads_payload_req = {
            "start_date": _start_s,
            "end_date": _end_s,
            "customer_id": google_ads_customer_id or None,
            "store_raw": data.get("store_raw", True),
            "store_enriched": data.get("store_enriched", False),
            "post_to_discord": True,
        }
        meta_payload_req = {
            "start_date": _start_s,
            "end_date": _end_s,
            "account_id": meta_account_id or None,
            "store_raw": data.get("store_raw", True),
            "store_enriched": data.get("store_enriched", False),
            "post_to_discord": True,
        }

        app_obj = current_app._get_current_object()

        def _call_local_endpoint(func, *, path: str, json_payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
            with app_obj.app_context():
                with app_obj.test_request_context(path=path, method="POST", json=json_payload):
                    resp = func()
            if isinstance(resp, tuple):
                resp, status = resp[0], resp[1]
            else:
                status = resp.status_code if hasattr(resp, "status_code") else 200
            body = resp.get_json() if hasattr(resp, "get_json") else {}
            return int(status or 0), (body if isinstance(body, dict) else {})

        platforms_note = "LinkedIn + Reddit" + (" + Google Ads" if google_ads_customer_id else "") + (" + Meta" if meta_account_id else "")
        if webhook_url:
            post_to_discord(
                webhook_url,
                f"⏳ **Cross-platform run started** for `{relative_range}`. Running {platforms_note} portfolio reports in parallel…",
            )

        li_status = rd_status = ga_status = meta_status = 0
        li_body = rd_body = ga_body = meta_body = {}

        futures = []
        fut_li = fut_rd = fut_ga = fut_meta = None
        max_workers = 2 + (1 if google_ads_customer_id else 0) + (1 if meta_account_id else 0)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
            fut_li = ex.submit(
                _call_local_endpoint,
                run_linkedin_portfolio_report,
                path="/mcp/tools/run_linkedin_portfolio_report",
                json_payload=linkedin_payload_req,
            )
            fut_rd = ex.submit(
                _call_local_endpoint,
                run_reddit_portfolio_report,
                path="/mcp/tools/run_reddit_portfolio_report",
                json_payload=reddit_payload_req,
            )
            futures = [fut_li, fut_rd]
            if google_ads_customer_id:
                fut_ga = ex.submit(
                    _call_local_endpoint,
                    run_google_ads_portfolio_report,
                    path="/mcp/tools/run_google_ads_portfolio_report",
                    json_payload=google_ads_payload_req,
                )
                futures.append(fut_ga)
            if meta_account_id:
                fut_meta = ex.submit(
                    _call_local_endpoint,
                    run_meta_portfolio_report,
                    path="/mcp/tools/run_meta_portfolio_report",
                    json_payload=meta_payload_req,
                )
                futures.append(fut_meta)

            for fut in concurrent.futures.as_completed(futures):
                status, body = fut.result()
                if fut is fut_li:
                    li_status, li_body = status, body
                    if webhook_url:
                        _dr = li_body.get("date_range") or {}
                        _start = (_dr.get("start_date") or "?")
                        _end = (_dr.get("end_date") or "?")
                        post_to_discord(
                            webhook_url,
                            f"📊 **Cross-platform run:** LinkedIn portfolio step finished for {_start}–{_end}.",
                        )
                elif fut is fut_rd:
                    rd_status, rd_body = status, body
                    if webhook_url:
                        _dr = rd_body.get("date_range") or {}
                        _start = (_dr.get("start_date") or "?")
                        _end = (_dr.get("end_date") or "?")
                        post_to_discord(
                            webhook_url,
                            f"📊 **Cross-platform run:** Reddit portfolio step finished for {_start}–{_end}.",
                        )
                elif fut is fut_ga:
                    ga_status, ga_body = status, body
                    if webhook_url:
                        _meta = ga_body.get("request_metadata") or {}
                        _start = _meta.get("start_date") or "?"
                        _end = _meta.get("end_date") or "?"
                        post_to_discord(
                            webhook_url,
                            f"📊 **Cross-platform run:** Google Ads portfolio step finished for {_start}–{_end}.",
                        )
                elif fut is fut_meta:
                    meta_status, meta_body = status, body
                    if webhook_url:
                        _meta_meta = meta_body.get("request_metadata") or {}
                        _start = _meta_meta.get("start_date") or "?"
                        _end = _meta_meta.get("end_date") or "?"
                        post_to_discord(
                            webhook_url,
                            f"📊 **Cross-platform run:** Meta portfolio step finished for {_start}–{_end}.",
                        )

        if li_status != 200 or li_body.get("error"):
            return (
                jsonify(li_body if isinstance(li_body, dict) else {"error": "LinkedIn portfolio report failed"}),
                li_status if li_status >= 400 else 500,
            )
        if rd_status != 200 or rd_body.get("error"):
            return (
                jsonify(rd_body if isinstance(rd_body, dict) else {"error": "Reddit portfolio report failed"}),
                rd_status if rd_status >= 400 else 500,
            )

        li_date_range = li_body.get("date_range") or {}
        rd_date_range = rd_body.get("date_range") or {}

        li_enriched_path = (li_body.get("enriched_storage_path") or "").strip()
        rd_enriched_path = (rd_body.get("enriched_storage_path") or "").strip()

        _meta_req = (meta_body.get("request_metadata") or {}) if meta_account_id else {}
        start_date_s = (li_date_range.get("start_date") or rd_date_range.get("start_date") or _meta_req.get("start_date") or _start_s)
        end_date_s = (li_date_range.get("end_date") or rd_date_range.get("end_date") or _meta_req.get("end_date") or _end_s)

        # If LinkedIn used portfolio summarizer (no single enriched path), fetch CREATIVE ad analytics for comparison
        if not li_enriched_path and start_date_s and end_date_s:
            fetch_li_payload = {
                "account_urn": account_urn,
                "start_date": start_date_s,
                "end_date": end_date_s,
                "pivot": "CREATIVE",
                "store_raw": True,
                "force_refresh": False,
                "include_entity_names": True,
            }
            fetch_status, fetch_body = _call_local_endpoint(
                fetch_linkedin_ad_analytics_report,
                path="/mcp/tools/fetch_linkedin_ad_analytics_report",
                json_payload=fetch_li_payload,
            )
            if fetch_status == 200:
                li_enriched_path = (fetch_body.get("enriched_storage_path") or "").strip()

        # Build compact payloads for comparison
        linkedin_compact = _build_linkedin_compact_payload(storage, li_enriched_path, sample_limit) if li_enriched_path else None
        if linkedin_compact and account_urn:
            try:
                from bigas.resources.marketing.linkedin_ads_service import LinkedInAdsService
                svc = LinkedInAdsService()
                acc = svc.get_ad_account(account_urn)
                api_currency = (acc.get("currency") or "").strip().upper()
                if api_currency:
                    linkedin_compact["currency"] = api_currency
            except Exception as e:
                logger.warning("LinkedIn ad account currency from API failed (using existing): %s", e)
        reddit_compact = _build_reddit_compact_payload(storage, rd_enriched_path, sample_limit) if rd_enriched_path else None
        google_ads_compact = None
        if google_ads_customer_id and ga_status == 200 and not ga_body.get("error"):
            ga_summary = ga_body.get("summary") or {}
            google_ads_compact = {
                "platform": "google_ads",
                "currency": (ga_summary.get("currency") or "").strip().upper() or None,
                "summary": ga_summary,
                "request_metadata": ga_body.get("request_metadata") or {},
                "sample_rows": (ga_body.get("rows") or [])[:sample_limit],
            }
        meta_compact = None
        if meta_account_id and meta_status == 200 and not meta_body.get("error"):
            meta_summary = meta_body.get("summary") or {}
            meta_compact = {
                "platform": "meta",
                "currency": (meta_summary.get("currency") or "").strip().upper() or None,
                "summary": meta_summary,
                "request_metadata": meta_body.get("request_metadata") or {},
                "sample_rows": (meta_body.get("rows") or [])[:sample_limit],
            }

        date_range_str = f"{start_date_s or '?'} to {end_date_s or '?'}"
        ga4_property_id = os.environ.get("GA4_PROPERTY_ID") or ""
        ga4_attribution = _get_ga4_paid_social_attribution(
            ga4_property_id,
            start_date_s or _start_s,
            end_date_s or _end_s,
        ) if (ga4_property_id and start_date_s and end_date_s) else {"note": "GA4 attribution skipped (no property ID or date range)", "by_source": []}
        combined = {
            "date_range": date_range_str,
            "platforms": {
                "linkedin": linkedin_compact if linkedin_compact else {"note": "No LinkedIn data available for comparison."},
                "reddit": reddit_compact if reddit_compact else {"note": "No Reddit data available for comparison."},
                "google_ads": google_ads_compact if google_ads_compact else {"note": "No Google Ads data available for comparison."},
                "meta": meta_compact if meta_compact else {"note": "No Meta Ads data available for comparison."},
            },
            "ga4_attribution": ga4_attribution,
        }

        if not linkedin_compact and not reddit_compact and not google_ads_compact and not meta_compact:
            no_data_msg = (
                "## 📊 Cross-Platform Marketing Budget Analysis\n\n"
                "No LinkedIn, Reddit, Google Ads, or Meta data was available for the period.\n\n"
                f"Date range: {date_range_str}\n\n"
                "No comparison was generated."
            )
            if webhook_url:
                post_long_to_discord(webhook_url, no_data_msg)
            return jsonify(
                {
                    "status": "success",
                    "had_data": False,
                    "discord_posted": bool(webhook_url),
                    "message": "no_data",
                    "date_range": {"start_date": start_date_s, "end_date": end_date_s},
                }
            )

        prompt_cfg = AD_SUMMARY_PROMPTS.get(("cross_platform", "budget_analysis"))
        if not prompt_cfg:
            return jsonify({"error": "Prompt configuration missing for cross-platform budget analysis"}), 500

        system_prompt = prompt_cfg["system"]
        user_prompt = prompt_cfg["user_template"].format(
            date_range=date_range_str,
            payload=json.dumps(combined, indent=2),
        )

        llm, _ = get_llm_client(feature="marketing", explicit_model=model)
        analysis_text = llm.complete(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=1200,
            temperature=0.4,
            timeout=60,
        )

        discord_message = (
            "## 📊 Cross-Platform Marketing Budget Analysis\n\n"
            f"{analysis_text}\n\n"
            "---\n"
            f"_LinkedIn + Reddit + Google Ads + Meta comparison for {date_range_str}. Sources: platform portfolio reports._"
        )
        if webhook_url:
            post_long_to_discord(webhook_url, discord_message)

        return jsonify(
            {
                "status": "success",
                "had_data": True,
                "discord_posted": bool(webhook_url),
                "used_model": model,
                "date_range": {"start_date": start_date_s, "end_date": end_date_s},
                "linkedin_enriched_path": li_enriched_path or None,
                "reddit_enriched_path": rd_enriched_path or None,
                "google_ads_included": bool(google_ads_compact),
                "meta_included": bool(meta_compact),
            }
        )
    except Exception as e:
        logger.error("Error in run_cross_platform_marketing_analysis: %s", traceback.format_exc())
        sanitized_error = sanitize_error_message(str(e))
        return jsonify({"error": sanitized_error}), 500
