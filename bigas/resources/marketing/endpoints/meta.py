"""Marketing MCP routes: meta."""
from bigas.resources.marketing.endpoints._common import *
from bigas.resources.marketing.endpoints import _common as _m

def _post_meta_portfolio_to_discord(
    webhook_url: str,
    model: str,
    portfolio_result: Dict[str, Any],
) -> Dict[str, Any]:
    """Generate a Meta Ads portfolio summary via LLM and post to Discord."""
    prompt_cfg = AD_SUMMARY_PROMPTS.get(("meta", "portfolio"))
    if not prompt_cfg:
        raise RuntimeError("Prompt configuration missing for Meta portfolio")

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
    account_id = meta.get("account_id")

    report_level = (meta.get("report_level") or "campaign").strip().lower()
    level_label = {
        "campaign": "Campaign-level",
        "ad": "Ad-level creative",
        "audience_breakdown": "Audience-breakdown",
    }.get(report_level, "Campaign-level")
    discord_message = (
        "## 📊 Meta Ads Portfolio Report\n\n"
        f"{analysis_text}\n\n"
        "---\n"
        f"_{level_label} performance for {date_range_s} (account {account_id})._"
    )
    post_long_to_discord(webhook_url, discord_message)

    return {
        "posted": True,
        "webhook_url": webhook_url,
        "model": model,
    }

def _run_meta_portfolio_job(app_obj: Any, job_id: str, payload: Dict[str, Any]) -> None:
    _run_async_tool_job(
        app_obj=app_obj,
        job_id=job_id,
        payload=payload,
        tool_path="/mcp/tools/run_meta_portfolio_report",
        tool_label="Meta portfolio",
    )

@marketing_bp.route('/mcp/tools/run_meta_portfolio_report_async', methods=['POST'])
def run_meta_portfolio_report_async():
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
        target=_run_meta_portfolio_job,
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

@marketing_bp.route('/mcp/tools/run_meta_portfolio_report', methods=['POST'])
def run_meta_portfolio_report():
    """
    Run a Meta (Facebook/Instagram) Ads portfolio report.

    Request JSON:
      - account_id: optional (default: META_AD_ACCOUNT_ID)
      - report_level: campaign | ad | audience_breakdown (default: campaign)
      - breakdowns: optional list of breakdown dimensions for audience_breakdown
      - include_targeting: optional bool (default: false) include ad set targeting config snapshot
      - start_date, end_date: YYYY-MM-DD (optional; default last 30 days)
      - store_raw: optional bool (default: false)
      - store_enriched: optional bool (default: false)
      - post_to_discord: optional bool (default: false)
      - discord_webhook_url: optional override
      - llm_model: optional (optional; when omitted uses BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model)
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
            target=_run_meta_portfolio_job,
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
    account_id = (data.get("account_id") or os.environ.get("META_AD_ACCOUNT_ID") or "").strip()
    report_level = (data.get("report_level") or "campaign").strip().lower()
    if report_level not in {"campaign", "ad", "audience_breakdown"}:
        return jsonify({"error": "report_level must be one of: campaign, ad, audience_breakdown"}), 400
    raw_breakdowns = data.get("breakdowns") or []
    if raw_breakdowns and not isinstance(raw_breakdowns, list):
        return jsonify({"error": "breakdowns must be a list when provided"}), 400
    breakdowns = [str(b).strip() for b in raw_breakdowns if str(b).strip()]
    include_targeting = bool(data.get("include_targeting", False))
    if not account_id:
        return jsonify({"error": "account_id is required (or set META_AD_ACCOUNT_ID)."}), 400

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

        result = run_meta_campaign_portfolio(
            start_date_s=start_date_s,
            end_date_s=end_date_s,
            account_id=account_id,
            report_level=report_level,
            breakdowns=breakdowns,
            include_targeting=include_targeting,
            store_raw=store_raw,
            store_enriched=store_enriched,
            storage=storage,
        )

        discord_info = None
        if post_to_discord and webhook_url:
            discord_info = _post_meta_portfolio_to_discord(
                webhook_url=webhook_url,
                model=model,
                portfolio_result=result,
            )

        payload = dict(result)
        if discord_info:
            payload["discord"] = discord_info
        return jsonify(payload)
    except Exception:
        logger.error("Error in run_meta_portfolio_report: %s", traceback.format_exc())
        sanitized_error = sanitize_error_message(str(traceback.format_exc()))
        return jsonify({"error": sanitized_error}), 500
