"""Marketing MCP routes: linkedin."""
from bigas.resources.marketing.endpoints._common import *
from bigas.resources.marketing.endpoints import _common as _m

def _build_linkedin_compact_payload(
    storage: Any,
    enriched_path: str,
    sample_limit: int = 50,
) -> Optional[Dict[str, Any]]:
    """Load enriched LinkedIn report from GCS and return compact payload for cross-platform analysis."""
    try:
        obj = storage.get_json(enriched_path)
        if not isinstance(obj, dict):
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
            pivots_resolved = el.get("pivotValuesResolved") or []
            seg_names = []
            for pv in pivots_resolved:
                if not isinstance(pv, dict):
                    continue
                name = pv.get("name") or pv.get("urn")
                if name:
                    seg_names.append(str(name))
            metrics = el.get("metrics") or {}
            derived = el.get("derived") or {}
            compact_rows.append({
                "segments": seg_names,
                "metrics": {
                    "impressions": metrics.get("impressions"),
                    "clicks": metrics.get("clicks"),
                    "costInLocalCurrency": metrics.get("costInLocalCurrency"),
                },
                "derived": {
                    "ctr": derived.get("ctr"),
                    "avg_cpc_local": derived.get("avg_cpc_local"),
                },
            })
        currency = (
            (context.get("currency") or "local")
            .strip().upper() or "LOCAL"
        )
        return {
            "platform": "linkedin",
            "currency": currency,
            "source_blob": enriched_path,
            "summary": summary,
            "context": context,
            "sample_rows": compact_rows,
        }
    except Exception as e:
        logger.warning("_build_linkedin_compact_payload failed for %s: %s", enriched_path, e)
        return None

@marketing_bp.route('/linkedin/callback', methods=['GET'])
def linkedin_oauth_callback():
    """
    OAuth redirect handler for LinkedIn Authorization Code flow.

    LinkedIn redirects the user's browser to this endpoint with:
      - code
      - state
      - error / error_description (if denied)

    SECURITY:
    - We intentionally do NOT log the query params to avoid leaking the auth code.
    """
    code = request.args.get("code")
    state = request.args.get("state")
    error = request.args.get("error")
    error_description = request.args.get("error_description")

    if error:
        return (
            f"""<!doctype html>
<html>
  <head><meta charset="utf-8"><title>LinkedIn OAuth Error</title></head>
  <body style="font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; padding: 24px;">
    <h2>LinkedIn OAuth error</h2>
    <p><b>error</b>: {error}</p>
    <p><b>error_description</b>: {error_description or ''}</p>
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
  <head><meta charset="utf-8"><title>LinkedIn OAuth Callback</title></head>
  <body style="font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; padding: 24px;">
    <h2>LinkedIn OAuth callback</h2>
    <p>No <code>code</code> query parameter was provided.</p>
    <p>You can close this tab.</p>
  </body>
</html>""",
            400,
            {"Content-Type": "text/html; charset=utf-8"},
        )

    # Return the code so the user can copy it into the token exchange step.
    # (We are not exchanging it server-side in this endpoint.)
    safe_state = state or ""
    return (
        f"""<!doctype html>
<html>
  <head><meta charset="utf-8"><title>LinkedIn OAuth Callback</title></head>
  <body style="font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; padding: 24px;">
    <h2>LinkedIn OAuth callback received</h2>
    <p><b>state</b>: <code>{safe_state}</code></p>
    <p><b>code</b> (copy this):</p>
    <pre style="background:#f6f8fa; padding: 12px; border-radius: 8px; overflow:auto;">{code}</pre>
    <p>Next, exchange this code for tokens using LinkedIn's <code>/oauth/v2/accessToken</code>.</p>
    <p>You can close this tab.</p>
  </body>
</html>""",
        200,
        {"Content-Type": "text/html; charset=utf-8"},
    )

def _run_linkedin_portfolio_job(app_obj: Any, job_id: str, payload: Dict[str, Any]) -> None:
    _run_async_tool_job(
        app_obj=app_obj,
        job_id=job_id,
        payload=payload,
        tool_path="/mcp/tools/run_linkedin_portfolio_report",
        tool_label="LinkedIn portfolio",
    )

@marketing_bp.route('/mcp/tools/linkedin_exchange_code', methods=['POST'])
def linkedin_exchange_code():
    """
    Exchange LinkedIn OAuth authorization code for tokens.

    This endpoint exists to avoid putting LINKEDIN_CLIENT_SECRET into a shell command
    that ends up in terminal history. It uses:
      - LINKEDIN_CLIENT_ID
      - LINKEDIN_CLIENT_SECRET
    from the server environment.

    Request JSON:
      - code: authorization code from /linkedin/callback (required)
      - redirect_uri: optional; defaults to this service's /linkedin/callback URL

    Request JSON (optional):
      - include_access_token: bool (default false). If true, returns access_token in response.

    Response:
      - refresh_token (+ expiry) if provided by LinkedIn
      - scope, expires_in
      - access_token (only if include_access_token=true)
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
        # Derive from incoming request in a proxy-safe way.
        # Cloud Run terminates TLS and forwards HTTP to the container; Flask may see http:// unless we use forwarded headers.
        proto = (request.headers.get("X-Forwarded-Proto") or request.scheme or "https").split(",")[0].strip()
        host = (request.headers.get("X-Forwarded-Host") or request.host).split(",")[0].strip()
        redirect_uri = f"{proto}://{host}/linkedin/callback"

    client_id = (os.environ.get("LINKEDIN_CLIENT_ID") or "").strip()
    client_secret = (os.environ.get("LINKEDIN_CLIENT_SECRET") or "").strip()
    if not client_id or not client_secret:
        return jsonify({"error": "LINKEDIN_CLIENT_ID and LINKEDIN_CLIENT_SECRET must be set on the server."}), 500

    try:
        # Use application/x-www-form-urlencoded, per LinkedIn docs.
        # Add a User-Agent to reduce the chance of WAF/429 issues.
        token_resp = requests.post(
            "https://www.linkedin.com/oauth/v2/accessToken",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "User-Agent": "bigas-core/1.0 (Cloud Run)",
            },
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
            },
            timeout=30,
        )

        if token_resp.status_code >= 400:
            # Don't log the code. Log only status + truncated body.
            body_preview = (token_resp.text or "")[:2000]
            retry_after = token_resp.headers.get("Retry-After")
            logger.error(
                "LinkedIn accessToken exchange failed: status=%s retry_after=%s body=%s",
                token_resp.status_code,
                retry_after,
                body_preview,
            )

            # Pass through rate limits so the caller can back off.
            if token_resp.status_code == 429:
                return (
                    jsonify(
                        {
                            "error": "LinkedIn token exchange rate-limited (429). Try again later.",
                            "retry_after": retry_after,
                        }
                    ),
                    429,
                )

            return (
                jsonify(
                    {
                        "error": f"LinkedIn token exchange failed ({token_resp.status_code})",
                        "details_preview": body_preview,
                    }
                ),
                502,
            )

        payload = token_resp.json() if token_resp.text else {}

        # Best-effort: persist access_token to GCS so other endpoints can run without
        # repeatedly calling the refresh-token mint endpoint (helps avoid 429s).
        try:
            access_token = (payload.get("access_token") or "").strip()
            expires_in = int(payload.get("expires_in") or 0)
            if access_token and expires_in > 0:
                from bigas.resources.marketing.storage_service import StorageService

                now_ts = int(time.time())
                storage = StorageService()
                storage.store_json(
                    "secrets/linkedin/access_token.json",
                    {
                        "access_token": access_token,
                        "obtained_at": now_ts,
                        "expires_in": expires_in,
                        "expires_at": now_ts + expires_in,
                        "scope": payload.get("scope"),
                        "note": "Stored by /mcp/tools/linkedin_exchange_code",
                    },
                )
        except Exception:
            # Don't fail the request if storage fails.
            pass

        # Return only the safer fields by default (omit access_token).
        return jsonify(
            {
                "status": "success",
                "expires_in": payload.get("expires_in"),
                **({"access_token": payload.get("access_token")} if include_access_token else {}),
                "refresh_token": payload.get("refresh_token"),
                "refresh_token_expires_in": payload.get("refresh_token_expires_in"),
                "scope": payload.get("scope"),
                "redirect_uri_used": redirect_uri,
                "note": "Set LINKEDIN_REFRESH_TOKEN to the refresh_token value (not the auth code).",
            }
        )
    except Exception as e:
        logger.error(f"Error in linkedin_exchange_code: {traceback.format_exc()}")
        sanitized_error = sanitize_error_message(str(e))
        return jsonify({"error": sanitized_error}), 500

@marketing_bp.route('/mcp/tools/linkedin_ads_health_check', methods=['GET'])
def linkedin_ads_health_check():
    """
    Smoke test LinkedIn Ads API:
    - Mint access token from refresh token
    - List ad accounts
    """
    try:
        from bigas.resources.marketing.linkedin_ads_service import LinkedInAdsService

        svc = LinkedInAdsService()
        data = svc.list_ad_accounts(count=10)
        elements = data.get("elements", []) or []
        account_ids = []
        account_urns = []
        for el in elements:
            # In /rest/adAccounts responses, `id` is typically a numeric sponsoredAccount id.
            raw_id = el.get("id")
            if raw_id is None:
                raw_id = el.get("account") or el.get("urn")

            if raw_id is None:
                continue

            # Normalize to sponsoredAccount URN for reporting usage.
            if isinstance(raw_id, int) or (isinstance(raw_id, str) and raw_id.isdigit()):
                account_id = int(raw_id)
                account_ids.append(account_id)
                account_urns.append(f"urn:li:sponsoredAccount:{account_id}")
            elif isinstance(raw_id, str) and raw_id.startswith("urn:"):
                account_urns.append(raw_id)

        return jsonify(
            {
                "status": "success",
                "ad_accounts_count": len(elements),
                "ad_account_ids": account_ids[:20],
                "ad_account_urns": account_urns[:20],
                "raw_preview": elements[:5],
            }
        )
    except Exception as e:
        logger.error(f"Error in linkedin_ads_health_check: {traceback.format_exc()}")
        sanitized_error = sanitize_error_message(str(e))
        return jsonify({"error": sanitized_error}), 500

@marketing_bp.route('/mcp/tools/fetch_linkedin_ad_analytics_report', methods=['POST'])
def fetch_linkedin_ad_analytics_report():
    """
    Fetch LinkedIn adAnalytics for a given ad account URN.

    Request JSON:
      - account_urn: urn:li:sponsoredAccount:XXXX (required if not set in env)
      - start_date: YYYY-MM-DD (default: last 7 days)
      - end_date: YYYY-MM-DD (default: today)
      - relative_range: optional shortcut instead of explicit dates. One of:
          * LAST_DAY       -> yesterday only
          * LAST_7_DAYS    -> last 7 full days ending yesterday
          * LAST_30_DAYS   -> last 30 full days ending yesterday
        If start_date/end_date are provided, they TAKE PRECEDENCE over relative_range.
      - time_granularity: DAILY|MONTHLY|ALL (default: DAILY)
      - pivot: ACCOUNT|CAMPAIGN|CREATIVE|... (default: ACCOUNT). Used with the analytics finder (single pivot).
      - pivots: optional list of pivots for the statistics finder (up to 3). Example: ["CREATIVE","MEMBER_JOB_TITLE"]
      - campaign_ids: optional list of numeric campaign ids (e.g. [474442423])
      - campaign_group_ids: optional list of numeric campaign group ids (e.g. [775062233])
      - creative_ids: optional list of numeric creative/ad ids (e.g. [1165984713])
      - fields: optional list of fields to request from LinkedIn (e.g. ["impressions","clicks","costInLocalCurrency"])
      - store_raw: bool (default: true)
      - force_refresh: bool (default: false). If true, bypass cache and refetch even if the exact report exists.
      - include_entity_names: bool (default: false). If true, store an additional enriched JSON with IDs/URNs resolved where possible.

    Raw report caching (option B):
      - We compute a deterministic hash from the request parameters.
      - If the blob already exists in GCS, we return it instead of refetching (unless force_refresh=true).
      - Storage layout: raw_ads/linkedin/{end_date}/ad_analytics_{accountId}_{pivot}_{hashPrefix}.json
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data)
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    # Date handling: explicit dates win, otherwise relative_range, otherwise last 7 days.
    today = datetime.utcnow().date()
    default_end = today
    default_start = default_end - timedelta(days=7)

    account_urn = (data.get("account_urn") or os.environ.get("LINKEDIN_AD_ACCOUNT_URN") or "").strip()

    relative_range_raw = (data.get("relative_range") or "").strip().upper()
    start_date_s = (data.get("start_date") or "").strip()
    end_date_s = (data.get("end_date") or "").strip()

    if not start_date_s or not end_date_s:
        # Only apply relative_range when explicit dates are not both provided.
        if relative_range_raw:
            if relative_range_raw == "LAST_DAY":
                # Yesterday only.
                end = today - timedelta(days=1)
                start = end
            elif relative_range_raw == "LAST_7_DAYS":
                end = today - timedelta(days=1)
                start = end - timedelta(days=6)
            elif relative_range_raw == "LAST_30_DAYS":
                end = today - timedelta(days=1)
                start = end - timedelta(days=29)
            else:
                return jsonify({"error": "relative_range must be one of: LAST_DAY, LAST_7_DAYS, LAST_30_DAYS"}), 400

            if not start_date_s:
                start_date_s = start.isoformat()
            if not end_date_s:
                end_date_s = end.isoformat()

    # Final fallback if nothing was provided / resolved.
    if not start_date_s:
        start_date_s = default_start.isoformat()
    if not end_date_s:
        end_date_s = default_end.isoformat()
    time_granularity = (data.get("time_granularity") or "DAILY").strip().upper()
    pivot = (data.get("pivot") or "ACCOUNT").strip().upper()
    pivots = data.get("pivots")
    if pivots is not None and not isinstance(pivots, list):
        return jsonify({"error": "pivots must be a list of pivot names"}), 400
    campaign_ids = data.get("campaign_ids") or []
    campaign_group_ids = data.get("campaign_group_ids") or []
    creative_ids = data.get("creative_ids") or []
    fields = data.get("fields")
    if fields is not None and not isinstance(fields, list):
        return jsonify({"error": "fields must be a list of field names"}), 400
    store_raw = data.get("store_raw", True)
    force_refresh = bool(data.get("force_refresh", False))
    include_entity_names = bool(data.get("include_entity_names", False))

    is_valid, error_msg = validate_date_range(start_date_s, end_date_s)
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    if not account_urn:
        return jsonify({"error": "account_urn is required (or set LINKEDIN_AD_ACCOUNT_URN)."}), 400

    # Accept either a sponsoredAccount URN or a numeric account id.
    account_urn = account_urn.strip()
    if account_urn.isdigit():
        account_urn = f"urn:li:sponsoredAccount:{account_urn}"

    try:
        from bigas.resources.marketing.linkedin_ads_service import LinkedInAdsService
        from bigas.resources.marketing.storage_service import StorageService

        svc = LinkedInAdsService()
        start_d = date.fromisoformat(start_date_s)
        end_d = date.fromisoformat(end_date_s)

        # Build optional filters using shared normalization helpers.
        campaign_urns = normalize_ids_to_urns(
            campaign_ids, urn_prefix="sponsoredCampaign"
        )
        campaign_group_urns = normalize_ids_to_urns(
            campaign_group_ids, urn_prefix="sponsoredCampaignGroup"
        )
        creative_urns = normalize_ids_to_urns(
            creative_ids, urn_prefix="sponsoredCreative"
        )

        cleaned_fields = None
        if fields:
            cleaned_fields = sorted({str(f).strip() for f in fields if str(f).strip()})

        linkedin_version = os.environ.get("LINKEDIN_VERSION") or "202601"

        # Always request these so results are attributable and include metrics (LinkedIn returns no elements without metric fields).
        required_fields = {"dateRange", "pivotValues", "impressions", "clicks", "costInLocalCurrency"}
        final_fields = (
            sorted(set((cleaned_fields or [])) | required_fields)
            if cleaned_fields is not None
            else sorted(required_fields)
        )

        pivots_clean: Optional[List[str]] = None
        if pivots:
            pivots_clean = [str(p).strip().upper() for p in pivots if str(p).strip()]
            if len(pivots_clean) > 3:
                return (
                    jsonify(
                        {
                            "error": "pivots supports up to 3 elements for LinkedIn adAnalytics statistics"
                        }
                    ),
                    400,
                )

        # Build generic ads analytics request + cache keys for this LinkedIn report.
        analytics_request = AdsAnalyticsRequest(
            platform="linkedin",
            endpoint="ad_analytics",
            finder=("statistics" if pivots_clean else "analytics"),
            account_urns=[account_urn],
            start_date=start_date_s,
            end_date=end_date_s,
            time_granularity=time_granularity,
            pivot=pivot,
            pivots=pivots_clean,
            campaign_urns=campaign_urns or None,
            campaign_group_urns=campaign_group_urns or None,
            creative_urns=creative_urns or None,
            fields=final_fields,
            version=linkedin_version,
            include_entity_names=include_entity_names,
        )

        cache_info = build_ads_cache_keys(
            request=analytics_request,
            primary_account_urn=account_urn,
        )
        request_signature = cache_info["request_signature"]
        request_hash = cache_info["request_hash"]
        blob_name = cache_info["blob_name"]
        enriched_blob_name = cache_info["enriched_blob_name"]

        # Cache hit: if the exact report already exists, return it.
        if store_raw and not force_refresh:
            storage = StorageService()
            if storage.blob_exists(blob_name):
                cached = storage.get_json(blob_name) or {}
                cached_payload = cached.get("payload") if isinstance(cached, dict) else None
                cached_payload = cached_payload if isinstance(cached_payload, dict) else {}
                cached_response = cached_payload.get("response") if isinstance(cached_payload, dict) else None

                elements = cached_response.get("elements", []) if isinstance(cached_response, dict) else []
                out = {
                    "status": "success",
                    "from_cache": True,
                    "request_hash": request_hash,
                    "account_urn": account_urn,
                    "date_range": {"start_date": start_date_s, "end_date": end_date_s},
                    "elements_count": len(elements) if isinstance(elements, list) else None,
                    "elements_preview": (elements[:10] if isinstance(elements, list) else None),
                    "stored": True,
                    "storage_path": blob_name,
                }
                if include_entity_names and storage.blob_exists(enriched_blob_name):
                    out["enriched_storage_path"] = enriched_blob_name
                return jsonify(out)

        if pivots_clean:
            raw = svc.ad_analytics_statistics(
                start_date=start_d,
                end_date=end_d,
                time_granularity=time_granularity,
                pivots=pivots_clean,
                account_urns=[account_urn],
                campaign_urns=campaign_urns or None,
                campaign_group_urns=campaign_group_urns or None,
                creative_urns=creative_urns or None,
                fields=final_fields,
            )
        else:
            raw = svc.ad_analytics(
                start_date=start_d,
                end_date=end_d,
                time_granularity=time_granularity,
                pivot=pivot,
                account_urns=[account_urn],
                campaign_urns=campaign_urns or None,
                campaign_group_urns=campaign_group_urns or None,
                creative_urns=creative_urns or None,
                fields=final_fields,
            )

        stored = False
        storage_path = None
        if store_raw:
            storage = StorageService()
            storage_path = storage.store_raw_ads_report_at_blob(
                platform="linkedin",
                blob_name=blob_name,
                report_data={
                    "request": {
                        "account_urn": account_urn,
                        "start_date": start_date_s,
                        "end_date": end_date_s,
                        "time_granularity": time_granularity,
                        "pivot": pivot,
                        "pivots": pivots_clean,
                        "campaign_urns": campaign_urns or None,
                        "campaign_group_urns": campaign_group_urns or None,
                        "creative_urns": creative_urns or None,
                        "fields": final_fields,
                        "version": linkedin_version,
                        "request_hash": request_hash,
                        "include_entity_names": include_entity_names,
                    },
                    "response": raw,
                },
                report_date=end_date_s,
                metadata={"request_hash": request_hash},
            )
            stored = True

            if include_entity_names:
                try:
                    safe_account_id = None
                    try:
                        safe_account_id = int(account_urn.split(":")[-1])
                    except Exception:
                        safe_account_id = None

                    enriched = _enrich_linkedin_adanalytics_response(
                        raw,
                        account_id=safe_account_id,
                        svc=svc,
                        context={
                            "creative_urns": creative_urns or None,
                        },
                    )
                    storage.store_json(
                        blob_name=enriched_blob_name,
                        data={
                            "metadata": {
                                "platform": "linkedin",
                                "report_date": end_date_s,
                                "report_type": "raw_ads_enriched",
                                "stored_at": datetime.utcnow().isoformat(),
                                "version": "1.0",
                                "request_hash": request_hash,
                            },
                            "payload": {
                                "request_hash": request_hash,
                                "source_blob": blob_name,
                                "enriched_response": enriched,
                            },
                        },
                    )
                except Exception:
                    # Best-effort enrichment only; never fail the report fetch because of it.
                    logger.warning("LinkedIn enrichment failed: %s", traceback.format_exc())

        elements = raw.get("elements", []) if isinstance(raw, dict) else []

        return jsonify(
            {
                "status": "success",
                "from_cache": False,
                "request_hash": request_hash,
                "account_urn": account_urn,
                "date_range": {"start_date": start_date_s, "end_date": end_date_s},
                "elements_count": len(elements) if isinstance(elements, list) else None,
                "elements_preview": (elements[:10] if isinstance(elements, list) else None),
                "stored": stored,
                "storage_path": storage_path,
                "enriched_storage_path": (enriched_blob_name if (store_raw and include_entity_names) else None),
            }
        )
    except Exception as e:
        logger.error(f"Error in fetch_linkedin_ad_analytics_report: {traceback.format_exc()}")
        sanitized_error = sanitize_error_message(str(e))
        return jsonify({"error": sanitized_error}), 500

@marketing_bp.route('/mcp/tools/list_linkedin_creatives_for_period', methods=['POST'])
def list_linkedin_creatives_for_period():
    """
    List LinkedIn creatives (ads) that had activity in a given discovery period.

    This is intended as a discovery step for scheduled jobs (e.g. Cloud Scheduler),
    so you don't have to hard-code creative IDs.

    Request JSON:
      - account_urn: urn:li:sponsoredAccount:XXXX (required if not set in env)
      - discovery_start_date / discovery_end_date: YYYY-MM-DD (explicit period)
      - discovery_relative_range: optional alternative to explicit dates, one of:
          * LAST_7_DAYS
          * LAST_30_DAYS
          * LAST_90_DAYS
        If explicit dates are provided, they take precedence.
      - min_impressions: int (default: 1). Only creatives with at least this many
        impressions in the discovery window are returned.
      - store_raw: bool (default: true)
      - force_refresh: bool (default: false)

    Response JSON:
      - status: "success"
      - account_urn
      - date_range
      - creatives: list of { creative_id, creative_urn, impressions, clicks, costInLocalCurrency }
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data)
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    today = datetime.utcnow().date()

    account_urn = (data.get("account_urn") or os.environ.get("LINKEDIN_AD_ACCOUNT_URN") or "").strip()
    if not account_urn:
        return jsonify({"error": "account_urn is required (or set LINKEDIN_AD_ACCOUNT_URN)."}), 400
    account_urn = account_urn.strip()
    if account_urn.isdigit():
        account_urn = f"urn:li:sponsoredAccount:{account_urn}"

    # Discovery period: explicit dates win, otherwise discovery_relative_range.
    disc_start_s = (data.get("discovery_start_date") or "").strip()
    disc_end_s = (data.get("discovery_end_date") or "").strip()
    disc_rel = (data.get("discovery_relative_range") or "").strip().upper()

    if not disc_start_s or not disc_end_s:
        if disc_rel:
            if disc_rel == "LAST_7_DAYS":
                end = today - timedelta(days=1)
                start = end - timedelta(days=6)
            elif disc_rel == "LAST_30_DAYS":
                end = today - timedelta(days=1)
                start = end - timedelta(days=29)
            elif disc_rel == "LAST_90_DAYS":
                end = today - timedelta(days=1)
                start = end - timedelta(days=89)
            else:
                return jsonify(
                    {"error": "discovery_relative_range must be one of: LAST_7_DAYS, LAST_30_DAYS, LAST_90_DAYS"}
                ), 400

            if not disc_start_s:
                disc_start_s = start.isoformat()
            if not disc_end_s:
                disc_end_s = end.isoformat()
        else:
            # Default discovery window: last 30 days ending yesterday
            end = today - timedelta(days=1)
            start = end - timedelta(days=29)
            if not disc_start_s:
                disc_start_s = start.isoformat()
            if not disc_end_s:
                disc_end_s = end.isoformat()

    is_valid, error_msg = validate_date_range(disc_start_s, disc_end_s)
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    min_impr = int(data.get("min_impressions") or 1)
    store_raw = data.get("store_raw", True)
    force_refresh = bool(data.get("force_refresh", False))

    try:
        from bigas.resources.marketing.linkedin_ads_service import LinkedInAdsService
        from bigas.resources.marketing.storage_service import StorageService

        svc = LinkedInAdsService()
        storage = StorageService()

        start_d = date.fromisoformat(disc_start_s)
        end_d = date.fromisoformat(disc_end_s)

        # Fields for creative rollup (fixed set)
        required_fields = {"dateRange", "pivotValues", "impressions", "clicks", "costInLocalCurrency"}
        final_fields = sorted(required_fields)

        linkedin_version = os.environ.get("LINKEDIN_VERSION") or "202601"
        safe_account = account_urn.split(":")[-1]

        request_signature = {
            "platform": "linkedin",
            "endpoint": "adAnalytics",
            "finder": "analytics",
            "account_urns": [account_urn],
            "start_date": disc_start_s,
            "end_date": disc_end_s,
            "time_granularity": "ALL",
            "pivot": "CREATIVE",
            "pivots": None,
            "campaign_urns": None,
            "campaign_group_urns": None,
            "creative_urns": None,
            "fields": final_fields,
            "version": linkedin_version,
            "include_entity_names": False,
        }
        signature_json = json.dumps(request_signature, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        request_hash = hashlib.sha256(signature_json.encode("utf-8")).hexdigest()
        hash_prefix = request_hash[:12]
        base_name = f"creative_rollup_{safe_account}"
        blob_name = f"raw_ads/linkedin/{disc_end_s}/{base_name}_{hash_prefix}.json"

        raw = None
        from_cache = False

        if store_raw and not force_refresh and storage.blob_exists(blob_name):
            cached = storage.get_json(blob_name) or {}
            payload = cached.get("payload") if isinstance(cached, dict) else {}
            raw = payload.get("response") if isinstance(payload, dict) else {}
            from_cache = True
        else:
            raw = svc.ad_analytics(
                start_date=start_d,
                end_date=end_d,
                time_granularity="ALL",
                pivot="CREATIVE",
                account_urns=[account_urn],
                campaign_urns=None,
                campaign_group_urns=None,
                creative_urns=None,
                fields=final_fields,
            )
            if store_raw:
                storage.store_raw_ads_report_at_blob(
                    platform="linkedin",
                    blob_name=blob_name,
                    report_data={
                        "request": request_signature,
                        "response": raw,
                    },
                    report_date=disc_end_s,
                    metadata={"request_hash": request_hash},
                )

        elements = raw.get("elements", []) if isinstance(raw, dict) else []

        creatives_out = []
        for el in elements:
            if not isinstance(el, dict):
                continue
            pivot_vals = el.get("pivotValues") or []
            if not pivot_vals:
                continue
            creative_urn = str(pivot_vals[0])
            if not creative_urn.startswith("urn:li:sponsoredCreative:"):
                continue

            metrics = el
            impr = metrics.get("impressions") or 0
            clicks = metrics.get("clicks") or 0
            cost = metrics.get("costInLocalCurrency")
            try:
                impr_i = int(impr)
            except Exception:
                impr_i = 0

            if impr_i < min_impr:
                continue

            try:
                clicks_i = int(clicks)
            except Exception:
                clicks_i = 0
            try:
                cost_d = Decimal(str(cost)) if cost is not None else Decimal("0")
            except Exception:
                cost_d = Decimal("0")

            creative_id = creative_urn.split(":")[-1]

            creatives_out.append(
                {
                    "creative_id": creative_id,
                    "creative_urn": creative_urn,
                    "impressions": impr_i,
                    "clicks": clicks_i,
                    "costInLocalCurrency": float(cost_d),
                }
            )

        # Sort creatives by impressions descending for convenience
        creatives_out.sort(key=lambda c: c["impressions"], reverse=True)

        return jsonify(
            {
                "status": "success",
                "account_urn": account_urn,
                "date_range": {"start_date": disc_start_s, "end_date": disc_end_s},
                "from_cache": from_cache,
                "creatives": creatives_out,
            }
        )
    except Exception:
        logger.error("Error in list_linkedin_creatives_for_period: %s", traceback.format_exc())
        sanitized_error = sanitize_error_message(str(traceback.format_exc()))
        return jsonify({"error": sanitized_error}), 500

@marketing_bp.route('/mcp/tools/fetch_linkedin_creative_demographics_portfolio', methods=['POST'])
def fetch_linkedin_creative_demographics_portfolio():
    """
    Fetch LinkedIn demographic adAnalytics per creative and per dimension (pivot),
    with rate-limit-friendly sequencing and strong caching in GCS.

    This is intended for scheduled runs (e.g. Cloud Scheduler) to prepare
    per-ad, per-dimension data that can later be summarized into a portfolio
    report by another endpoint.

    Request JSON:
      - account_urn: urn:li:sponsoredAccount:XXXX (required if not set in env)
      - start_date / end_date OR relative_range (same semantics as fetch_linkedin_ad_analytics_report)
      - creative_ids: list of numeric creative ids (required)
      - pivots: list of demographic pivots, e.g. ["MEMBER_JOB_TITLE","MEMBER_JOB_FUNCTION"]
      - fields: optional list of fields (defaults similar to fetch_linkedin_ad_analytics_report)
      - store_raw: bool (default: true)
      - force_refresh: bool (default: false)
      - include_entity_names: bool (default: true)
      - max_creatives_per_run: int (default: 10)
      - max_pivots_per_creative: int (default: 3)
      - sleep_ms_between_calls: int (default: 300)

    Returns:
      - For each (creative, pivot), whether it was fetched or came from cache,
        plus the storage paths for raw and enriched blobs (if created).
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data)
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    # Date handling: same semantics as fetch_linkedin_ad_analytics_report
    today = datetime.utcnow().date()
    default_end = today
    default_start = default_end - timedelta(days=7)

    account_urn = (data.get("account_urn") or os.environ.get("LINKEDIN_AD_ACCOUNT_URN") or "").strip()

    relative_range_raw = (data.get("relative_range") or "").strip().upper()
    start_date_s = (data.get("start_date") or "").strip()
    end_date_s = (data.get("end_date") or "").strip()

    if not start_date_s or not end_date_s:
        if relative_range_raw:
            if relative_range_raw == "LAST_DAY":
                end = today - timedelta(days=1)
                start = end
            elif relative_range_raw == "LAST_7_DAYS":
                end = today - timedelta(days=1)
                start = end - timedelta(days=6)
            elif relative_range_raw == "LAST_30_DAYS":
                end = today - timedelta(days=1)
                start = end - timedelta(days=29)
            else:
                return jsonify({"error": "relative_range must be one of: LAST_DAY, LAST_7_DAYS, LAST_30_DAYS"}), 400

            if not start_date_s:
                start_date_s = start.isoformat()
            if not end_date_s:
                end_date_s = end.isoformat()

    if not start_date_s:
        start_date_s = default_start.isoformat()
    if not end_date_s:
        end_date_s = default_end.isoformat()

    time_granularity = "ALL"
    pivots = data.get("pivots") or []
    if not isinstance(pivots, list) or not pivots:
        return jsonify({"error": "pivots is required and must be a non-empty list"}), 400
    creative_ids = data.get("creative_ids") or []
    if not isinstance(creative_ids, list) or not creative_ids:
        return jsonify({"error": "creative_ids is required and must be a non-empty list"}), 400

    fields = data.get("fields")
    if fields is not None and not isinstance(fields, list):
        return jsonify({"error": "fields must be a list of field names"}), 400

    store_raw = data.get("store_raw", True)
    force_refresh = bool(data.get("force_refresh", False))
    include_entity_names = bool(data.get("include_entity_names", True))

    max_creatives_per_run = int(data.get("max_creatives_per_run") or 10)
    max_pivots_per_creative = int(data.get("max_pivots_per_creative") or 3)
    sleep_ms_between_calls = int(data.get("sleep_ms_between_calls") or 300)

    is_valid, error_msg = validate_date_range(start_date_s, end_date_s)
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    if not account_urn:
        return jsonify({"error": "account_urn is required (or set LINKEDIN_AD_ACCOUNT_URN)."}), 400

    account_urn = account_urn.strip()
    if account_urn.isdigit():
        account_urn = f"urn:li:sponsoredAccount:{account_urn}"

    try:
        from bigas.resources.marketing.linkedin_ads_service import LinkedInAdsService
        from bigas.resources.marketing.storage_service import StorageService

        svc = LinkedInAdsService()
        storage = StorageService()
        start_d = date.fromisoformat(start_date_s)
        end_d = date.fromisoformat(end_date_s)

        cleaned_fields = None
        if fields:
            cleaned_fields = sorted({str(f).strip() for f in fields if str(f).strip()})

        linkedin_version = os.environ.get("LINKEDIN_VERSION") or "202601"

        # Request metrics so the summarizer has impressions/clicks/cost per segment (required for portfolio insights).
        required_fields = {"dateRange", "pivotValues", "impressions", "clicks", "costInLocalCurrency"}
        final_fields = sorted(set((cleaned_fields or [])) | required_fields) if (cleaned_fields is not None) else sorted(required_fields)

        safe_account = account_urn.split(":")[-1]

        results = []

        limited_creatives = creative_ids[:max_creatives_per_run]
        limited_pivots = [str(p).strip().upper() for p in pivots if str(p).strip()][:max_pivots_per_creative]

        total_calls = len(limited_creatives) * len(limited_pivots)
        call_index = 0

        for cid in limited_creatives:
            cid_str = str(cid).strip()
            if not cid_str:
                continue
            creative_urn = f"urn:li:sponsoredCreative:{cid_str}"

            for pivot_name in limited_pivots:
                call_index += 1

                request_signature = {
                    "platform": "linkedin",
                    "endpoint": "adAnalytics",
                    "finder": "analytics",
                    "account_urns": [account_urn],
                    "start_date": start_date_s,
                    "end_date": end_date_s,
                    "time_granularity": time_granularity,
                    "pivot": pivot_name,
                    "pivots": None,
                    "campaign_urns": None,
                    "campaign_group_urns": None,
                    "creative_urns": [creative_urn],
                    "fields": final_fields,
                    "version": linkedin_version,
                    "include_entity_names": include_entity_names,
                }
                signature_json = json.dumps(request_signature, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
                request_hash = hashlib.sha256(signature_json.encode("utf-8")).hexdigest()
                hash_prefix = request_hash[:12]
                base_name = f"ad_analytics_{safe_account}_{pivot_name}_{cid_str}"
                blob_name = f"raw_ads/linkedin/{end_date_s}/{base_name}_{hash_prefix}.json"
                enriched_blob_name = f"raw_ads/linkedin/{end_date_s}/{base_name}_{hash_prefix}.enriched.json"

                from_cache = False
                elements_count = None

                if store_raw and not force_refresh and storage.blob_exists(blob_name):
                    cached = storage.get_json(blob_name) or {}
                    cached_payload = cached.get("payload") if isinstance(cached, dict) else {}
                    cached_response = cached_payload.get("response") if isinstance(cached_payload, dict) else {}
                    elements = cached_response.get("elements", []) if isinstance(cached_response, dict) else []
                    elements_count = len(elements) if isinstance(elements, list) else None
                    from_cache = True
                    logger.info(
                        "LinkedIn portfolio: cache hit for creative=%s pivot=%s (elements=%s)",
                        cid_str,
                        pivot_name,
                        elements_count,
                    )
                    # Ensure enriched blob exists when we return enriched_storage_path (summarizer needs it).
                    if include_entity_names and not storage.blob_exists(enriched_blob_name):
                        try:
                            safe_account_id = None
                            try:
                                safe_account_id = int(safe_account)
                            except Exception:
                                safe_account_id = None
                            enriched = _enrich_linkedin_adanalytics_response(
                                cached_response,
                                account_id=safe_account_id,
                                svc=svc,
                                context={"creative_urns": [creative_urn]},
                            )
                            storage.store_json(
                                blob_name=enriched_blob_name,
                                data={
                                    "metadata": {
                                        "platform": "linkedin",
                                        "report_date": end_date_s,
                                        "report_type": "raw_ads_enriched",
                                        "stored_at": datetime.utcnow().isoformat(),
                                        "version": "1.0",
                                        "request_hash": request_hash,
                                    },
                                    "payload": {
                                        "request_hash": request_hash,
                                        "source_blob": blob_name,
                                        "enriched_response": enriched,
                                    },
                                },
                            )
                            logger.info(
                                "LinkedIn portfolio: created missing enriched blob for creative=%s pivot=%s",
                                cid_str,
                                pivot_name,
                            )
                        except Exception:
                            logger.warning(
                                "LinkedIn portfolio enrichment (on cache hit) failed for creative=%s pivot=%s: %s",
                                cid_str,
                                pivot_name,
                                traceback.format_exc(),
                            )
                else:
                    raw = svc.ad_analytics(
                        start_date=start_d,
                        end_date=end_d,
                        time_granularity=time_granularity,
                        pivot=pivot_name,
                        account_urns=[account_urn],
                        campaign_urns=None,
                        campaign_group_urns=None,
                        creative_urns=[creative_urn],
                        fields=final_fields,
                    )
                    elements = raw.get("elements", []) if isinstance(raw, dict) else []
                    elements_count = len(elements) if isinstance(elements, list) else None

                    if store_raw:
                        storage.store_raw_ads_report_at_blob(
                            platform="linkedin",
                            blob_name=blob_name,
                            report_data={
                                "request": request_signature,
                                "response": raw,
                            },
                            report_date=end_date_s,
                            metadata={"request_hash": request_hash},
                        )

                        if include_entity_names:
                            try:
                                safe_account_id = None
                                try:
                                    safe_account_id = int(safe_account)
                                except Exception:
                                    safe_account_id = None

                                enriched = _enrich_linkedin_adanalytics_response(
                                    raw,
                                    account_id=safe_account_id,
                                    svc=svc,
                                    context={"creative_urns": [creative_urn]},
                                )
                                storage.store_json(
                                    blob_name=enriched_blob_name,
                                    data={
                                        "metadata": {
                                            "platform": "linkedin",
                                            "report_date": end_date_s,
                                            "report_type": "raw_ads_enriched",
                                            "stored_at": datetime.utcnow().isoformat(),
                                            "version": "1.0",
                                            "request_hash": request_hash,
                                        },
                                        "payload": {
                                            "request_hash": request_hash,
                                            "source_blob": blob_name,
                                            "enriched_response": enriched,
                                        },
                                    },
                                )
                            except Exception:
                                logger.warning(
                                    "LinkedIn portfolio enrichment failed for creative=%s pivot=%s: %s",
                                    cid_str,
                                    pivot_name,
                                    traceback.format_exc(),
                                )

                    # Gentle delay between LinkedIn calls
                    if sleep_ms_between_calls > 0:
                        time.sleep(sleep_ms_between_calls / 1000.0)

                results.append(
                    {
                        "creative_id": cid_str,
                        "pivot": pivot_name,
                        "request_hash": request_hash,
                        "from_cache": from_cache,
                        "elements_count": elements_count,
                        "storage_path": (blob_name if store_raw else None),
                        "enriched_storage_path": (
                            enriched_blob_name if (store_raw and include_entity_names) else None
                        ),
                    }
                )

        return jsonify(
            {
                "status": "success",
                "account_urn": account_urn,
                "date_range": {"start_date": start_date_s, "end_date": end_date_s},
                "total_calls": call_index,
                "results": results,
            }
        )
    except Exception:
        logger.error("Error in fetch_linkedin_creative_demographics_portfolio: %s", traceback.format_exc())
        sanitized_error = sanitize_error_message(str(traceback.format_exc()))
        return jsonify({"error": sanitized_error}), 500

def _enrich_linkedin_adanalytics_response(
    raw: Any,
    *,
    account_id: Optional[int],
    svc: Any,
    context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Best-effort enrichment of adAnalytics response.

    Adds:
    - Stable structure: {dateRange, pivotValues, metrics}
    - Best-effort URN resolution for common pivotValues:
      - sponsoredCreative -> creative name (via /rest .../creatives) if available
      - title/function/industry/seniority -> localized name (via /v2 standardized-data endpoints)
    """
    if not isinstance(raw, dict):
        return {"elements": []}

    elements = raw.get("elements", [])
    if not isinstance(elements, list):
        return {"elements": []}

    # Local caches to keep enrichment fast.
    creative_cache: Dict[str, Any] = {}
    urn_cache: Dict[str, Any] = {}

    def _resolve_urn(u: str) -> Optional[Dict[str, Any]]:
        u = (u or "").strip()
        if not u:
            return None
        if u in urn_cache:
            return urn_cache[u]
        try:
            if u.startswith("urn:li:geo:"):
                geo_id = u.split(":")[-1]
                urn_cache[u] = svc.get_geo(geo_id)
                return urn_cache[u]
            if u.startswith("urn:li:title:"):
                title_id = u.split(":")[-1]
                urn_cache[u] = svc.get_title(title_id)
                return urn_cache[u]
            if u.startswith("urn:li:function:"):
                fid = u.split(":")[-1]
                urn_cache[u] = svc.get_function(fid)
                return urn_cache[u]
            if u.startswith("urn:li:industry:"):
                iid = u.split(":")[-1]
                urn_cache[u] = svc.get_industry(iid)
                return urn_cache[u]
            if u.startswith("urn:li:seniority:"):
                sid = u.split(":")[-1]
                urn_cache[u] = svc.get_seniority(sid)
                return urn_cache[u]
        except Exception:
            urn_cache[u] = None
            return None
        urn_cache[u] = None
        return None

    def _resolve_creative(creative_urn: str) -> Optional[Dict[str, Any]]:
        creative_urn = (creative_urn or "").strip()
        if not creative_urn or not creative_urn.startswith("urn:li:sponsoredCreative:"):
            return None
        if creative_urn in creative_cache:
            return creative_cache[creative_urn]
        if not account_id:
            creative_cache[creative_urn] = None
            return None
        try:
            creative_cache[creative_urn] = svc.get_creative(ad_account_id=account_id, creative_urn=creative_urn)
            return creative_cache[creative_urn]
        except Exception:
            creative_cache[creative_urn] = None
            return None

    out: Dict[str, Any] = {
        "account_id": account_id,
        "context": {},
        "elements": [],
        "paging": raw.get("paging"),
    }

    # Add explicit context about filters, so demographic pivots can still be attributed to a creative/campaign.
    ctx = context or {}
    creative_urns_ctx = ctx.get("creative_urns") if isinstance(ctx, dict) else None
    if isinstance(creative_urns_ctx, list) and creative_urns_ctx:
        resolved_creatives = []
        for cu in creative_urns_ctx:
            cu_s = str(cu).strip()
            if not cu_s:
                continue
            c = _resolve_creative(cu_s)
            if isinstance(c, dict):
                resolved_creatives.append(
                    {
                        "urn": cu_s,
                        "name": c.get("name"),
                        "campaign": c.get("campaign"),
                        "content": c.get("content"),
                    }
                )
            else:
                resolved_creatives.append({"urn": cu_s})
        out["context"]["creative_urns"] = creative_urns_ctx
        out["context"]["creatives"] = resolved_creatives

    for el in elements:
        if not isinstance(el, dict):
            continue

        pivot_values = el.get("pivotValues") if isinstance(el.get("pivotValues"), list) else []
        resolved = []
        for pv in pivot_values:
            pv_s = str(pv)
            item: Dict[str, Any] = {"urn": pv_s}

            if pv_s.startswith("urn:li:sponsoredCreative:"):
                c = _resolve_creative(pv_s)
                if isinstance(c, dict):
                    item["type"] = "creative"
                    item["name"] = c.get("name")
                    item["campaign"] = c.get("campaign")
                    item["content"] = c.get("content")
                else:
                    item["type"] = "creative"
            else:
                info = _resolve_urn(pv_s)
                if isinstance(info, dict):
                    item["type"] = "standardized"
                    # common shapes:
                    # - {"name":{"localized":{"en_US":"..."}}}
                    # - geo: {"defaultLocalizedName":{"value":"United States"}}
                    name = None
                    if isinstance(info.get("name"), dict):
                        name = (((info.get("name") or {}).get("localized") or {}).get("en_US"))
                    if not name and isinstance(info.get("defaultLocalizedName"), dict):
                        name = (info.get("defaultLocalizedName") or {}).get("value")
                    item["name"] = name
                    item["raw"] = info

            resolved.append(item)

        def _to_decimal(v: Any) -> Optional[Decimal]:
            if v is None:
                return None
            if isinstance(v, (int, float)):
                try:
                    return Decimal(str(v))
                except Exception:
                    return None
            if isinstance(v, str):
                s = v.strip()
                if not s:
                    return None
                try:
                    return Decimal(s)
                except InvalidOperation:
                    return None
            return None

        metrics = {k: v for k, v in el.items() if k not in {"dateRange", "pivotValues"}}
        impressions = metrics.get("impressions")
        clicks = metrics.get("clicks")
        cost_local = metrics.get("costInLocalCurrency")

        impressions_i = int(impressions) if isinstance(impressions, int) else None
        clicks_i = int(clicks) if isinstance(clicks, int) else None
        cost_d = _to_decimal(cost_local)

        derived: Dict[str, Any] = {}
        if impressions_i is not None and impressions_i > 0 and clicks_i is not None:
            derived["ctr"] = float(Decimal(clicks_i) / Decimal(impressions_i))
        if clicks_i is not None and clicks_i > 0 and cost_d is not None:
            derived["avg_cpc_local"] = float(cost_d / Decimal(clicks_i))

        out["elements"].append(
            {
                "dateRange": el.get("dateRange"),
                "pivotValues": pivot_values,
                "pivotValuesResolved": resolved,
                "metrics": metrics,
                "derived": derived,
            }
        )

    # Add report-level totals and per-row shares (for UI-like % columns).
    total_impr = 0
    total_clicks = 0
    total_cost: Optional[Decimal] = None
    for row in out["elements"]:
        m = row.get("metrics") if isinstance(row, dict) else None
        if not isinstance(m, dict):
            continue
        if isinstance(m.get("impressions"), int):
            total_impr += int(m["impressions"])
        if isinstance(m.get("clicks"), int):
            total_clicks += int(m["clicks"])
        c = m.get("costInLocalCurrency")
        cd = None
        try:
            cd = Decimal(str(c)) if c is not None else None
        except Exception:
            cd = None
        if cd is not None:
            total_cost = (total_cost or Decimal("0")) + cd

    out["summary"] = {
        "rows": len(out["elements"]),
        "totals": {
            "impressions": total_impr,
            "clicks": total_clicks,
            "costInLocalCurrency": (str(total_cost) if total_cost is not None else None),
        },
    }

    for row in out["elements"]:
        m = row.get("metrics") if isinstance(row, dict) else None
        if not isinstance(m, dict):
            continue
        shares: Dict[str, Any] = {}
        if total_impr > 0 and isinstance(m.get("impressions"), int):
            shares["impressions_share"] = float(Decimal(int(m["impressions"])) / Decimal(total_impr))
        if total_clicks > 0 and isinstance(m.get("clicks"), int):
            shares["clicks_share"] = float(Decimal(int(m["clicks"])) / Decimal(total_clicks))
        if total_cost is not None:
            try:
                cd = Decimal(str(m.get("costInLocalCurrency"))) if m.get("costInLocalCurrency") is not None else None
            except Exception:
                cd = None
            if cd is not None and total_cost != 0:
                shares["cost_share_local"] = float(cd / total_cost)
        row["shares"] = shares

    return out

@marketing_bp.route('/mcp/tools/summarize_linkedin_ad_analytics', methods=['POST'])
def summarize_linkedin_ad_analytics():
    """
    Generate an AI-written LinkedIn ads performance summary and post it to Discord.

    This endpoint is designed to be triggered from e.g. Google Cloud Scheduler
    after a raw/enriched report has been generated and stored in GCS.

    Request JSON:
      - enriched_storage_path: GCS path to the enriched LinkedIn report JSON
          (e.g. raw_ads/linkedin/2026-02-09/ad_analytics_516183054_MEMBER_JOB_TITLE_xxx.enriched.json)
      - llm_model: optional model name (when omitted uses BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model)
      - discord_webhook_env: optional env var name for Discord webhook.
          Defaults to DISCORD_WEBHOOK_URL_MARKETING, then DISCORD_WEBHOOK_URL.

    Behaviour:
      - If the enriched report has no elements, a short "no data" message is posted to Discord.
      - Otherwise, the endpoint sends a compact version of the report to OpenAI and
        posts the resulting analysis to Discord.
    """
    data = request.json or {}
    enriched_path = (data.get("enriched_storage_path") or "").strip()
    if not enriched_path:
        return jsonify({"error": "enriched_storage_path is required"}), 400

    # Resolve Discord webhook
    webhook_env = (data.get("discord_webhook_env") or "").strip() or "DISCORD_WEBHOOK_URL_MARKETING"
    webhook_url = os.environ.get(webhook_env) or os.environ.get("DISCORD_WEBHOOK_URL")

    try:
        from bigas.resources.marketing.storage_service import StorageService

        storage = StorageService()
        obj = storage.get_json(enriched_path)
        if not isinstance(obj, dict):
            return jsonify({"error": f"Enriched report at {enriched_path} is not a JSON object"}), 500

        payload = obj.get("payload") or {}
        enriched = payload.get("enriched_response") or {}
        if not isinstance(enriched, dict):
            return jsonify({"error": "enriched_response missing or invalid in enriched report"}), 500

        elements = enriched.get("elements") or []
        summary = enriched.get("summary") or {}
        context = enriched.get("context") or {}

        # If there is no data, post a simple no-data notice to Discord.
        if not elements:
            no_data_message = (
                "## 📊 LinkedIn Ads Report\n\n"
                "No LinkedIn ad data was available for the selected period.\n\n"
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
                }
            )

        # Build a compact analytics payload for the LLM.
        # To keep token usage reasonable, include:
        #   - summary (totals)
        #   - context (creative names etc.)
        #   - a compact sample of rows as examples (names + key metrics only)
        sample_limit = int(data.get("sample_limit") or 50)

        compact_rows = []
        for el in elements[:sample_limit]:
            if not isinstance(el, dict):
                continue
            pivots_resolved = el.get("pivotValuesResolved") or []
            seg_names = []
            for pv in pivots_resolved:
                if not isinstance(pv, dict):
                    continue
                name = pv.get("name") or pv.get("urn")
                if name:
                    seg_names.append(str(name))
            metrics = el.get("metrics") or {}
            derived = el.get("derived") or {}
            compact_rows.append(
                {
                    "segments": seg_names,
                    "metrics": {
                        "impressions": metrics.get("impressions"),
                        "clicks": metrics.get("clicks"),
                        "costInLocalCurrency": metrics.get("costInLocalCurrency"),
                    },
                    "derived": {
                        "ctr": derived.get("ctr"),
                        "avg_cpc_local": derived.get("avg_cpc_local"),
                    },
                }
            )

        analytics_payload = {
            "platform": "linkedin",
            "source_blob": enriched_path,
            "summary": summary,
            "context": context,
            "sample_rows": compact_rows,
        }

        # Use a smaller, more cost‑efficient model by default, and keep prompts compact.
        model = resolve_marketing_model(data.get("llm_model"))

        prompt_cfg = AD_SUMMARY_PROMPTS.get(("linkedin", "ad_analytics"))
        if not prompt_cfg:
            return jsonify({"error": "Prompt configuration missing for LinkedIn ad analytics"}), 500

        system_prompt = prompt_cfg["system"]
        user_prompt = prompt_cfg["user_template"].format(
            platform="linkedin",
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
            "## 📊 LinkedIn Ads Performance Report\n\n"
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
            }
        )
    except Exception as e:
        logger.error(f"Error in summarize_linkedin_ad_analytics: {traceback.format_exc()}")
        sanitized_error = sanitize_error_message(str(e))
        return jsonify({"error": sanitized_error}), 500

@marketing_bp.route('/mcp/tools/summarize_linkedin_creative_portfolio', methods=['POST'])
def summarize_linkedin_creative_portfolio():
    """
    Summarize a LinkedIn creative portfolio: per-ad top segments + overall recommendations.

    This expects enriched per-creative, per-pivot reports produced by
    fetch_linkedin_creative_demographics_portfolio.

    Request JSON:
      - items: list of objects, each with:
          * creative_id: string or int
          * pivot: e.g. MEMBER_JOB_TITLE
          * enriched_storage_path: GCS path to enriched blob
      - llm_model: optional model name (when omitted uses BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model)

    Behavior:
      - Aggregates per-creative totals and per-dimension top segments (Top 5 by CTR, with a
        small minimum impression threshold) from the provided enriched blobs.
      - If there is no data across all items, posts a "no data" message to Discord and
        skips OpenAI.
      - Otherwise sends a compact portfolio payload to OpenAI and posts the structured
        analysis to Discord.
    """
    data = request.json or {}
    items = data.get("items") or []
    if not isinstance(items, list) or not items:
        return jsonify({"error": "items is required and must be a non-empty list"}), 400

    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL_MARKETING") or os.environ.get("DISCORD_WEBHOOK_URL")

    try:
        from bigas.resources.marketing.storage_service import StorageService

        storage = StorageService()

        # Aggregate: creatives -> dimensions -> segments
        # Structure: { creative_id: { 'name': ..., 'pivots': { pivot_name: { segment_name: metrics } } } }
        creatives: Dict[str, Dict[str, Any]] = {}

        total_impr_all = 0
        total_clicks_all = 0

        for itm in items:
            creative_id_raw = itm.get("creative_id")
            pivot = (itm.get("pivot") or "").strip().upper()
            enriched_path = (itm.get("enriched_storage_path") or "").strip()
            if not creative_id_raw or not pivot or not enriched_path:
                continue

            cid = str(creative_id_raw).strip()
            try:
                obj = storage.get_json(enriched_path) or {}
            except Exception:
                logger.warning("Portfolio summarizer: failed to read %s", enriched_path)
                continue

            payload = obj.get("payload") or {}
            enriched = payload.get("enriched_response") or {}
            elements = enriched.get("elements") or []
            context = enriched.get("context") or {}
            logger.info(
                "summarize_linkedin_creative_portfolio: read path=%s creative=%s pivot=%s elements=%s",
                enriched_path,
                cid,
                pivot,
                len(elements),
            )

            creatives.setdefault(cid, {"id": cid, "name": None, "context": context, "pivots": {}})

            # Try to get ad name from context.creatives if present
            if not creatives[cid].get("name"):
                ctx_creatives = context.get("creatives") or []
                for c in ctx_creatives:
                    if not isinstance(c, dict):
                        continue
                    urn = c.get("urn") or ""
                    if urn.endswith(f":{cid}"):
                        creatives[cid]["name"] = c.get("name")
                        break

            pivot_map = creatives[cid]["pivots"].setdefault(pivot, {})

            for el in elements:
                if not isinstance(el, dict):
                    continue
                metrics = el.get("metrics") or {}
                derived = el.get("derived") or {}
                piv_resolved = el.get("pivotValuesResolved") or []

                # Segment key: join resolved names or URNs
                seg_parts = []
                for pv in piv_resolved:
                    if not isinstance(pv, dict):
                        continue
                    seg_name = pv.get("name") or pv.get("urn")
                    if seg_name:
                        seg_parts.append(str(seg_name))
                if not seg_parts:
                    continue

                seg_key = " / ".join(seg_parts)
                impr = metrics.get("impressions") or 0
                clicks = metrics.get("clicks") or 0
                cost = metrics.get("costInLocalCurrency")

                try:
                    impr_i = int(impr)
                except Exception:
                    impr_i = 0
                try:
                    clicks_i = int(clicks)
                except Exception:
                    clicks_i = 0
                try:
                    cost_d = Decimal(str(cost)) if cost is not None else Decimal("0")
                except Exception:
                    cost_d = Decimal("0")

                agg = pivot_map.setdefault(
                    seg_key,
                    {"impressions": 0, "clicks": 0, "costInLocalCurrency": Decimal("0")},
                )
                agg["impressions"] += impr_i
                agg["clicks"] += clicks_i
                agg["costInLocalCurrency"] += cost_d

                total_impr_all += impr_i
                total_clicks_all += clicks_i

        logger.info(
            "summarize_linkedin_creative_portfolio: aggregated total_impr_all=%s total_clicks_all=%s creatives=%s",
            total_impr_all,
            total_clicks_all,
            len(creatives),
        )

        # No data across all items?
        if total_impr_all == 0 and total_clicks_all == 0:
            # Log first item structure to help troubleshoot (path + first element keys/metrics)
            first_path = (items[0].get("enriched_storage_path") or "").strip() if items else ""
            first_el_sample: Dict[str, Any] = {}
            if first_path and creatives:
                try:
                    obj0 = storage.get_json(first_path) or {}
                    els = (obj0.get("payload") or {}).get("enriched_response") or {}
                    el_list = els.get("elements") or []
                    if el_list and isinstance(el_list[0], dict):
                        first_el = el_list[0]
                        first_el_sample = {
                            "keys": list(first_el.keys()),
                            "metrics_keys": list((first_el.get("metrics") or {}).keys()),
                            "metrics_sample": first_el.get("metrics"),
                        }
                except Exception as e:
                    first_el_sample = {"read_error": str(e)}
            logger.warning(
                "summarize_linkedin_creative_portfolio: no impressions/clicks; first_path=%s first_element_sample=%s",
                first_path,
                first_el_sample,
            )
            no_data_message = (
                "## 📊 LinkedIn Creative Portfolio Report\n\n"
                "No LinkedIn ad data was available for the specified creatives and period.\n\n"
                "No OpenAI analysis was generated."
            )
            if webhook_url:
                post_to_discord(webhook_url, no_data_message)
            return jsonify(
                {
                    "status": "success",
                    "had_data": False,
                    "discord_posted": bool(webhook_url),
                }
            )

        # Build compact per-ad summaries with Top 5 segments per pivot.
        # Apply a small impression threshold to avoid noisy 1/1 rows.
        min_impressions = int(data.get("min_impressions") or 10)
        top_k = int(data.get("top_k") or 5)

        ads_payload = []
        for cid, info in creatives.items():
            pivots_payload = {}
            totals_impr = 0
            totals_clicks = 0
            totals_cost = Decimal("0")

            for pivot_name, segs in info["pivots"].items():
                rows = []
                for seg, m in segs.items():
                    impr = m.get("impressions") or 0
                    clicks = m.get("clicks") or 0
                    cost = m.get("costInLocalCurrency") or Decimal("0")
                    if impr < min_impressions:
                        continue
                    ctr = (Decimal(clicks) / Decimal(impr) * Decimal(100)) if impr else None
                    avg_cpc = (cost / Decimal(clicks)) if clicks else None
                    rows.append(
                        {
                            "segment": seg,
                            "impressions": impr,
                            "clicks": clicks,
                            "ctr_pct": float(ctr) if ctr is not None else None,
                            "cost_local": float(cost),
                            "avg_cpc_local": float(avg_cpc) if avg_cpc is not None else None,
                        }
                    )
                    totals_impr += impr
                    totals_clicks += clicks
                    totals_cost += cost

                # Sort by CTR descending, then impressions
                rows.sort(
                    key=lambda r: ((r["ctr_pct"] or 0.0), r["impressions"]),
                    reverse=True,
                )
                pivots_payload[pivot_name] = rows[:top_k]

            ctr_total = (Decimal(totals_clicks) / Decimal(totals_impr) * Decimal(100)) if totals_impr else None
            avg_cpc_total = (totals_cost / Decimal(totals_clicks)) if totals_clicks else None

            ads_payload.append(
                {
                    "creative_id": cid,
                    "name": info.get("name"),
                    "totals": {
                        "impressions": totals_impr,
                        "clicks": totals_clicks,
                        "ctr_pct": float(ctr_total) if ctr_total is not None else None,
                        "cost_local": float(totals_cost),
                        "avg_cpc_local": float(avg_cpc_total) if avg_cpc_total is not None else None,
                    },
                    "pivots": pivots_payload,
                }
            )

        analytics_payload = {
            "platform": "linkedin",
            "ads": ads_payload,
        }

        model = resolve_marketing_model(data.get("llm_model"))

        prompt_cfg = AD_SUMMARY_PROMPTS.get(("linkedin", "creative_portfolio"))
        if not prompt_cfg:
            return jsonify({"error": "Prompt configuration missing for LinkedIn creative portfolio"}), 500

        system_prompt = prompt_cfg["system"]
        user_prompt = prompt_cfg["user_template"].format(
            platform="linkedin",
            payload=json.dumps(analytics_payload, indent=2),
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

        discord_message = (
            "## 📊 LinkedIn Creative Portfolio Report\n\n"
            f"{analysis_text}\n\n"
            "---\n"
            "_This report is based on per-creative, per-dimension LinkedIn adAnalytics data._"
        )

        if webhook_url:
            post_long_to_discord(webhook_url, discord_message)

        return jsonify(
            {
                "status": "success",
                "had_data": True,
                "discord_posted": bool(webhook_url),
                "used_model": model,
                "ads_count": len(ads_payload),
            }
        )
    except Exception:
        logger.error("Error in summarize_linkedin_creative_portfolio: %s", traceback.format_exc())
        sanitized_error = sanitize_error_message(str(traceback.format_exc()))
        return jsonify({"error": sanitized_error}), 500

@marketing_bp.route('/mcp/tools/run_linkedin_portfolio_report_async', methods=['POST'])
def run_linkedin_portfolio_report_async():
    """
    Async entrypoint for LinkedIn portfolio report.
    Enqueues a background job and returns job metadata immediately.
    """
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
        target=_run_linkedin_portfolio_job,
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

@marketing_bp.route('/mcp/tools/run_linkedin_portfolio_report', methods=['POST'])
def run_linkedin_portfolio_report():
    """
    Run the full LinkedIn portfolio pipeline in one request: discover creatives for a period,
    fetch per-creative demographic data (job title, job function, country), then summarize
    with the creative-portfolio summarizer and post to Discord.

    Uses job title, function, and country pivots so the report includes segment insights.
    If no demographic data is available, falls back to CREATIVE-level ad analytics + ad-analytics summarizer.

    Request JSON:
      - account_urn: urn:li:sponsoredAccount:XXXX (required if not set in env)
      - discovery_relative_range: LAST_7_DAYS | LAST_30_DAYS | LAST_90_DAYS (default: LAST_30_DAYS). Or use discovery_start_date/end_date.
      - discovery_start_date / discovery_end_date: YYYY-MM-DD (optional; overrides relative_range)
      - min_impressions: only creatives with at least this many impressions in discovery (default: 1)
      - store_raw, force_refresh: same as list/fetch endpoints (defaults: true, false)
      - include_entity_names: for enriched responses (default: true)
      - max_creatives_per_run: max creatives to fetch demographics for (default: 10)
      - llm_model: passed to summarizer (optional; when omitted uses BIGAS_MARKETING_LLM_MODEL, then LLM_MODEL, then default Gemini model)

    Response: status, creatives_discovered, had_data, discord_posted, used_model, report_type (portfolio | ad_analytics), and any error.
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data)
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    # For MCP clients with hard per-call limits (e.g. 30s), return immediately and poll.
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
            target=_run_linkedin_portfolio_job,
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

    account_urn = (data.get("account_urn") or os.environ.get("LINKEDIN_AD_ACCOUNT_URN") or "").strip()
    if not account_urn:
        return jsonify({"error": "account_urn is required (or set LINKEDIN_AD_ACCOUNT_URN)."}), 400
    if account_urn.isdigit():
        account_urn = f"urn:li:sponsoredAccount:{account_urn}"

    # 1) Discovery: list creatives for period (default LAST_30_DAYS)
    discovery_payload = {
        "account_urn": account_urn,
        "discovery_relative_range": data.get("discovery_relative_range") or "LAST_30_DAYS",
        "discovery_start_date": (data.get("discovery_start_date") or "").strip() or None,
        "discovery_end_date": (data.get("discovery_end_date") or "").strip() or None,
        "min_impressions": int(data.get("min_impressions") or 1),
        "store_raw": data.get("store_raw", True),
        "force_refresh": bool(data.get("force_refresh", False)),
    }
    discovery_payload = {k: v for k, v in discovery_payload.items() if v is not None}

    try:
        with current_app.test_request_context(
            path="/mcp/tools/list_linkedin_creatives_for_period",
            method="POST",
            json=discovery_payload,
        ):
            disc_resp = list_linkedin_creatives_for_period()
        if isinstance(disc_resp, tuple):
            disc_resp, disc_status = disc_resp[0], disc_resp[1]
        else:
            disc_status = disc_resp.status_code if hasattr(disc_resp, "status_code") else 200
        disc_body = disc_resp.get_json() if hasattr(disc_resp, "get_json") else {}
        if disc_status != 200 or (isinstance(disc_body, dict) and disc_body.get("error")):
            return (
                jsonify(disc_body if isinstance(disc_body, dict) else {"error": "Discovery failed"}),
                disc_status if disc_status >= 400 else 500,
            )

        creatives_list = disc_body.get("creatives") or []
        creative_ids = [c["creative_id"] for c in creatives_list if c.get("creative_id")]

        if not creative_ids:
            webhook_url = os.environ.get("DISCORD_WEBHOOK_URL_MARKETING") or os.environ.get("DISCORD_WEBHOOK_URL")
            no_creatives_msg = (
                "## 📊 LinkedIn Creative Portfolio Report\n\n"
                "No creatives with activity in the discovery period (or none above min_impressions).\n\n"
                "No report or summary was run."
            )
            if webhook_url:
                post_to_discord(webhook_url, no_creatives_msg)
            date_range_out = disc_body.get("date_range") or {}
            return jsonify(
                {
                    "status": "success",
                    "creatives_discovered": 0,
                    "had_data": False,
                    "discord_posted": bool(webhook_url),
                    "message": "no_creatives",
                    "date_range": date_range_out,
                }
            )

        date_range = disc_body.get("date_range") or {}
        start_date_s = date_range.get("start_date")
        end_date_s = date_range.get("end_date")
        if not start_date_s or not end_date_s:
            return jsonify({"error": "Discovery did not return date_range"}), 500

        max_creatives = int(data.get("max_creatives_per_run") or 10)
        limited_creative_ids = creative_ids[:max_creatives]

        # 2) Fetch per-creative demographics (job title, function, country) for portfolio insights
        demographics_payload = {
            "account_urn": account_urn,
            "start_date": start_date_s,
            "end_date": end_date_s,
            "creative_ids": limited_creative_ids,
            "pivots": list(LINKEDIN_PORTFOLIO_REPORT_PIVOTS),
            "store_raw": data.get("store_raw", True),
            "force_refresh": bool(data.get("force_refresh", False)),
            "include_entity_names": bool(data.get("include_entity_names", True)),
        }
        with current_app.test_request_context(
            path="/mcp/tools/fetch_linkedin_creative_demographics_portfolio",
            method="POST",
            json=demographics_payload,
        ):
            demo_resp = fetch_linkedin_creative_demographics_portfolio()
        if isinstance(demo_resp, tuple):
            demo_resp, demo_status = demo_resp[0], demo_resp[1]
        else:
            demo_status = demo_resp.status_code if hasattr(demo_resp, "status_code") else 200
        demo_body = demo_resp.get_json() if hasattr(demo_resp, "get_json") else {}
        if demo_status != 200 or (isinstance(demo_body, dict) and demo_body.get("error")):
            return (
                jsonify(demo_body if isinstance(demo_body, dict) else {"error": "Demographics fetch failed"}),
                demo_status if demo_status >= 400 else 500,
            )

        # Build items for portfolio summarizer: need creative_id, pivot, enriched_storage_path
        results = demo_body.get("results") or []
        portfolio_items = [
            {"creative_id": r["creative_id"], "pivot": r["pivot"], "enriched_storage_path": r["enriched_storage_path"]}
            for r in results
            if r.get("enriched_storage_path")
        ]

        if portfolio_items:
            # 3a) Summarize with creative-portfolio summarizer (includes job title, function, country insights)
            summarize_payload = {
                "items": portfolio_items,
                "llm_model": resolve_marketing_model(data.get("llm_model")),
            }
            with current_app.test_request_context(
                path="/mcp/tools/summarize_linkedin_creative_portfolio",
                method="POST",
                json=summarize_payload,
            ):
                sum_resp = summarize_linkedin_creative_portfolio()
            if isinstance(sum_resp, tuple):
                sum_resp, sum_status = sum_resp[0], sum_resp[1]
            else:
                sum_status = sum_resp.status_code if hasattr(sum_resp, "status_code") else 200
            sum_body = sum_resp.get_json() if hasattr(sum_resp, "get_json") else {}
            if sum_status != 200 or (isinstance(sum_body, dict) and sum_body.get("error")):
                return (
                    jsonify(sum_body if isinstance(sum_body, dict) else {"error": "Portfolio summarize failed"}),
                    sum_status if sum_status >= 400 else 500,
                )
            # Provide a single CREATIVE-level enriched path for cross-platform (fetch reuses cache when possible)
            ad_analytics_payload = {
                "account_urn": account_urn,
                "start_date": start_date_s,
                "end_date": end_date_s,
                "pivot": "CREATIVE",
                "store_raw": data.get("store_raw", True),
                "force_refresh": False,
                "include_entity_names": bool(data.get("include_entity_names", True)),
            }
            with current_app.test_request_context(
                path="/mcp/tools/fetch_linkedin_ad_analytics_report",
                method="POST",
                json=ad_analytics_payload,
            ):
                fetch_resp = fetch_linkedin_ad_analytics_report()
            if isinstance(fetch_resp, tuple):
                fetch_resp = fetch_resp[0]
            fetch_body = fetch_resp.get_json() if hasattr(fetch_resp, "get_json") else {}
            enriched_path = (fetch_body.get("enriched_storage_path") or "").strip() if isinstance(fetch_body, dict) else None
            return jsonify(
                {
                    "status": "success",
                    "creatives_discovered": len(creative_ids),
                    "had_data": sum_body.get("had_data", True),
                    "discord_posted": sum_body.get("discord_posted", False),
                    "used_model": sum_body.get("used_model"),
                    "report_type": "portfolio",
                    "date_range": {"start_date": start_date_s, "end_date": end_date_s},
                    "enriched_storage_path": enriched_path or None,
                }
            )

        # 3b) Fallback: no demographic data — use CREATIVE-level ad analytics + ad-analytics summarizer
        logger.warning(
            "run_linkedin_portfolio_report: no portfolio items with enriched_storage_path (results=%s); falling back to CREATIVE ad analytics",
            len(results),
        )
        ad_analytics_payload = {
            "account_urn": account_urn,
            "start_date": start_date_s,
            "end_date": end_date_s,
            "pivot": "CREATIVE",
            "store_raw": data.get("store_raw", True),
            "force_refresh": bool(data.get("force_refresh", False)),
            "include_entity_names": bool(data.get("include_entity_names", True)),
        }
        with current_app.test_request_context(
            path="/mcp/tools/fetch_linkedin_ad_analytics_report",
            method="POST",
            json=ad_analytics_payload,
        ):
            fetch_resp = fetch_linkedin_ad_analytics_report()
        if isinstance(fetch_resp, tuple):
            fetch_resp, fetch_status = fetch_resp[0], fetch_resp[1]
        else:
            fetch_status = fetch_resp.status_code if hasattr(fetch_resp, "status_code") else 200
        fetch_body = fetch_resp.get_json() if hasattr(fetch_resp, "get_json") else {}
        if fetch_status != 200 or (isinstance(fetch_body, dict) and fetch_body.get("error")):
            return (
                jsonify(fetch_body if isinstance(fetch_body, dict) else {"error": "Ad analytics fetch failed"}),
                fetch_status if fetch_status >= 400 else 500,
            )

        enriched_path = fetch_body.get("enriched_storage_path") if isinstance(fetch_body, dict) else None
        if not enriched_path:
            webhook_url = os.environ.get("DISCORD_WEBHOOK_URL_MARKETING") or os.environ.get("DISCORD_WEBHOOK_URL")
            no_data_msg = (
                "## 📊 LinkedIn Creative Portfolio Report\n\n"
                "No demographic data was available and ad analytics fetch did not return an enriched path.\n\n"
                "No OpenAI analysis was generated."
            )
            if webhook_url:
                post_to_discord(webhook_url, no_data_msg)
            return jsonify(
                {
                    "status": "success",
                    "creatives_discovered": len(creative_ids),
                    "had_data": False,
                    "discord_posted": bool(webhook_url),
                    "message": "no_enriched_path",
                    "report_type": "ad_analytics",
                    "date_range": {"start_date": start_date_s, "end_date": end_date_s},
                }
            )

        summarize_payload = {
            "enriched_storage_path": enriched_path,
            "llm_model": resolve_marketing_model(data.get("llm_model")),
            "sample_limit": int(data.get("sample_limit") or 50),
        }
        with current_app.test_request_context(
            path="/mcp/tools/summarize_linkedin_ad_analytics",
            method="POST",
            json=summarize_payload,
        ):
            sum_resp = summarize_linkedin_ad_analytics()
        if isinstance(sum_resp, tuple):
            sum_resp, sum_status = sum_resp[0], sum_resp[1]
        else:
            sum_status = sum_resp.status_code if hasattr(sum_resp, "status_code") else 200
        sum_body = sum_resp.get_json() if hasattr(sum_resp, "get_json") else {}
        if sum_status != 200 or (isinstance(sum_body, dict) and sum_body.get("error")):
            return (
                jsonify(sum_body if isinstance(sum_body, dict) else {"error": "Summarize failed"}),
                sum_status if sum_status >= 400 else 500,
            )

        return jsonify(
            {
                "status": "success",
                "creatives_discovered": len(creative_ids),
                "had_data": sum_body.get("had_data", True),
                "discord_posted": sum_body.get("discord_posted", False),
                "enriched_storage_path": enriched_path,
                "used_model": sum_body.get("used_model"),
                "report_type": "ad_analytics",
                "date_range": {"start_date": start_date_s, "end_date": end_date_s},
            }
        )
    except Exception:
        logger.error("Error in run_linkedin_portfolio_report: %s", traceback.format_exc())
        sanitized_error = sanitize_error_message(str(traceback.format_exc()))
        return jsonify({"error": sanitized_error}), 500
