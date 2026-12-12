"""Marketing MCP routes: google_ads."""
from bigas.resources.marketing.endpoints._common import *
from bigas.resources.marketing.endpoints import _common as _m

def _post_google_ads_portfolio_to_discord(
    webhook_url: str,
    model: str,
    portfolio_result: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Generate a Google Ads portfolio summary via LLM and post it to Discord.
    """
    prompt_cfg = AD_SUMMARY_PROMPTS.get(("google_ads", "portfolio"))
    if not prompt_cfg:
        raise RuntimeError("Prompt configuration missing for Google Ads portfolio")

    system_prompt = prompt_cfg["system"]
    payload = {
        "summary": portfolio_result.get("summary") or {},
        "request_metadata": portfolio_result.get("request_metadata") or {},
        "sample_rows": (portfolio_result.get("rows") or [])[:50],
    }
    user_prompt = prompt_cfg["user_template"].format(
        payload=json.dumps(payload, indent=2),
    )

    llm, _ = get_llm_client(feature="marketing", explicit_model=model)
    analysis_text = llm.complete(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        max_tokens=1100,
        temperature=0.4,
        timeout=40,
    )

    meta = portfolio_result.get("request_metadata") or {}
    date_range_s = f"{meta.get('start_date')}–{meta.get('end_date')}"
    customer_id = meta.get("customer_id")

    report_level = (meta.get("report_level") or "campaign").strip().lower()
    level_label = {
        "campaign": "Campaign-level",
        "ad": "Ad-level creative",
        "audience_breakdown": "Audience-breakdown",
    }.get(report_level, "Campaign-level")
    discord_message = (
        "## 📊 Google Ads Portfolio Report\n\n"
        f"{analysis_text}\n\n"
        "---\n"
        f"_{level_label} performance for {date_range_s} (customer {customer_id})._"
    )
    post_long_to_discord(webhook_url, discord_message)

    return {
        "posted": True,
        "webhook_url": webhook_url,
        "model": model,
    }

def _run_google_ads_portfolio_job(app_obj: Any, job_id: str, payload: Dict[str, Any]) -> None:
    _run_async_tool_job(
        app_obj=app_obj,
        job_id=job_id,
        payload=payload,
        tool_path="/mcp/tools/run_google_ads_portfolio_report",
        tool_label="Google Ads portfolio",
    )

@marketing_bp.route('/mcp/tools/google_ads_health_check', methods=['GET'])
def google_ads_health_check():
    """
    Smoke test Google Ads API access:
    - ADC credentials with the adwords scope
    - GOOGLE_ADS_DEVELOPER_TOKEN
    - ListAccessibleCustomers (no customer_id required)

    Use this to verify setup and discover customer IDs for GOOGLE_ADS_CUSTOMER_ID.
    """
    try:
        from bigas.resources.marketing.google_ads_service import (
            GoogleAdsApiError,
            GoogleAdsAuthError,
            GoogleAdsService,
        )

        configured_customer_id = (os.environ.get("GOOGLE_ADS_CUSTOMER_ID") or "").replace("-", "").strip() or None
        configured_login_customer_id = (
            (os.environ.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID") or "").replace("-", "").strip() or None
        )

        svc = GoogleAdsService()
        resource_names = svc.list_accessible_customers()
        customer_ids: List[str] = []
        for name in resource_names:
            if not isinstance(name, str):
                continue
            # resourceNames look like "customers/1234567890"
            cid = name.split("/")[-1].replace("-", "").strip()
            if cid and cid not in customer_ids:
                customer_ids.append(cid)

        # ListAccessibleCustomers returns accounts the identity can open directly
        # (often only the MCC). A client id reached via login-customer-id is absent.
        direct_ok = bool(configured_customer_id and configured_customer_id in customer_ids)
        login_ok = bool(
            configured_login_customer_id and configured_login_customer_id in customer_ids
        )
        configured_ok = direct_ok or bool(configured_customer_id and login_ok)
        hint = None
        if not customer_ids:
            hint = (
                "No accessible customers. In Google Ads, grant the Cloud Run service account "
                "(or your local ADC user) access to the Ads account or MCC, then retry."
            )
        elif configured_customer_id and login_ok and not direct_ok:
            hint = (
                f"GOOGLE_ADS_LOGIN_CUSTOMER_ID={configured_login_customer_id} is accessible. "
                f"GOOGLE_ADS_CUSTOMER_ID={configured_customer_id} is a client account under that "
                "manager (MCC), so ListAccessibleCustomers does not list it."
            )
        elif configured_customer_id and not configured_ok:
            hint = (
                f"GOOGLE_ADS_CUSTOMER_ID={configured_customer_id} is set but not in the "
                "accessible list. Pick an id from customer_ids, or set GOOGLE_ADS_LOGIN_CUSTOMER_ID "
                "to your manager (MCC) account when querying a client account."
            )
        elif not configured_customer_id and customer_ids:
            hint = (
                "Set GOOGLE_ADS_CUSTOMER_ID to one of customer_ids (hyphens optional). "
                "If you use an MCC, also set GOOGLE_ADS_LOGIN_CUSTOMER_ID to the manager id."
            )

        # Non-strings (for example protobuf values) are not JSON serializable.
        safe_resource_names = [str(name) for name in resource_names if name][:50]

        return jsonify(
            {
                "status": "success",
                "accessible_customers_count": len(customer_ids),
                "customer_ids": customer_ids[:50],
                "resource_names": safe_resource_names,
                "configured_customer_id": configured_customer_id,
                "configured_login_customer_id": configured_login_customer_id,
                "configured_customer_accessible": configured_ok if configured_customer_id else None,
                "hint": hint,
            }
        )
    except ValueError as e:
        # Missing developer token / bad config
        return jsonify({"error": sanitize_error_message(str(e))}), 400
    except GoogleAdsAuthError as e:
        logger.error("Google Ads auth error in google_ads_health_check: %s", e)
        return jsonify({"error": sanitize_error_message(str(e))}), 401
    except GoogleAdsApiError as e:
        logger.error(
            "Google Ads API error in google_ads_health_check: status=%s body=%s",
            e.status_code,
            (e.response_text or "")[:500],
        )
        body: Dict[str, Any] = {"error": sanitize_error_message(str(e))}
        if e.status_code is not None:
            body["google_ads_status"] = e.status_code
        return jsonify(body), 502 if (e.status_code or 500) >= 500 else 400
    except Exception as e:
        logger.error("Error in google_ads_health_check: %s", traceback.format_exc())
        return jsonify({"error": sanitize_error_message(str(e))}), 500

@marketing_bp.route('/mcp/tools/fetch_google_ads_recommendations', methods=['POST'])
def fetch_google_ads_recommendations():
    """
    Read-only Google Ads Recommendations (Optimization Score suggestions).

    Request JSON:
      - customer_id: optional override for GOOGLE_ADS_CUSTOMER_ID
      - login_customer_id: optional MCC override for GOOGLE_ADS_LOGIN_CUSTOMER_ID
      - include_dismissed: include dismissed recommendations (default false)
      - recommendation_types: optional list of type enums (e.g. KEYWORD, CAMPAIGN_BUDGET)
      - include_optimization_score: include score + uplift-by-type (default true)

    Does not apply or dismiss recommendations.
    """
    try:
        from bigas.resources.marketing.google_ads_service import (
            GoogleAdsApiError,
            GoogleAdsAuthError,
            GoogleAdsService,
        )

        data = request.get_json(silent=True) or {}
        customer_id = str(
            data.get("customer_id") or os.environ.get("GOOGLE_ADS_CUSTOMER_ID") or ""
        ).replace("-", "").strip()
        if not customer_id:
            return jsonify(
                {
                    "error": (
                        "customer_id is required. Pass it in the request or set "
                        "GOOGLE_ADS_CUSTOMER_ID."
                    )
                }
            ), 400
        if not customer_id.isdigit():
            return jsonify({"error": "customer_id must be digits."}), 400

        login_customer_id = str(
            data.get("login_customer_id")
            or os.environ.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID")
            or ""
        ).replace("-", "").strip() or None
        include_dismissed = bool(data.get("include_dismissed", False))
        include_optimization_score = bool(data.get("include_optimization_score", True))
        raw_types = data.get("recommendation_types") or []
        if isinstance(raw_types, str):
            raw_type_list = [raw_types]
        elif isinstance(raw_types, list):
            raw_type_list = list(raw_types)
        else:
            return jsonify({"error": "recommendation_types must be a string or array of strings"}), 400
        recommendation_types: List[str] = []
        for raw in raw_type_list:
            token = str(raw).strip().upper()
            if not token:
                continue
            if re.fullmatch(r"[A-Z0-9_]+", token) is None:
                return jsonify(
                    {
                        "error": (
                            "recommendation_types must be enum names like KEYWORD or CAMPAIGN_BUDGET"
                        )
                    }
                ), 400
            recommendation_types.append(token)

        svc = GoogleAdsService(login_customer_id=login_customer_id)
        result = svc.fetch_recommendations(
            customer_id,
            include_dismissed=include_dismissed,
            recommendation_types=recommendation_types or None,
            include_optimization_score=include_optimization_score,
        )
        return jsonify({"status": "success", **result})
    except ValueError as e:
        return jsonify({"error": sanitize_error_message(str(e))}), 400
    except GoogleAdsAuthError as e:
        logger.error("Google Ads auth error in fetch_google_ads_recommendations: %s", e)
        return jsonify({"error": sanitize_error_message(str(e))}), 401
    except GoogleAdsApiError as e:
        logger.error(
            "Google Ads API error in fetch_google_ads_recommendations: status=%s body=%s",
            e.status_code,
            (e.response_text or "")[:500],
        )
        body: Dict[str, Any] = {"error": sanitize_error_message(str(e))}
        if e.status_code is not None:
            body["google_ads_status"] = e.status_code
        return jsonify(body), 502 if (e.status_code or 500) >= 500 else 400
    except Exception as e:
        logger.error("Error in fetch_google_ads_recommendations: %s", traceback.format_exc())
        return jsonify({"error": sanitize_error_message(str(e))}), 500

@marketing_bp.route('/mcp/tools/run_google_ads_portfolio_report_async', methods=['POST'])
def run_google_ads_portfolio_report_async():
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data)
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    timeout_seconds = int(data.get("timeout_seconds") or 300)
    timeout_seconds = max(10, min(timeout_seconds, 900))

    app_obj = current_app._get_current_object()
    access_header = app_obj.config.get("BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key")
    request_key = (request.headers.get(access_header) or "").strip()
    if request_key:
        data["_internal_access_key"] = request_key

    job_id = _create_async_job(data, timeout_seconds=timeout_seconds)
    t = threading.Thread(
        target=_run_google_ads_portfolio_job,
        args=(app_obj, job_id, data),
        daemon=True,
    )
    t.start()

    return jsonify(
        {
            "status": "accepted",
            "job_id": job_id,
            "poll_after_seconds": 5,
            "timeout_seconds": timeout_seconds,
        }
    )

@marketing_bp.route('/mcp/tools/run_google_ads_portfolio_report', methods=['POST'])
def run_google_ads_portfolio_report():
    """
    Run a Google Ads performance portfolio report.

    Request JSON:
      - customer_id: optional (default: GOOGLE_ADS_CUSTOMER_ID)
      - login_customer_id: optional (default: GOOGLE_ADS_LOGIN_CUSTOMER_ID)
      - report_level: campaign | ad | audience_breakdown (default: campaign)
      - breakdowns: optional list for audience_breakdown (device | network | day_of_week)
      - start_date, end_date: YYYY-MM-DD (optional; default last 30 days)
      - store_raw: optional bool (default: false)
      - store_enriched: optional bool (default: false)
      - post_to_discord: optional bool (default: false)
      - discord_webhook_url: optional override (else DISCORD_WEBHOOK_URL_MARKETING / DISCORD_WEBHOOK_URL)
      - llm_model: optional model name for AI summary (optional; when omitted uses BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model)
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data)
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    run_async = bool(data.get("async", False)) and not bool(data.get("_internal_async_worker", False))
    timeout_seconds = int(data.get("timeout_seconds") or 300)
    timeout_seconds = max(10, min(timeout_seconds, 900))
    if run_async:
        app_obj = current_app._get_current_object()
        access_header = app_obj.config.get("BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key")
        request_key = (request.headers.get(access_header) or "").strip()
        if request_key:
            data["_internal_access_key"] = request_key
        job_id = _create_async_job(data, timeout_seconds=timeout_seconds)
        t = threading.Thread(
            target=_run_google_ads_portfolio_job,
            args=(app_obj, job_id, data),
            daemon=True,
        )
        t.start()
        return jsonify(
            {
                "status": "accepted",
                "job_id": job_id,
                "poll_after_seconds": 5,
                "timeout_seconds": timeout_seconds,
            }
        )

    start_date_s = (data.get("start_date") or "").strip() or None
    end_date_s = (data.get("end_date") or "").strip() or None
    customer_id = (data.get("customer_id") or os.environ.get("GOOGLE_ADS_CUSTOMER_ID") or "").strip()
    login_customer_id = (data.get("login_customer_id") or os.environ.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID") or "").strip() or None
    report_level = (data.get("report_level") or "campaign").strip().lower()
    if report_level not in {"campaign", "ad", "audience_breakdown"}:
        return jsonify({"error": "report_level must be one of: campaign, ad, audience_breakdown"}), 400
    raw_breakdowns = data.get("breakdowns") or []
    if raw_breakdowns and not isinstance(raw_breakdowns, list):
        return jsonify({"error": "breakdowns must be a list when provided"}), 400
    breakdowns = [str(b).strip() for b in raw_breakdowns if str(b).strip()]

    store_raw = bool(data.get("store_raw", False))
    store_enriched = bool(data.get("store_enriched", False))
    post_to_discord = bool(data.get("post_to_discord", False))
    webhook_url = (
        (data.get("discord_webhook_url") or "").strip()
        or os.environ.get("DISCORD_WEBHOOK_URL_MARKETING")
        or os.environ.get("DISCORD_WEBHOOK_URL")
    )
    model = resolve_marketing_model(data.get("llm_model"))

    try:
        storage = None
        if store_raw or store_enriched:
            from bigas.resources.marketing.storage_service import StorageService
            storage = StorageService()

        result = run_google_ads_campaign_portfolio(
            start_date_s=start_date_s,
            end_date_s=end_date_s,
            customer_id=customer_id,
            login_customer_id=login_customer_id,
            report_level=report_level,
            breakdowns=breakdowns,
            store_raw=store_raw,
            store_enriched=store_enriched,
            storage=storage,
        )

        discord_info = None
        if post_to_discord and webhook_url:
            discord_info = _post_google_ads_portfolio_to_discord(
                webhook_url=webhook_url,
                model=model,
                portfolio_result=result,
            )

        payload = dict(result)
        if discord_info:
            payload["discord"] = discord_info
        return jsonify(payload)
    except Exception:
        logger.error("Error in run_google_ads_portfolio_report: %s", traceback.format_exc())
        sanitized_error = sanitize_error_message(str(traceback.format_exc()))
        return jsonify({"error": sanitized_error}), 500
