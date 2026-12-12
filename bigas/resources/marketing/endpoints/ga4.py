"""Marketing MCP routes: ga4."""
from bigas.resources.marketing.endpoints._common import *
from bigas.resources.marketing.endpoints import _common as _m

@marketing_bp.route('/mcp/tools/fetch_analytics_report', methods=['POST'])
def fetch_analytics_report():
    # Rate limiting check
    if not check_rate_limit("fetch_analytics_report"):
        return jsonify({"error": "Rate limit exceeded. Try again later."}), 429
    
    # Validate request data
    data = request.json
    is_valid, error_msg = validate_request_data(data)
    if not is_valid:
        return jsonify({"error": error_msg}), 400
    
    start_date, end_date = get_date_range_strings(30)
    start_date = data.get('start_date', start_date)
    end_date = data.get('end_date', end_date)
    metrics = data.get('metrics', ['activeUsers'])
    dimensions = data.get('dimensions', ['country'])
    
    # Validate date range
    is_valid, error_msg = validate_date_range(start_date, end_date)
    if not is_valid:
        return jsonify({"error": error_msg}), 400
    
    # Validate metrics and dimensions
    is_valid, error_msg = validate_ga4_metrics_dimensions(metrics, dimensions)
    if not is_valid:
        return jsonify({"error": error_msg}), 400
    
    current_ga4_property_id = os.environ.get("GA4_PROPERTY_ID")
    if not current_ga4_property_id:
        return jsonify(ga4_unconfigured_payload()), 400

    try:
        ga_response = get_ga_report_with_cache(current_ga4_property_id, start_date, end_date, metrics, dimensions)
        processed_data = process_ga_response(ga_response)
        return jsonify({"status": "success", "data": processed_data})
    except Exception as e:
        logger.error(f"Error in fetch_analytics_report: {traceback.format_exc()}")
        sanitized_error = sanitize_error_message(str(e))
        return jsonify({"error": sanitized_error}), 500

@marketing_bp.route('/mcp/tools/fetch_custom_report', methods=['POST'])
def fetch_custom_report():
    # Rate limiting check
    if not check_rate_limit("fetch_custom_report"):
        return jsonify({"error": "Rate limit exceeded. Try again later."}), 429
    
    # Validate request data
    data = request.json
    is_valid, error_msg = validate_request_data(data, required_fields=['dimensions', 'metrics', 'date_ranges'])
    if not is_valid:
        return jsonify({"error": error_msg}), 400
    
    try:
        # Normalize dimensions and metrics
        dimensions = [convert_dimension_name(d) for d in data['dimensions']]
        metrics = [convert_metric_name(m) for m in data['metrics']]
        date_ranges = data['date_ranges']
        
        # Validate metrics and dimensions
        is_valid, error_msg = validate_ga4_metrics_dimensions(metrics, dimensions)
        if not is_valid:
            return jsonify({"error": error_msg}), 400
        
        # Validate date ranges
        for dr in date_ranges:
            is_valid, error_msg = validate_date_range(dr['start_date'], dr['end_date'])
            if not is_valid:
                return jsonify({"error": f"Invalid date range: {error_msg}"}), 400
        
        current_ga4_property_id = os.environ.get("GA4_PROPERTY_ID")
        if not current_ga4_property_id:
            return jsonify(ga4_unconfigured_payload()), 400

        all_processed_data = {}
        for dr in date_ranges:
            ga_response = get_ga_report_with_cache(current_ga4_property_id, dr['start_date'], dr['end_date'], metrics, dimensions)
            processed_data = process_ga_response(ga_response)
            all_processed_data[dr.get('name', f"{dr['start_date']}_to_{dr['end_date']}")] = processed_data
        return jsonify({"status": "success", "data": all_processed_data})
    except KeyError as e:
        return jsonify({"error": f"Missing required field: {e}"}), 400
    except Exception as e:
        logger.error(f"Error in fetch_custom_report: {traceback.format_exc()}")
        sanitized_error = sanitize_error_message(str(e))
        return jsonify({"error": sanitized_error}), 500

@marketing_bp.route('/mcp/tools/ask_analytics_question', methods=['POST'])
def ask_analytics_question():
    # Rate limiting check
    if not check_rate_limit("ask_analytics_question"):
        return jsonify({"error": "Rate limit exceeded. Try again later."}), 429
    
    # Validate request data
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data, required_fields=['question'])
    if not is_valid:
        return jsonify({"error": error_msg}), 400
    
    question = data.get('question')
    if not question: 
        return jsonify({"error": "Question not provided"}), 400
    
    # Validate question length
    if len(question) > 500:
        return jsonify({"error": "Question too long (max 500 characters)"}), 400

    if is_strategy_analytics_question(str(question)):
        return jsonify({"error": STRATEGY_ANALYTICS_REJECT}), 400

    property_id, project_key, ga4_error = resolve_ga4_property(
        question,
        project_key=data.get("project_key") or data.get("project_keys"),
        property_id=data.get("property_id") or data.get("ga4_property_id"),
    )
    if ga4_error:
        return jsonify({"error": ga4_error}), 400
    if not property_id:
        return jsonify(ga4_unconfigured_payload()), 400

    analytics_question = scrub_analytics_question(question, project_key)
    
    try:
        service = MarketingAnalyticsService(OPENAI_API_KEY)
        answer = service.answer_question(
            property_id,
            analytics_question,
            host_name=ga4_hostname_constraint(project_key),
        )
        return jsonify({"answer": answer, "project_key": project_key, "ga4_property_id": property_id})
    except Exception as e:
        logger.error(f"Error in ask_analytics_question: {traceback.format_exc()}")
        sanitized_error = sanitize_error_message(str(e))
        return jsonify({"error": sanitized_error}), 500

@marketing_bp.route('/mcp/tools/analyze_trends', methods=['POST'])
def analyze_trends():
    # Rate limiting check
    if not check_rate_limit("analyze_trends"):
        return jsonify({"error": "Rate limit exceeded. Try again later."}), 429
    
    # Validate request data
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data)
    if not is_valid:
        return jsonify({"error": error_msg}), 400
    
    # Handle different parameter formats
    if 'metric' in data:
        # Single metric format - convert to proper format
        metric_name = convert_metric_name(data['metric'])
        metrics = [metric_name]
    else:
        # Handle array of metrics
        raw_metrics = data.get('metrics', ['activeUsers'])
        metrics = [convert_metric_name(m) for m in raw_metrics]
    
    dimensions = data.get('dimensions', ['country'])
    
    # Validate metrics and dimensions
    is_valid, error_msg = validate_ga4_metrics_dimensions(metrics, dimensions)
    if not is_valid:
        return jsonify({"error": error_msg}), 400
    
    # Handle date range parameter
    date_range = data.get('date_range', 'last_30_days')
    
    # Validate date range parameter
    valid_date_ranges = ['last_7_days', 'last_30_days']
    if date_range not in valid_date_ranges:
        return jsonify({"error": f"Invalid date_range. Must be one of: {', '.join(valid_date_ranges)}"}), 400
    
    # Check if Discord webhook is available (marketing channel).
    # Default false so MCP/Grok chat does not spam the marketing channel.
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL_MARKETING") or os.environ.get("DISCORD_WEBHOOK_URL")
    post_to_discord_enabled = bool(webhook_url) and request_flag(data, "post_to_discord", False)
    
    try:
        # Define time frames based on date_range parameter
        today = datetime.now()
        if date_range == 'last_7_days':
            time_frames = [
                {
                    "name": "last_7_days", 
                    "start_date": (today - timedelta(days=7)).strftime("%Y-%m-%d"), 
                    "end_date": today.strftime("%Y-%m-%d"), 
                    "comparison_start_date": (today - timedelta(days=14)).strftime("%Y-%m-%d"), 
                    "comparison_end_date": (today - timedelta(days=8)).strftime("%Y-%m-%d")
                }
            ]
        elif date_range == 'last_30_days':
            time_frames = [
                {
                    "name": "last_30_days", 
                    "start_date": (today - timedelta(days=30)).strftime("%Y-%m-%d"), 
                    "end_date": today.strftime("%Y-%m-%d"), 
                    "comparison_start_date": (today - timedelta(days=60)).strftime("%Y-%m-%d"), 
                    "comparison_end_date": (today - timedelta(days=31)).strftime("%Y-%m-%d")
                }
            ]
        else:
            # Default to both time frames
            time_frames = [
                {
                    "name": "last_7_days", 
                    "start_date": (today - timedelta(days=7)).strftime("%Y-%m-%d"), 
                    "end_date": today.strftime("%Y-%m-%d"), 
                    "comparison_start_date": (today - timedelta(days=14)).strftime("%Y-%m-%d"), 
                    "comparison_end_date": (today - timedelta(days=8)).strftime("%Y-%m-%d")
                },
                {
                    "name": "last_30_days", 
                    "start_date": (today - timedelta(days=30)).strftime("%Y-%m-%d"), 
                    "end_date": today.strftime("%Y-%m-%d"), 
                    "comparison_start_date": (today - timedelta(days=60)).strftime("%Y-%m-%d"), 
                    "comparison_end_date": (today - timedelta(days=31)).strftime("%Y-%m-%d")
                }
            ]
        
        # Get actual trend data using the service
        service = MarketingAnalyticsService(OPENAI_API_KEY)
        result = service.trend_analysis_service.analyze_trends_with_insights(
            os.environ.get("GA4_PROPERTY_ID"), metrics, dimensions, date_range
        )
        
        # The result already contains formatted data
        formatted_trends = result["data"]
        
        # Post to Discord if webhook is available
        if post_to_discord_enabled:
            # Create a summary message for Discord
            discord_message = f"# 📈 Trend Analysis Report\n\n"
            discord_message += f"**Metrics**: {', '.join(metrics)}\n"
            discord_message += f"**Dimensions**: {', '.join(dimensions)}\n"
            discord_message += f"**Date Range**: {date_range}\n\n"
            
            # Add key insights from the data
            for time_frame, data in formatted_trends.items():
                summary = data.get("summary", {})
                discord_message += f"**{time_frame.replace('_', ' ').title()}**:\n"
                discord_message += f"• Current Period: {summary.get('current_period_total', 0):,}\n"
                discord_message += f"• Previous Period: {summary.get('previous_period_total', 0):,}\n"
                discord_message += f"• Change: {summary.get('percentage_change', 0):+.1f}%\n"
                discord_message += f"• Trend: {summary.get('trend_direction', 'stable')}\n\n"
            
            # Post the data summary
            post_to_discord(webhook_url, discord_message)
            
            # Post AI insights separately
            ai_insights_message = f"**🤖 AI Insights**:\n{result['ai_insights']}"
            post_to_discord(webhook_url, ai_insights_message)
        
        return jsonify({
            "status": "success", 
            "data": result["data"],
            "ai_insights": result["ai_insights"],
            "discord_posted": post_to_discord_enabled,
            "metadata": {
                "metrics_analyzed": metrics,
                "dimensions_analyzed": dimensions,
                "date_range_requested": date_range,
                "time_frames_analyzed": list(result["data"].keys())
            }
        })
    except Exception as e:
        logger.error(f"Error in analyze_trends: {traceback.format_exc()}")
        sanitized_error = sanitize_error_message(str(e))
        return jsonify({"error": sanitized_error}), 500

@marketing_bp.route('/mcp/tools/lookup_board_releases', methods=['POST'])
def lookup_board_releases():
    """
    Return board releases and the default unreleased version for a project.

    Request JSON: { "project_key": "VFA" }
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
    Biweekly job: latest Pass or Fund case + full VFA deal memo → content PRs.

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
