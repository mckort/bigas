"""Marketing MCP routes: reddit."""
from bigas.resources.marketing.endpoints._common import *
from bigas.resources.marketing.endpoints import _common as _m

def _normalize_reddit_spend(spend: Any, row: Optional[Dict[str, Any]] = None) -> Optional[float]:
    """
    Normalize Reddit report spend to a major-currency amount (e.g. EUR/USD).
    Reddit Reports API returns SPEND in micro (divide by 1e6). Values >= 1000 are treated as micro.
    """
    if row and spend is None:
        spend = row.get("amount_spent") or row.get("spend_amount")
    if spend is None:
        return None
    if isinstance(spend, dict):
        spend = spend.get("value") or spend.get("amount") or spend.get("value_micro") or spend.get("amount_micro")
    if spend is None:
        return None
    try:
        num = float(spend)
    except (TypeError, ValueError):
        return None
    if num <= 0:
        return num
    # Reddit Reports API: SPEND is in micro (divide by 1 million)
    if num >= 1000:
        by_micro = num / 1e6
        if by_micro < 1e5:
            return round(by_micro, 2)
    if num >= 1e6:
        return round(num / 1e6, 2)
    return round(num, 2)

def _normalize_audience_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Normalize Reddit audience report rows: spend (micro->EUR) and add ctr_pct, cpc per segment."""
    out = []
    for row in rows:
        if not isinstance(row, dict):
            out.append(row)
            continue
        row = dict(row)
        if row.get("spend") is not None:
            row["spend"] = _normalize_reddit_spend(row["spend"], row)
        try:
            imp = int(row.get("impressions") or 0)
            clk = int(row.get("clicks") or 0)
            reach = int(row.get("reach") or 0)
            spend = row.get("spend")
            if imp > 0:
                row["ctr_pct"] = round(100.0 * clk / imp, 2)
            else:
                row["ctr_pct"] = None
            if clk > 0 and spend is not None:
                row["cpc"] = round(float(spend) / clk, 2)
            else:
                row["cpc"] = None
            if imp > 0 and reach > 0:
                row["frequency"] = round(float(imp) / float(reach), 4)
            else:
                row["frequency"] = None
        except (TypeError, ValueError):
            row["ctr_pct"] = None
            row["cpc"] = None
            row["frequency"] = None
        out.append(row)
    return out

def _build_reddit_compact_payload(
    storage: Any,
    enriched_path: str,
    sample_limit: int = 50,
) -> Optional[Dict[str, Any]]:
    """Load enriched Reddit report from GCS and return compact payload for cross-platform analysis."""
    try:
        obj = storage.get_json(enriched_path)
        if not obj or not isinstance(obj, dict):
            return None
        payload = obj.get("payload") or {}
        enriched = payload.get("enriched_response") or {}
        if not isinstance(enriched, dict):
            return None
        elements = enriched.get("elements") or []
        if not elements:
            return None
        summary = enriched.get("summary") or {}
        context = enriched.get("context") or {}
        compact_rows = []
        for el in elements[:sample_limit]:
            if not isinstance(el, dict):
                continue
            compact_rows.append({
                "segments": el.get("segments") or [],
                "metrics": el.get("metrics") or {},
                "derived": el.get("derived") or {},
            })
        reddit_currency = context.get("spend_currency") or "EUR"
        reddit_currency = (reddit_currency.strip().upper() if isinstance(reddit_currency, str) else None) or "EUR"
        return {
            "platform": "reddit",
            "currency": reddit_currency,
            "source_blob": enriched_path,
            "summary": summary,
            "context": context,
            "sample_rows": compact_rows,
            "note": "Spend in context.spend_currency; do not sum across platforms/currencies.",
        }
    except Exception as e:
        logger.warning("_build_reddit_compact_payload failed for %s: %s", enriched_path, e)
        return None

@marketing_bp.route('/reddit/callback', methods=['GET'])
def reddit_oauth_callback():
    """
    OAuth redirect handler for Reddit Authorization Code flow.

    Reddit redirects the user's browser to this endpoint with:
      - code
      - state
      - error (if denied)

    SECURITY:
    - We intentionally do NOT log the query params to avoid leaking the auth code.
    """
    code = request.args.get("code")
    state = request.args.get("state")
    error = request.args.get("error")

    if error:
        return (
            f"""<!doctype html>
<html>
  <head><meta charset="utf-8"><title>Reddit OAuth Error</title></head>
  <body style="font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; padding: 24px;">
    <h2>Reddit OAuth error</h2>
    <p><b>error</b>: {error}</p>
    <p>You can close this tab.</p>
  </body>
</html>""",
            400,
            {"Content-Type": "text/html; charset=utf-8"},
        )

    if not code:
        return (
            """<!doctype html>
<html>
  <head><meta charset="utf-8"><title>Reddit OAuth Callback</title></head>
  <body style="font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; padding: 24px;">
    <h2>Reddit OAuth callback</h2>
    <p>No <code>code</code> query parameter was provided.</p>
    <p>You can close this tab.</p>
  </body>
</html>""",
            400,
            {"Content-Type": "text/html; charset=utf-8"},
        )

    safe_state = state or ""
    return (
        f"""<!doctype html>
<html>
  <head><meta charset="utf-8"><title>Reddit OAuth Callback</title></head>
  <body style="font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; padding: 24px;">
    <h2>Reddit OAuth callback received</h2>
    <p><b>state</b>: <code>{safe_state}</code></p>
    <p><b>code</b> (copy this):</p>
    <pre style="background:#f6f8fa; padding: 12px; border-radius: 8px; overflow:auto;">{code}</pre>
    <p>Next, exchange this code for tokens using POST /mcp/tools/reddit_exchange_code (or Reddit's /api/v1/access_token).</p>
    <p>You can close this tab.</p>
  </body>
</html>""",
        200,
        {"Content-Type": "text/html; charset=utf-8"},
    )

def _run_reddit_portfolio_job(app_obj: Any, job_id: str, payload: Dict[str, Any]) -> None:
    _run_async_tool_job(
        app_obj=app_obj,
        job_id=job_id,
        payload=payload,
        tool_path="/mcp/tools/run_reddit_portfolio_report",
        tool_label="Reddit portfolio",
    )

@marketing_bp.route('/mcp/tools/reddit_exchange_code', methods=['POST'])
def reddit_exchange_code():
    """
    Exchange Reddit OAuth authorization code for tokens.

    Uses REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET from the server environment.
    Reddit requires HTTP Basic Auth (client_id as user, client_secret as password).

    Request JSON:
      - code: authorization code from /reddit/callback (required)
      - redirect_uri: optional; defaults to this service's /reddit/callback URL
      - include_access_token: bool (default false). If true, returns access_token in response.

    Response:
      - refresh_token (use duration=permanent in authorize URL to get one)
      - access_token, expires_in, scope
      - access_token only in response if include_access_token=true
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data, required_fields=["code"])
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    code = (data.get("code") or "").strip()
    if not code:
        return jsonify({"error": "code is required"}), 400

    include_access_token = bool(data.get("include_access_token", False))

    redirect_uri = (data.get("redirect_uri") or "").strip()
    if not redirect_uri:
        proto = (request.headers.get("X-Forwarded-Proto") or request.scheme or "https").split(",")[0].strip()
        host = (request.headers.get("X-Forwarded-Host") or request.host).split(",")[0].strip()
        redirect_uri = f"{proto}://{host}/reddit/callback"

    client_id = (os.environ.get("REDDIT_CLIENT_ID") or "").strip()
    client_secret = (os.environ.get("REDDIT_CLIENT_SECRET") or "").strip()
    if not client_id or not client_secret:
        return jsonify({"error": "REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET must be set on the server."}), 500

    try:
        import base64
        basic_auth = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        token_resp = requests.post(
            "https://www.reddit.com/api/v1/access_token",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": "bigas-core/1.0 (Cloud Run)",
                "Authorization": f"Basic {basic_auth}",
            },
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
            },
            timeout=30,
        )

        if token_resp.status_code >= 400:
            body_preview = (token_resp.text or "")[:2000]
            retry_after = token_resp.headers.get("Retry-After")
            logger.error(
                "Reddit access_token exchange failed: status=%s retry_after=%s body=%s",
                token_resp.status_code,
                retry_after,
                body_preview,
            )
            if token_resp.status_code == 429:
                return (
                    jsonify(
                        {
                            "error": "Reddit token exchange rate-limited (429). Try again later.",
                            "retry_after": retry_after,
                        }
                    ),
                    429,
                )
            return (
                jsonify(
                    {
                        "error": f"Reddit token exchange failed ({token_resp.status_code})",
                        "details_preview": body_preview,
                    }
                ),
                502,
            )

        payload = token_resp.json() if token_resp.text else {}

        try:
            access_token = (payload.get("access_token") or "").strip()
            expires_in = int(payload.get("expires_in") or 0)
            if access_token and expires_in > 0:
                from bigas.resources.marketing.storage_service import StorageService

                now_ts = int(time.time())
                storage = StorageService()
                storage.store_json(
                    "secrets/reddit/access_token.json",
                    {
                        "access_token": access_token,
                        "obtained_at": now_ts,
                        "expires_in": expires_in,
                        "expires_at": now_ts + expires_in,
                        "scope": payload.get("scope"),
                        "note": "Stored by /mcp/tools/reddit_exchange_code",
                    },
                )
        except Exception:
            pass

        return jsonify(
            {
                "status": "success",
                "expires_in": payload.get("expires_in"),
                **({"access_token": payload.get("access_token")} if include_access_token else {}),
                "refresh_token": payload.get("refresh_token"),
                "scope": payload.get("scope"),
                "redirect_uri_used": redirect_uri,
                "note": "Set REDDIT_REFRESH_TOKEN to the refresh_token value (use duration=permanent when authorizing).",
            }
        )
    except Exception as e:
        logger.error(f"Error in reddit_exchange_code: {traceback.format_exc()}")
        sanitized_error = sanitize_error_message(str(e))
        return jsonify({"error": sanitized_error}), 500

@marketing_bp.route('/mcp/tools/reddit_ads_health_check', methods=['GET'])
def reddit_ads_health_check():
    """
    Smoke test Reddit Ads API: mint access token, then Get Me and list ad accounts (v3 flow).
    Use this to verify REDDIT_AD_ACCOUNT_ID or to discover your ad account IDs.
    """
    try:
        from bigas.resources.marketing.reddit_ads_service import (
            RedditAdsService,
            RedditAuthError,
            RedditApiError,
        )

        svc = RedditAdsService()
        me = svc.get_me()
        accounts = []
        account_list = []
        try:
            data = svc.list_ad_accounts()
            accounts = data.get("data") or data.get("ad_accounts") or data.get("results") or []
            if isinstance(accounts, dict):
                accounts = list(accounts.values()) if accounts else []
            if not isinstance(accounts, list):
                accounts = []
            for acc in accounts[:20]:
                if not isinstance(acc, dict):
                    continue
                acc_id = acc.get("id") or acc.get("ad_account_id") or acc.get("account_id")
                name = acc.get("name") or acc.get("account_name") or ""
                account_list.append({"id": acc_id, "name": name})
        except RedditApiError as e:
            if e.status_code == 404:
                return jsonify(
                    {
                        "status": "success",
                        "message": "Token works (Get Me succeeded). Listing ad accounts returned 404; paths may differ. Use REDDIT_AD_ACCOUNT_ID from Reddit Ads Manager.",
                        "me_preview": me,
                        "ad_accounts_count": 0,
                        "ad_accounts": [],
                    }
                )
            raise

        return jsonify(
            {
                "status": "success",
                "ad_accounts_count": len(accounts),
                "ad_accounts": account_list,
                "me_preview": me,
                "raw_preview": accounts[:5] if accounts else [],
            }
        )
    except RedditAuthError as e:
        logger.error(f"Reddit auth error in reddit_ads_health_check: {e} detail={getattr(e, 'detail', None)}")
        response_body = {"error": sanitize_error_message(str(e))}
        if getattr(e, "detail", None):
            response_body["reddit_error"] = e.detail
        if getattr(e, "response_body", None):
            response_body["reddit_response_body"] = e.response_body
        return jsonify(response_body), 401
    except Exception as e:
        logger.error(f"Error in reddit_ads_health_check: {traceback.format_exc()}")
        sanitized_error = sanitize_error_message(str(e))
        return jsonify({"error": sanitized_error}), 500

@marketing_bp.route('/mcp/tools/fetch_reddit_ad_analytics_report', methods=['POST'])
def fetch_reddit_ad_analytics_report():
    """
    Fetch Reddit Ads performance report for an ad account. Stores raw + enriched (normalized) in GCS.

    Request JSON:
      - account_id: Reddit ad account ID (required if not set in env REDDIT_AD_ACCOUNT_ID)
      - start_date / end_date: YYYY-MM-DD, or use relative_range: LAST_7_DAYS | LAST_30_DAYS
      - dimensions: optional list (default: campaign_id, ad_id, day)
      - metrics: optional list (default: impressions, clicks, spend, ctr, ecpc)
      - store_raw: bool (default: true)
      - force_refresh: bool (default: false)
    """
    data = request.json or {}
    today = datetime.utcnow().date()
    default_end = today
    default_start = default_end - timedelta(days=7)

    account_id = (data.get("account_id") or os.environ.get("REDDIT_AD_ACCOUNT_ID") or "").strip()
    relative_range_raw = (data.get("relative_range") or "").strip().upper()
    start_date_s = (data.get("start_date") or "").strip()
    end_date_s = (data.get("end_date") or "").strip()

    if not start_date_s or not end_date_s:
        if relative_range_raw:
            if relative_range_raw == "LAST_7_DAYS":
                end = today - timedelta(days=1)
                start = end - timedelta(days=6)
            elif relative_range_raw == "LAST_30_DAYS":
                end = today - timedelta(days=1)
                start = end - timedelta(days=29)
            else:
                return jsonify({"error": "relative_range must be one of: LAST_7_DAYS, LAST_30_DAYS"}), 400
            start_date_s = start_date_s or start.isoformat()
            end_date_s = end_date_s or end.isoformat()
    if not start_date_s:
        start_date_s = default_start.isoformat()
    if not end_date_s:
        end_date_s = default_end.isoformat()

    dimensions = data.get("dimensions")
    metrics_list = data.get("metrics")
    if dimensions is not None and not isinstance(dimensions, list):
        return jsonify({"error": "dimensions must be a list"}), 400
    if metrics_list is not None and not isinstance(metrics_list, list):
        return jsonify({"error": "metrics must be a list"}), 400
    store_raw = data.get("store_raw", True)
    force_refresh = bool(data.get("force_refresh", False))

    is_valid, error_msg = validate_date_range(start_date_s, end_date_s)
    if not is_valid:
        return jsonify({"error": error_msg}), 400
    if not account_id:
        return jsonify({"error": "account_id is required (or set REDDIT_AD_ACCOUNT_ID)."}), 400

    try:
        from bigas.resources.marketing.reddit_ads_service import RedditAdsService, RedditApiError
        from bigas.resources.marketing.storage_service import StorageService

        svc = RedditAdsService()
        start_d = date.fromisoformat(start_date_s)
        end_d = date.fromisoformat(end_date_s)

        analytics_request = AdsAnalyticsRequest(
            platform="reddit",
            endpoint="ad_performance",
            finder="report",
            account_urns=[account_id],
            start_date=start_date_s,
            end_date=end_date_s,
            time_granularity="DAILY",
            pivot="CAMPAIGN",
            pivots=None,
            fields=metrics_list,
        )
        cache_info = build_ads_cache_keys(
            request=analytics_request,
            primary_account_urn=account_id,
        )
        request_hash = cache_info["request_hash"]
        blob_name = cache_info["blob_name"]
        enriched_blob_name = cache_info["enriched_blob_name"]

        if store_raw and not force_refresh:
            storage = StorageService()
            if storage.blob_exists(blob_name):
                cached = storage.get_json(blob_name) or {}
                payload = cached.get("payload") or {}
                raw_data = payload.get("raw_response") or {}
                data_rows = raw_data.get("data") if isinstance(raw_data, dict) else []
                return jsonify(
                    {
                        "status": "success",
                        "from_cache": True,
                        "request_hash": request_hash,
                        "account_id": account_id,
                        "date_range": {"start_date": start_date_s, "end_date": end_date_s},
                        "elements_count": len(data_rows) if isinstance(data_rows, list) else None,
                        "storage_path": blob_name,
                        "enriched_storage_path": enriched_blob_name,
                    }
                )

        report_result = svc.get_performance_report(
            account_id=account_id,
            start_date=start_d,
            end_date=end_d,
            dimensions=dimensions,
            metrics=metrics_list,
        )
        raw_response = report_result.get("raw_response") or {}
        data_rows = report_result.get("data") or []
        if not isinstance(data_rows, list):
            data_rows = []

        # Normalize to Option A schema: segments, metrics (impressions, clicks, spend, reach), spend_currency, derived (ctr_pct, avg_cpc, frequency)
        # Reddit dashboard often shows a single currency (e.g. EUR) per account, but the API
        # can return different or mixed currencies. We normalize spend to a major unit and
        # track the per-row currency explicitly; the top-level context currency is derived
        # from the set of row currencies below.
        elements = []
        # Default fallback if no currency information is present in rows.
        default_currency = "EUR"
        for row in data_rows:
            if not isinstance(row, dict):
                continue
            seg_parts = []
            for k in ["campaign_id", "campaign_name", "ad_id", "ad_name", "day", "country", "community"]:
                v = row.get(k)
                if v is not None and str(v).strip():
                    seg_parts.append(f"{k}={v}")
            segments = seg_parts if seg_parts else [str(row)]
            imp = row.get("impressions")
            clk = row.get("clicks")
            reach = row.get("reach")
            spend = _normalize_reddit_spend(row.get("spend"), row)
            ctr = row.get("ctr")
            ecpc = row.get("ecpc")
            row_currency = (
                (row.get("currency") or row.get("spend_currency") or "")
                .strip()
                .upper()
                or default_currency
            )
            frequency = None
            try:
                imp_i = int(imp) if imp is not None else None
                reach_i = int(reach) if reach is not None else None
                if imp_i is not None and reach_i and reach_i > 0:
                    frequency = round(float(imp_i) / float(reach_i), 4)
            except Exception:
                frequency = None
            elements.append({
                "segments": segments,
                "campaign_id": row.get("campaign_id"),
                "campaign_name": row.get("campaign_name"),
                "metrics": {
                    "impressions": imp,
                    "clicks": clk,
                    "reach": reach,
                    "spend": spend,
                    "spend_currency": row_currency,
                },
                "derived": {
                    "ctr_pct": float(ctr) if ctr is not None else None,
                    "avg_cpc": float(ecpc) if ecpc is not None else None,
                    "frequency": frequency,
                },
            })

        # Derive a stable context currency for the enriched payload:
        # - If all rows share the same currency, use that.
        # - If there are no rows, fall back to the default.
        # - If multiple currencies appear, mark as MIXED and expose the set for downstream tools.
        currency_values = {
            (el.get("metrics") or {}).get("spend_currency")
            for el in elements
            if isinstance(el, dict) and (el.get("metrics") or {}).get("spend_currency")
        }
        if not currency_values:
            context_currency = default_currency
            context_currencies = []
        elif len(currency_values) == 1:
            context_currency = next(iter(currency_values))
            context_currencies = [context_currency]
        else:
            context_currency = "MIXED"
            context_currencies = sorted({c for c in currency_values if c})

        stored = False
        storage_path = None
        if store_raw:
            storage = StorageService()
            storage.store_raw_ads_report_at_blob(
                platform="reddit",
                blob_name=blob_name,
                report_data={
                    "request": {
                        "account_id": account_id,
                        "start_date": start_date_s,
                        "end_date": end_date_s,
                        "request_hash": request_hash,
                    },
                    "raw_response": raw_response,
                    "data": data_rows,
                },
                report_date=end_date_s,
                metadata={"request_hash": request_hash},
            )
            storage.store_json(
                blob_name=enriched_blob_name,
                data={
                    "metadata": {
                        "platform": "reddit",
                        "report_date": end_date_s,
                        "report_type": "raw_ads_enriched",
                        "stored_at": datetime.utcnow().isoformat(),
                        "version": "1.0",
                        "request_hash": request_hash,
                    },
                    "payload": {
                        "request_hash": request_hash,
                        "source_blob": blob_name,
                        "enriched_response": {
                            "summary": {"total_rows": len(elements)},
                            "context": {
                                "account_id": account_id,
                                "spend_currency": context_currency,
                                "currencies": context_currencies,
                            },
                            "elements": elements,
                        },
                    },
                },
            )
            stored = True
            storage_path = blob_name

        out = {
            "status": "success",
            "from_cache": False,
            "request_hash": request_hash,
            "account_id": account_id,
            "date_range": {"start_date": start_date_s, "end_date": end_date_s},
            "elements_count": len(elements),
            "stored": stored,
            "storage_path": storage_path,
            "enriched_storage_path": enriched_blob_name if store_raw else None,
        }
        if len(elements) == 0 and raw_response:
            data = raw_response.get("data")
            debug = {
                "raw_response_keys": list(raw_response.keys()),
                "data_type": type(data).__name__,
                "data_keys": list(data.keys()) if isinstance(data, dict) else None,
            }
            if isinstance(data, dict) and "metrics" in data:
                m = data["metrics"]
                debug["metrics_type"] = type(m).__name__
                if isinstance(m, list):
                    debug["metrics_len"] = len(m)
                    if m and isinstance(m[0], dict):
                        debug["metrics_first_keys"] = list(m[0].keys())
                elif isinstance(m, dict):
                    debug["metrics_keys"] = list(m.keys())
            out["_debug_reddit_response"] = debug
        return jsonify(out)
    except RedditApiError as e:
        logger.error("Reddit API error in fetch_reddit_ad_analytics_report: %s", e.response_text)
        out = {"error": sanitize_error_message(str(e))}
        if e.response_text:
            out["reddit_response"] = sanitize_error_message(e.response_text[:2000])
        return jsonify(out), 500
    except Exception as e:
        logger.error(f"Error in fetch_reddit_ad_analytics_report: {traceback.format_exc()}")
        sanitized_error = sanitize_error_message(str(e))
        return jsonify({"error": sanitized_error}), 500

@marketing_bp.route('/mcp/tools/fetch_reddit_audience_report', methods=['POST'])
def fetch_reddit_audience_report():
    """
    Fetch Reddit Ads audience/demographics report: interests, communities, country, region, or DMA.
    Returns reach and metrics per segment (e.g. per interest, per community, per country).

    Request JSON:
      - account_id: optional (default REDDIT_AD_ACCOUNT_ID)
      - report_type: "interests" | "communities" | "country" | "region" | "dma" (required)
      - start_date / end_date: YYYY-MM-DD, or relative_range: LAST_7_DAYS | LAST_30_DAYS
      - store_raw: bool (default false) — store raw response in GCS under raw_ads/reddit/audience/
    """
    data = request.json or {}
    today = datetime.utcnow().date()
    default_end = today
    default_start = default_end - timedelta(days=7)

    account_id = (data.get("account_id") or os.environ.get("REDDIT_AD_ACCOUNT_ID") or "").strip()
    if not account_id:
        return jsonify({"error": "account_id is required (or set REDDIT_AD_ACCOUNT_ID)."}), 400

    report_type = (data.get("report_type") or "").strip().lower()
    if report_type not in REDDIT_AUDIENCE_REPORT_TYPES:
        return jsonify({
            "error": "report_type is required and must be one of: " + ", ".join(REDDIT_AUDIENCE_REPORT_TYPES),
            "allowed": list(REDDIT_AUDIENCE_REPORT_TYPES.keys()),
        }), 400

    relative_range_raw = (data.get("relative_range") or "").strip().upper()
    start_date_s = (data.get("start_date") or "").strip()
    end_date_s = (data.get("end_date") or "").strip()
    if not start_date_s or not end_date_s:
        if relative_range_raw == "LAST_7_DAYS":
            end = today - timedelta(days=1)
            start = end - timedelta(days=6)
            start_date_s = start_date_s or start.isoformat()
            end_date_s = end_date_s or end.isoformat()
        elif relative_range_raw == "LAST_30_DAYS":
            end = today - timedelta(days=1)
            start = end - timedelta(days=29)
            start_date_s = start_date_s or start.isoformat()
            end_date_s = end_date_s or end.isoformat()
        else:
            start_date_s = start_date_s or default_start.isoformat()
            end_date_s = end_date_s or default_end.isoformat()
    if not start_date_s:
        start_date_s = default_start.isoformat()
    if not end_date_s:
        end_date_s = default_end.isoformat()

    is_valid, error_msg = validate_date_range(start_date_s, end_date_s)
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    try:
        from bigas.resources.marketing.reddit_ads_service import RedditAdsService, RedditApiError
        from bigas.resources.marketing.storage_service import StorageService

        svc = RedditAdsService()
        start_d = date.fromisoformat(start_date_s)
        end_d = date.fromisoformat(end_date_s)
        cfg = REDDIT_AUDIENCE_REPORT_TYPES[report_type]
        campaign_id = (data.get("campaign_id") or "").strip() or None
        result = svc.get_audience_report(
            account_id=account_id,
            start_date=start_d,
            end_date=end_d,
            breakdowns=cfg["breakdowns"],
            fields=cfg.get("fields"),
            campaign_id=campaign_id,
        )
        data_rows = result.get("data") or []
        raw_response = result.get("raw_response") or {}
        if not isinstance(data_rows, list):
            data_rows = []

        store_raw = bool(data.get("store_raw", False))
        storage_path = None
        if store_raw and data_rows:
            storage = StorageService()
            blob_name = f"raw_ads/reddit/audience/{end_date_s}/{report_type}_{account_id.replace(' ', '_')}.json"
            storage.store_json(blob_name, {
                "request": {"account_id": account_id, "report_type": report_type, "start_date": start_date_s, "end_date": end_date_s},
                "raw_response": raw_response,
                "data": data_rows,
            })
            storage_path = blob_name

        out = {
            "status": "success",
            "account_id": account_id,
            "report_type": report_type,
            "date_range": {"start_date": start_date_s, "end_date": end_date_s},
            "breakdowns": cfg["breakdowns"],
            "rows_count": len(data_rows),
            "data": data_rows,
            "storage_path": storage_path,
        }
        if data.get("include_raw_response"):
            out["raw_response"] = raw_response
        return jsonify(out)
    except RedditApiError as e:
        logger.error("Reddit API error in fetch_reddit_audience_report: %s", e.response_text)
        out = {"error": sanitize_error_message(str(e))}
        if e.response_text:
            out["reddit_response"] = sanitize_error_message(e.response_text[:2000])
        return jsonify(out), 500
    except Exception as e:
        logger.error(f"Error in fetch_reddit_audience_report: {traceback.format_exc()}")
        return jsonify({"error": sanitize_error_message(str(e))}), 500

@marketing_bp.route('/mcp/tools/summarize_reddit_ad_analytics', methods=['POST'])
def summarize_reddit_ad_analytics():
    """
    Summarize a Reddit ads report from an enriched GCS blob. Option A: currencies as-reported.

    Request JSON:
      - enriched_storage_path: GCS path to enriched blob (required)
      - webhook_url or use DISCORD_WEBHOOK_URL_MARKETING
      - llm_model: optional (optional; when omitted uses BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model)
      - sample_limit: optional max rows to send to LLM (default: 50)
    """
    data = request.json or {}
    enriched_path = (data.get("enriched_storage_path") or "").strip()
    if not enriched_path:
        return jsonify({"error": "enriched_storage_path is required"}), 400

    webhook_url = (
        (data.get("webhook_url") or "").strip()
        or os.environ.get("DISCORD_WEBHOOK_URL_MARKETING")
        or os.environ.get("DISCORD_WEBHOOK_URL")
    )

    try:
        from bigas.resources.marketing.storage_service import StorageService

        storage = StorageService()
        obj = storage.get_json(enriched_path)
        if not obj or not isinstance(obj, dict):
            return jsonify({"error": f"Enriched report not found or invalid: {enriched_path}"}), 404

        payload = obj.get("payload") or {}
        enriched = payload.get("enriched_response") or {}
        if not isinstance(enriched, dict):
            return jsonify({"error": "enriched_response missing or invalid in enriched report"}), 500

        elements = enriched.get("elements") or []
        summary = enriched.get("summary") or {}
        context = enriched.get("context") or {}

        def _to_int(value: Any, default: int = 0) -> int:
            try:
                if value is None:
                    return default
                return int(value)
            except (TypeError, ValueError):
                return default

        def _to_float(value: Any, default: float = 0.0) -> float:
            try:
                if value is None:
                    return default
                return float(value)
            except (TypeError, ValueError):
                return default

        calc_impressions = 0
        calc_clicks = 0
        calc_spend = 0.0
        for el in elements:
            if not isinstance(el, dict):
                continue
            metrics = el.get("metrics") or {}
            if not isinstance(metrics, dict):
                continue
            calc_impressions += _to_int(metrics.get("impressions"), 0)
            calc_clicks += _to_int(metrics.get("clicks"), 0)
            calc_spend += _to_float(metrics.get("spend"), 0.0)

        total_impressions = _to_int(summary.get("total_impressions"), calc_impressions)
        total_clicks = _to_int(summary.get("total_clicks"), calc_clicks)
        total_spend = _to_float(summary.get("total_spend"), calc_spend)
        total_ctr_pct_val = summary.get("total_ctr_pct")
        if total_ctr_pct_val is None:
            total_ctr_pct = round((100.0 * total_clicks / total_impressions), 2) if total_impressions > 0 else None
        else:
            try:
                total_ctr_pct = round(float(total_ctr_pct_val), 2)
            except (TypeError, ValueError):
                total_ctr_pct = round((100.0 * total_clicks / total_impressions), 2) if total_impressions > 0 else None

        total_cpc_val = summary.get("total_cpc")
        if total_cpc_val is None:
            total_cpc = round((total_spend / total_clicks), 2) if total_clicks > 0 else None
        else:
            try:
                total_cpc = round(float(total_cpc_val), 2)
            except (TypeError, ValueError):
                total_cpc = round((total_spend / total_clicks), 2) if total_clicks > 0 else None

        spend_currency = (
            (context.get("spend_currency") or summary.get("total_spend_currency") or "EUR")
            if isinstance(context, dict)
            else (summary.get("total_spend_currency") or "EUR")
        )
        if isinstance(spend_currency, str):
            spend_currency = spend_currency.strip().upper() or "EUR"
        else:
            spend_currency = "EUR"

        metrics_summary = {
            "impressions": total_impressions,
            "clicks": total_clicks,
            "spend": round(total_spend, 2),
            "spend_currency": spend_currency,
            "ctr_pct": total_ctr_pct,
            "cpc": total_cpc,
            "rows_count": len(elements),
        }

        if not elements:
            no_data_message = (
                "## 📊 Reddit Ads Report\n\n"
                "No Reddit ad data was available for the selected period.\n\n"
                f"Source: `{enriched_path}`"
            )
            if webhook_url:
                post_to_discord(webhook_url, no_data_message)
            return jsonify(
                {
                    "status": "success",
                    "had_data": False,
                    "discord_posted": bool(webhook_url),
                    "enriched_storage_path": enriched_path,
                    "metrics_summary": {
                        "impressions": 0,
                        "clicks": 0,
                        "spend": 0.0,
                        "spend_currency": spend_currency,
                        "ctr_pct": None,
                        "cpc": None,
                        "rows_count": 0,
                    },
                }
            )

        sample_limit = int(data.get("sample_limit") or 50)
        compact_rows = []
        for el in elements[:sample_limit]:
            if not isinstance(el, dict):
                continue
            compact_rows.append({
                "segments": el.get("segments") or [],
                "metrics": el.get("metrics") or {},
                "derived": el.get("derived") or {},
            })

        analytics_payload = {
            "platform": "reddit",
            "source_blob": enriched_path,
            "summary": summary,
            "context": context,
            "sample_rows": compact_rows,
            "note": "Spend in context.spend_currency; do not sum across platforms/currencies.",
        }

        model = resolve_marketing_model(data.get("llm_model"))
        prompt_cfg = AD_SUMMARY_PROMPTS.get(("reddit", "ad_analytics"))
        if not prompt_cfg:
            return jsonify({"error": "Prompt configuration missing for Reddit ad analytics"}), 500

        system_prompt = prompt_cfg["system"]
        user_prompt = prompt_cfg["user_template"].format(
            platform="reddit",
            payload=json.dumps(analytics_payload, indent=2),
        )

        llm, _ = get_llm_client(feature="marketing", explicit_model=model)
        analysis_text = llm.complete(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=900,
            temperature=0.4,
            timeout=40,
        )

        discord_message = (
            "## 📊 Reddit Ads Performance Report\n\n"
            f"{analysis_text}\n\n"
            f"---\n_Source blob: `{enriched_path}`_"
        )

        if webhook_url:
            post_long_to_discord(webhook_url, discord_message)

        return jsonify(
            {
                "status": "success",
                "had_data": True,
                "discord_posted": bool(webhook_url),
                "enriched_storage_path": enriched_path,
                "used_model": model,
                "metrics_summary": metrics_summary,
            }
        )
    except Exception as e:
        logger.error(f"Error in summarize_reddit_ad_analytics: {traceback.format_exc()}")
        sanitized_error = sanitize_error_message(str(e))
        return jsonify({"error": sanitized_error}), 500

def _run_reddit_audience_fetch(
    report_type: str,
    account_id: str,
    start_date_s: str,
    end_date_s: str,
    campaign_id: Optional[str] = None,
    return_raw: bool = False,
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Fetch one audience report and return (top rows by clicks, optional raw API response).
    Rows are capped at 25. If campaign_id is set, request is campaign-scoped.
    When return_raw is True, also request and return the raw Reddit API response for troubleshooting."""
    payload = {
        "account_id": account_id,
        "report_type": report_type,
        "start_date": start_date_s,
        "end_date": end_date_s,
    }
    if campaign_id:
        payload["campaign_id"] = campaign_id
    if return_raw:
        payload["include_raw_response"] = True
    try:
        with current_app.test_request_context(
            path="/mcp/tools/fetch_reddit_audience_report",
            method="POST",
            json=payload,
        ):
            resp = fetch_reddit_audience_report()
        if isinstance(resp, tuple):
            resp, status = resp[0], resp[1]
        else:
            status = resp.status_code if hasattr(resp, "status_code") else 200
        body = resp.get_json() if hasattr(resp, "get_json") else {}
        if status != 200 or (isinstance(body, dict) and body.get("error")):
            if campaign_id and status == 200 and (body.get("data") or []) == []:
                return ([], body.get("raw_response") if return_raw else None)
            if campaign_id and (status != 200 or body.get("error")):
                logger.info(
                    "Reddit audience %s with campaign_id failed, retrying account-level: %s",
                    report_type,
                    body.get("error", status),
                )
                return _run_reddit_audience_fetch(
                    report_type, account_id, start_date_s, end_date_s, campaign_id=None, return_raw=return_raw
                )
            return ([], None)
        rows = body.get("data") or []
        if not isinstance(rows, list):
            return ([], body.get("raw_response") if return_raw else None)
        def _sort_key(r: Dict[str, Any]) -> tuple:
            if not isinstance(r, dict):
                return (0, 0, 0)
            clicks = int(r.get("clicks") or 0)
            imp = int(r.get("impressions") or 0)
            reach = int(r.get("reach") or 0)
            return (-clicks, -imp, -reach)
        rows = sorted(rows, key=_sort_key)
        raw = body.get("raw_response") if return_raw else None
        return (rows[:25], raw)
    except Exception as e:
        logger.warning("Reddit audience fetch %s failed: %s", report_type, e)
        if campaign_id:
            try:
                return _run_reddit_audience_fetch(
                    report_type, account_id, start_date_s, end_date_s, campaign_id=None, return_raw=return_raw
                )
            except Exception:
                return ([], None)
        return ([], None)

@marketing_bp.route('/mcp/tools/run_reddit_portfolio_report_async', methods=['POST'])
def run_reddit_portfolio_report_async():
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
        target=_run_reddit_portfolio_job,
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

@marketing_bp.route('/mcp/tools/run_reddit_portfolio_report', methods=['POST'])
def run_reddit_portfolio_report():
    """
    Full Reddit Ads portfolio report (like LinkedIn): fetch performance + audience data,
    then generate facts, summary, and recommendations and post to Discord.

    Request JSON:
      - account_id: optional (default: REDDIT_AD_ACCOUNT_ID)
      - relative_range: LAST_7_DAYS | LAST_30_DAYS, or start_date / end_date
      - store_raw, force_refresh: optional
      - llm_model: optional (optional; when omitted uses BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model)
      - include_audience: optional (default: true) — fetch interests, communities, country, region, DMA
      - debug_audience: optional (default: false) — if true, response includes troubleshooting with exact
        interest/community payload and raw Reddit API responses so you can compare to the UI (same date range and campaign).
      - post_to_discord: optional (default: true) — if false, do not post the full report to Discord (e.g. when called from cross-platform).
    """
    data = request.json or {}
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
            target=_run_reddit_portfolio_job,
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

    post_reddit_to_discord = bool(data.get("post_to_discord", True))
    account_id = (data.get("account_id") or os.environ.get("REDDIT_AD_ACCOUNT_ID") or "").strip()
    if not account_id:
        return jsonify({"error": "account_id is required (or set REDDIT_AD_ACCOUNT_ID)."}), 400

    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL_MARKETING") or os.environ.get("DISCORD_WEBHOOK_URL")
    include_audience = bool(data.get("include_audience", True))
    debug_audience = bool(data.get("debug_audience", False))

    try:
        fetch_payload = {
            "account_id": account_id,
            "relative_range": data.get("relative_range") or "LAST_7_DAYS",
            "store_raw": data.get("store_raw", True),
            "force_refresh": bool(data.get("force_refresh", False)) or debug_audience,
        }
        if data.get("start_date"):
            fetch_payload["start_date"] = data["start_date"]
        if data.get("end_date"):
            fetch_payload["end_date"] = data["end_date"]

        with current_app.test_request_context(
            path="/mcp/tools/fetch_reddit_ad_analytics_report",
            method="POST",
            json=fetch_payload,
        ):
            fetch_resp = fetch_reddit_ad_analytics_report()
        if isinstance(fetch_resp, tuple):
            fetch_resp, fetch_status = fetch_resp[0], fetch_resp[1]
        else:
            fetch_status = fetch_resp.status_code if hasattr(fetch_resp, "status_code") else 200
        fetch_body = fetch_resp.get_json() if hasattr(fetch_resp, "get_json") else {}
        if fetch_status != 200 or (isinstance(fetch_body, dict) and fetch_body.get("error")):
            return (
                jsonify(fetch_body if isinstance(fetch_body, dict) else {"error": "Reddit ad analytics fetch failed"}),
                fetch_status if fetch_status >= 400 else 500,
            )

        date_range = fetch_body.get("date_range") or {}
        start_date_s = date_range.get("start_date") or fetch_payload.get("start_date") or ""
        end_date_s = date_range.get("end_date") or fetch_payload.get("end_date") or ""
        enriched_path = fetch_body.get("enriched_storage_path") if isinstance(fetch_body, dict) else None

        # When debugging audience, load raw Reddit performance API response to inspect structure (e.g. why no campaign_id).
        raw_performance_response: Optional[Dict[str, Any]] = None
        if debug_audience and isinstance(fetch_body, dict) and fetch_body.get("storage_path"):
            try:
                from bigas.resources.marketing.storage_service import StorageService
                _storage = StorageService()
                _raw_obj = _storage.get_json(fetch_body["storage_path"])
                if isinstance(_raw_obj, dict):
                    raw_performance_response = _raw_obj.get("payload", {}).get("raw_response")
            except Exception as e:
                logger.warning("Could not load raw Reddit performance blob for debug: %s", e)

        # Load performance data from enriched blob (if we have it).
        # Re-normalize spend in elements (blob may have been stored before micro fix) and add total_spend so the model sees one clear EUR total.
        performance_payload = None
        if enriched_path:
            try:
                from bigas.resources.marketing.storage_service import StorageService
                storage = StorageService()
                obj = storage.get_json(enriched_path)
                if obj and isinstance(obj, dict):
                    payload = obj.get("payload") or {}
                    enriched = payload.get("enriched_response") or {}
                    raw_elements = (enriched.get("elements") or [])[:30]
                    elements = []
                    total_spend = 0.0
                    total_impressions = 0
                    total_clicks = 0
                    for el in raw_elements:
                        if not isinstance(el, dict):
                            elements.append(el)
                            continue
                        el = dict(el)
                        metrics = el.get("metrics") or {}
                        if isinstance(metrics, dict):
                            if metrics.get("spend") is not None:
                                norm = _normalize_reddit_spend(metrics.get("spend"), metrics)
                                if norm is not None:
                                    metrics = dict(metrics)
                                    metrics["spend"] = norm
                                    total_spend += norm
                                el["metrics"] = metrics
                            try:
                                total_impressions += int(metrics.get("impressions") or 0)
                                total_clicks += int(metrics.get("clicks") or 0)
                            except (TypeError, ValueError):
                                pass
                        elements.append(el)
                    summary = dict(enriched.get("summary") or {})
                    summary["total_spend"] = round(total_spend, 2)
                    summary["total_spend_currency"] = "EUR"
                    summary["total_impressions"] = total_impressions
                    summary["total_clicks"] = total_clicks
                    if total_impressions > 0:
                        summary["total_ctr_pct"] = round(100.0 * total_clicks / total_impressions, 2)
                    else:
                        summary["total_ctr_pct"] = None
                    if total_clicks > 0:
                        summary["total_cpc"] = round(total_spend / total_clicks, 2)
                    else:
                        summary["total_cpc"] = None
                    context = dict(enriched.get("context") or {})
                    context["spend_currency"] = "EUR"
                    performance_payload = {
                        "summary": summary,
                        "context": context,
                        "elements": elements,
                    }
            except Exception as e:
                logger.warning("Could not load Reddit enriched blob %s: %s", enriched_path, e)

        # Discover all campaigns from performance (active/paused/done in period), sorted by spend desc (like LinkedIn discovery).
        discovered_campaigns: List[Dict[str, Any]] = []
        campaign_spend: Dict[str, float] = {}
        campaign_name: Dict[str, Optional[str]] = {}
        if performance_payload and performance_payload.get("elements"):
            for el in performance_payload["elements"]:
                if not isinstance(el, dict):
                    continue
                cid = el.get("campaign_id")
                name = el.get("campaign_name")
                if cid is None and isinstance(el.get("segments"), list):
                    for seg in el["segments"]:
                        if isinstance(seg, str) and seg.startswith("campaign_id="):
                            cid = seg.split("=", 1)[1].strip()
                            break
                spend = 0.0
                m = el.get("metrics") or {}
                if isinstance(m, dict) and m.get("spend") is not None:
                    try:
                        spend = float(m["spend"])
                    except (TypeError, ValueError):
                        pass
                if cid is not None:
                    campaign_spend[cid] = campaign_spend.get(cid, 0.0) + spend
                    if cid not in campaign_name and name:
                        campaign_name[cid] = name
            for cid, total in sorted(campaign_spend.items(), key=lambda x: -x[1]):
                discovered_campaigns.append({
                    "campaign_id": cid,
                    "campaign_name": campaign_name.get(cid),
                    "spend": round(total, 2),
                })
        top_campaign_id = discovered_campaigns[0]["campaign_id"] if discovered_campaigns else None
        top_campaign_name = (discovered_campaigns[0].get("campaign_name") if discovered_campaigns else None)

        # Fetch audience (interests, communities, etc.) per discovered campaign, like LinkedIn per-creative.
        MAX_CAMPAIGNS_FOR_AUDIENCE = 10
        audience_payload: Dict[str, List[Dict[str, Any]]] = {}
        audience_by_campaign: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
        raw_reddit_interests: Optional[Dict[str, Any]] = None
        raw_reddit_communities: Optional[Dict[str, Any]] = None
        if include_audience and start_date_s and end_date_s:
            campaigns_to_fetch = discovered_campaigns[:MAX_CAMPAIGNS_FOR_AUDIENCE] if discovered_campaigns else []
            for report_type in ("interests", "communities", "country", "region", "dma"):
                # Aggregate account-level for country/region/dma (once); per-campaign only for interests and communities.
                if report_type in ("interests", "communities") and campaigns_to_fetch:
                    for camp in campaigns_to_fetch:
                        cid = camp["campaign_id"]
                        rows, raw_response = _run_reddit_audience_fetch(
                            report_type, account_id, start_date_s, end_date_s,
                            campaign_id=cid,
                            return_raw=debug_audience and cid == top_campaign_id and report_type in ("interests", "communities"),
                        )
                        if debug_audience and cid == top_campaign_id and report_type == "interests":
                            raw_reddit_interests = raw_response
                        if debug_audience and cid == top_campaign_id and report_type == "communities":
                            raw_reddit_communities = raw_response
                        out_rows = _normalize_audience_rows(rows)
                        audience_by_campaign.setdefault(cid, {})[report_type] = out_rows
                    # Top campaign's data for main audience payload (backward compat + summary)
                    audience_payload[report_type] = (audience_by_campaign.get(top_campaign_id) or {}).get(report_type, []) if top_campaign_id else []
                else:
                    # Single fetch: account-level for country/region/dma, or top campaign when no discovery
                    rows, _ = _run_reddit_audience_fetch(
                        report_type, account_id, start_date_s, end_date_s,
                        campaign_id=top_campaign_id if report_type in ("interests", "communities") else None,
                        return_raw=False,
                    )
                    audience_payload[report_type] = _normalize_audience_rows(rows)
                    if report_type in ("interests", "communities") and top_campaign_id and top_campaign_id not in audience_by_campaign:
                        audience_by_campaign.setdefault(top_campaign_id, {})[report_type] = audience_payload[report_type]

        combined = {
            "account_id": account_id,
            "date_range": {"start_date": start_date_s, "end_date": end_date_s},
            "performance": performance_payload,
            "audience": audience_payload,
            "audience_scope": "campaign" if top_campaign_id else "account",
            "audience_campaign_id": top_campaign_id,
            "audience_campaign_name": top_campaign_name,
            "discovered_campaigns": discovered_campaigns,
            "audience_by_campaign": audience_by_campaign,
        }

        has_any_data = bool(performance_payload and (performance_payload.get("elements") or performance_payload.get("summary"))) or any(audience_payload.get(k) for k in ("interests", "communities", "country", "region", "dma"))

        if not has_any_data:
            no_data_msg = (
                "## 📊 Reddit Ads Portfolio Report\n\n"
                "No performance or audience data was available for the period.\n\n"
                "No analysis was generated."
            )
            if post_reddit_to_discord and webhook_url:
                post_to_discord(webhook_url, no_data_msg)
            return jsonify(
                {
                    "status": "success",
                    "had_data": False,
                    "discord_posted": bool(post_reddit_to_discord and webhook_url),
                    "message": "no_data",
                    "date_range": {"start_date": start_date_s, "end_date": end_date_s},
                }
            )

        model = resolve_marketing_model(data.get("llm_model"))
        prompt_cfg = AD_SUMMARY_PROMPTS.get(("reddit", "portfolio"))
        if not prompt_cfg:
            return jsonify({"error": "Prompt configuration missing for Reddit portfolio"}), 500
        system_prompt = prompt_cfg["system"]
        user_prompt = prompt_cfg["user_template"].format(
            platform="reddit",
            payload=json.dumps(combined, indent=2),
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

        scope_note = ""
        if discovered_campaigns:
            scope_note = f" Discovered {len(discovered_campaigns)} campaign(s); audience data fetched per campaign (top by spend: {top_campaign_name or top_campaign_id})."
        elif top_campaign_id:
            scope_note = f" Audience is for top campaign by spend: {top_campaign_name or top_campaign_id}."
        discord_message = (
            "## 📊 Reddit Ads Portfolio Report\n\n"
            f"{analysis_text}\n\n"
            "---\n"
            f"_Performance + audience for {start_date_s}–{end_date_s}.{scope_note}_"
        )
        if post_reddit_to_discord and webhook_url:
            post_long_to_discord(webhook_url, discord_message)

        out = {
            "status": "success",
            "had_data": True,
            "discord_posted": bool(post_reddit_to_discord and webhook_url),
            "enriched_storage_path": enriched_path,
            "used_model": model,
            "date_range": {"start_date": start_date_s, "end_date": end_date_s},
        }
        if debug_audience:
            elements = (performance_payload or {}).get("elements") or []
            first_el = elements[0] if elements and isinstance(elements[0], dict) else None
            first_el_sample = None
            if first_el:
                segs = first_el.get("segments") or []
                first_el_sample = {
                    "campaign_id": first_el.get("campaign_id"),
                    "campaign_name": first_el.get("campaign_name"),
                    "segments_preview": segs[:5] if isinstance(segs, list) else str(segs)[:200],
                }
            out["troubleshooting"] = {
                "note": "Compare these numbers to Reddit Ads Manager UI: set the same date range (start_date–end_date) and, if audience_scope is campaign, select that campaign in the UI. Reference: last 7 days in UI shows News & Education = 19 clicks; compare API interests to this.",
                "date_range": {"start_date": start_date_s, "end_date": end_date_s},
                "audience_scope": "campaign" if top_campaign_id else "account",
                "top_campaign_id": top_campaign_id,
                "top_campaign_name": top_campaign_name,
                "discovered_campaigns_count": len(discovered_campaigns),
                "discovered_campaigns": discovered_campaigns,
                "audience_by_campaign_keys": list(audience_by_campaign.keys()),
                "performance_elements_count": len(elements),
                "first_element_has_campaign_id": first_el is not None and (first_el.get("campaign_id") is not None or any(isinstance(s, str) and s.startswith("campaign_id=") for s in (first_el.get("segments") or []))),
                "first_element_keys": list(first_el.keys()) if first_el else None,
                "first_element_sample": first_el_sample,
                "interests_payload": audience_payload.get("interests", []),
                "communities_payload": audience_payload.get("communities", []),
                "interests_count": len(audience_payload.get("interests") or []),
                "communities_count": len(audience_payload.get("communities") or []),
            }
            if raw_reddit_interests is not None:
                out["troubleshooting"]["raw_reddit_interests"] = raw_reddit_interests
            if raw_reddit_communities is not None:
                out["troubleshooting"]["raw_reddit_communities"] = raw_reddit_communities
            if raw_performance_response is not None:
                out["troubleshooting"]["raw_performance_response"] = raw_performance_response
        return jsonify(out)
    except Exception:
        logger.error("Error in run_reddit_portfolio_report: %s", traceback.format_exc())
        sanitized_error = sanitize_error_message(str(traceback.format_exc()))
        return jsonify({"error": sanitized_error}), 500
