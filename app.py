import os
import json
import logging
from flask import Flask, jsonify, request
from dotenv import load_dotenv

from bigas.access import (
    is_valid_mcp_credential,
    provided_mcp_credential,
    reject_if_query_access_key,
    unauthorized_response,
)
from bigas.mcp_urls import mcp_public_base_url
from bigas.registry import registry

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def _jsonrpc_result(request_id, result):
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _jsonrpc_error(request_id, code: int, message: str, data=None):
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": err}


def _mcp_server_card(app: Flask):
    base = mcp_public_base_url()
    header_name = app.config.get("BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key")
    restricted = app.config.get("BIGAS_ACCESS_MODE") == "restricted"
    return {
        "name": "Bigas Modular AI Agent",
        "description": "Open-source virtual HQ for solo founders: board to reviewed PRs and releases, analytics, ads and DevOps tools; outside agents get Look, Propose or Operate access.",
        "schemaVersion": "1.0",
        "transport": {
            "type": "http",
            "baseUrl": base,
            "manifestUrl": f"{base}/mcp/manifest",
            "openapiUrl": f"{base}/openapi.json",
        },
        "auth": {
            "type": "api_key",
            "location": "header",
            "header": header_name,
            "optional": not restricted,
            "alternatives": ["Authorization: Bearer <key or agent token>"],
        },
        "tags": [
            "solo-founder",
            "devops",
            "pull-requests",
            "marketing",
            "analytics",
            "agent-governance",
            "human-in-the-loop",
        ],
    }


def _load_access_control_config(app: Flask) -> None:
    """
    Load simple access control configuration from environment variables and
    attach it to the Flask app config.

    BIGAS_ACCESS_MODE:
        - "open": no access key required (default only when BIGAS_ENV=local off Cloud Run).
        - "restricted": require a valid access key on protected routes (default elsewhere).

    BIGAS_ACCESS_KEYS:
        - Comma-separated list of allowed access keys.
        - Required when BIGAS_ACCESS_MODE="restricted".

    BIGAS_ACCESS_HEADER:
        - HTTP header name to read the access key from.
        - Defaults to "X-Bigas-Access-Key".
    """
    from bigas.access import resolve_access_mode

    mode = resolve_access_mode()

    header_name = os.environ.get("BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key").strip() or "X-Bigas-Access-Key"

    raw_keys = os.environ.get("BIGAS_ACCESS_KEYS", "")
    keys = {k.strip() for k in raw_keys.split(",") if k.strip()}

    if mode == "restricted" and not keys:
        raise ValueError(
            "BIGAS_ACCESS_MODE is set to 'restricted' but no BIGAS_ACCESS_KEYS are configured."
        )

    app.config["BIGAS_ACCESS_MODE"] = mode
    app.config["BIGAS_ACCESS_HEADER"] = header_name
    app.config["BIGAS_ACCESS_KEYS"] = keys

    logger.info("Access control mode set to '%s'. Protected routes will require header '%s' when restricted.", mode, header_name)


def create_app():
    """Create and configure an instance of the Flask application."""
    # Local development convenience: load `.env` if present.
    # In Cloud Run / production, environment variables are typically injected by the platform.
    load_dotenv(override=False)

    # Standalone + SECRET_MANAGER=true: overlay env from Google Secret Manager (one secret, JSON key-value map).
    try:
        from bigas.secrets import load_secrets_from_secret_manager
        load_secrets_from_secret_manager()
    except Exception as e:
        logger.warning("Secrets loader failed (continuing with existing env): %s", e)

    app = Flask(__name__)

    trust_proxy = os.environ.get("TRUST_PROXY_HEADERS", "true").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    if trust_proxy:
        from werkzeug.middleware.proxy_fix import ProxyFix

        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    # Check deployment mode
    deployment_mode = os.environ.get("DEPLOYMENT_MODE", "standalone")

    # Ensure environment variables are set based on deployment mode
    if deployment_mode == "saas":
        # In SaaS mode, GA4_PROPERTY_ID comes from the SaaS layer per-company
        logger.info("Running in SaaS mode - GA4_PROPERTY_ID will be provided per-request")
    else:
        if not os.environ.get("GA4_PROPERTY_ID"):
            logger.info(
                "GA4 analytics disabled (GA4_PROPERTY_ID not set); marketing GA4 tools return "
                "'GA4 not configured' until you set it."
            )

    has_llm_key = any(
        os.environ.get(name)
        for name in ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY")
    )
    if not has_llm_key:
        logger.warning(
            "No LLM API key set (GEMINI_API_KEY, OPENAI_API_KEY, or ANTHROPIC_API_KEY). "
            "LLM features will not work."
        )

    # Load simple access control configuration (open vs restricted)
    _load_access_control_config(app)

    from bigas.chat.auth import validate_chat_auth_config

    validate_chat_auth_config()

    from bigas.gateway.service import gateway_enabled, validate_gateway_config

    validate_gateway_config(app.config["BIGAS_ACCESS_MODE"])
    if gateway_enabled():
        logger.info("Agent gateway is on: outside agents are checked against their access level.")

    with app.app_context():
        # Import and register blueprints from each resource
        from bigas.resources.marketing.endpoints import marketing_bp, get_manifest as get_marketing_manifest
        from bigas.resources.product.endpoints import product_bp, get_manifest as get_product_manifest
        from bigas.resources.product.x_posts.endpoints import x_posts_bp
        from bigas.social_posts.endpoints import social_posts_bp
        from bigas.resources.product.external_publish.endpoints import external_publish_bp
        from bigas.resources.cto.endpoints import cto_bp, get_manifest as get_cto_manifest
        from bigas.resources.cto.qa_agent.endpoints import qa_proposals_bp
        from bigas.resources.devops.endpoints import devops_bp, get_manifest as get_devops_manifest

        app.register_blueprint(marketing_bp)
        app.register_blueprint(product_bp)
        app.register_blueprint(x_posts_bp)
        app.register_blueprint(social_posts_bp)
        app.register_blueprint(external_publish_bp)
        app.register_blueprint(qa_proposals_bp)
        app.register_blueprint(cto_bp)
        app.register_blueprint(devops_bp)

        get_chat_manifest = None
        if os.environ.get("CHAT_ENABLED", "true").strip().lower() in ("1", "true", "yes"):
            from bigas.resources.chat.endpoints import chat_bp, get_manifest as get_chat_manifest

            app.register_blueprint(chat_bp)
            logger.info("Registered chat blueprint.")

            from bigas.resources.tickets.endpoints import tickets_bp

            app.register_blueprint(tickets_bp)
            logger.info("Registered tickets blueprint.")

        from bigas.resources.email.endpoints import email_bp

        app.register_blueprint(email_bp)
        logger.info("Registered email ingest blueprint.")

        get_outbound_email_manifest = None
        if os.environ.get("ENABLE_OUTBOUND_EMAIL", "").strip().lower() in ("1", "true", "yes"):
            from bigas.resources.email.outbound_endpoints import (
                get_manifest as get_outbound_email_manifest,
                outbound_email_bp,
            )

            app.register_blueprint(outbound_email_bp)
            logger.info("Registered outbound email blueprint.")
        else:
            get_outbound_email_manifest = None

        from bigas.gateway.endpoints import gateway_bp
        from bigas.gateway.agent_runs import agent_runs_bp

        app.register_blueprint(gateway_bp)
        app.register_blueprint(agent_runs_bp)

        from bigas.eval.endpoints import eval_bp

        app.register_blueprint(eval_bp)
        logger.info("Registered model eval blueprint.")

        logger.info("Registered marketing blueprint.")
        logger.info("Registered product blueprint.")
        logger.info("Registered X-post approval blueprint.")
        logger.info("Registered QA proposal approval blueprint.")
        logger.info("Registered CTO blueprint.")
        logger.info("Registered DevOps blueprint.")

    # Discover configured providers once at startup
    try:
        registry.discover()
    except Exception as e:
        logger.warning("Provider registry discovery failed (continuing without providers): %s", e)

    # Paths that should always remain public, even in restricted mode.
    # POST /mcp still checks the access key inside the handler.
    from bigas.resources.chat.endpoints import BRAND_ICON_FILES

    public_paths = {
        "/health",
        "/mcp",
        "/mcp/manifest",
        "/mcp/providers",
        "/mcp/tools/github_workflow_run",
        "/openapi.json",
        "/api/auth/config",
        "/api/outbound-email/enabled",
    }

    def _is_public_path(path: str) -> bool:
        # Scheduler webhook: same X-Bigas-Access-Key as other cron jobs.
        if path.rstrip("/") == "/api/agents/evaluate-goals":
            return False
        if path.startswith("/tasks/eval/"):
            return False
        return (
            path in public_paths
            or path == "/"
            or path == "/login"
            or path.startswith("/login/")
            or path == "/robots.txt"
            or path == "/board"
            or path.startswith("/board/")
            or path == "/objectives"
            or path.startswith("/objectives/")
            or path == "/learnings"
            or path.startswith("/learnings/")
            or path == "/social-posts"
            or path.startswith("/social-posts/")
            or path == "/cockpit"
            or path.startswith("/cockpit/")
            or path == "/chat"
            or path.startswith("/chat/")
            or path == "/api/cockpit"
            or path.startswith("/api/cockpit/")
            or path.startswith("/api/x-posts")
            or path.startswith("/api/social-posts")
            or path.startswith("/api/external-publish")
            or path.startswith("/api/qa-proposals")
            or path.startswith("/eval/reports/")
            or path.startswith("/api/chat/")
            or path.startswith("/api/v1/chat/")
            or path == "/api/boards"
            or path.startswith("/api/boards/")
            or path == "/api/tickets"
            or path.startswith("/api/tickets/")
            or path == "/api/objectives"
            or path.startswith("/api/objectives/")
            or path.startswith("/api/okr/")
            or path == "/api/projects"
            or path.startswith("/api/projects/")
            or path.startswith("/api/agents")
            or path == "/api/gateway"
            or path.startswith("/api/gateway/")
            or path == "/api/agent-runs"
            or path.startswith("/api/agent-runs/")
            or path.startswith("/api/feed")
            or path.startswith("/api/auth/")
            or path.startswith("/assets/")
            # Landing screenshots in frontend/public/marketing (cockpit, outside-agents, …)
            or (
                path.startswith("/marketing/")
                and path.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".svg"))
            )
            or path.startswith("/.well-known/")
            or path.startswith("/oauth")
            or path.lstrip("/") in BRAND_ICON_FILES
        )

    @app.before_request
    def _bind_claim_gateway_agent():
        from bigas.tickets.claims import bind_request_gateway_agent

        bind_request_gateway_agent()

    @app.before_request
    def _enforce_access_key():
        """
        Enforce a simple shared access key when BIGAS_ACCESS_MODE is "restricted".
        The key is expected in the configured HTTP header. If missing or invalid,
        the request is rejected before handlers run.

        A ?access_key= query parameter is rejected in every mode, including open.
        """
        if request.path.rstrip("/") == "/api/agents/evaluate-goals":
            from bigas.access import verify_evaluate_goals_webhook_auth

            err = verify_evaluate_goals_webhook_auth()
            if err is not None:
                return err
            return

        if request.path.rstrip("/") == "/mcp/tools/post_scheduled_social":
            from bigas.access import verify_scheduled_task_auth

            err = verify_scheduled_task_auth(task_name="Post-scheduled-social")
            if err is not None:
                return err
            return

        if request.path.startswith("/tasks/eval/"):
            from bigas.access import verify_scheduled_task_auth

            err = verify_scheduled_task_auth(task_name="Model eval")
            if err is not None:
                return err
            return

        # Same order as mcp_endpoint(), verify_bigas_access_key(), and
        # verify_scheduled_task_auth(): a leaked ?access_key= is refused even
        # when the mode is open and even on routes that do not require a key.
        err = reject_if_query_access_key()
        if err is not None:
            return err

        mode = app.config.get("BIGAS_ACCESS_MODE", "open")
        if mode != "restricted":
            return

        # Outside-agent tokens only work on POST /mcp, where the gateway checks them.
        # This keeps agents off the direct /mcp/tools/* endpoints.
        from bigas.gateway.service import is_agent_token

        if request.path.rstrip("/") != "/mcp" and is_agent_token(provided_mcp_credential()):
            response = jsonify({"detail": "Agent tokens only work on /mcp."})
            response.status_code = 403
            return response

        # Allow health checks, manifest, and MCP discovery without a key
        if _is_public_path(request.path):
            return

        header_name = app.config.get("BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key")
        if not is_valid_mcp_credential(provided_mcp_credential()):
            logger.warning(
                "Rejected request to %s due to invalid or missing access key (header: %s).",
                request.path,
                header_name,
            )
            return unauthorized_response({"detail": "Invalid or missing access key"})

    @app.route('/health', methods=['GET'])
    def health_check():
        """Health check endpoint for Cloud Run startup probes."""
        return jsonify({"status": "healthy", "service": "bigas-core"})

    @app.route("/mcp/providers", methods=["GET"])
    def providers_status():
        """Return provider discovery status for all domains."""
        return jsonify(registry.status())

    @app.route('/mcp/manifest', methods=['GET'])
    def combined_manifest():
        """
        Dynamically generates a combined manifest from all registered resources.
        """
        marketing_manifest = {}
        product_manifest = {}
        cto_manifest = {}
        devops_manifest = {}
        chat_manifest = {}
        outbound_email_manifest = {}

        try:
            marketing_manifest = get_marketing_manifest() or {}
        except Exception:
            logger.exception("Failed to build marketing manifest")

        try:
            product_manifest = get_product_manifest() or {}
        except Exception:
            logger.exception("Failed to build product manifest")

        try:
            cto_manifest = get_cto_manifest() or {}
        except Exception:
            logger.exception("Failed to build CTO manifest")

        try:
            devops_manifest = get_devops_manifest() or {}
        except Exception:
            logger.exception("Failed to build DevOps manifest")

        if get_chat_manifest is not None:
            try:
                chat_manifest = get_chat_manifest() or {}
            except Exception:
                logger.exception("Failed to build chat manifest")

        try:
            if get_outbound_email_manifest is not None:
                outbound_email_manifest = get_outbound_email_manifest() or {}
        except Exception:
            logger.exception("Failed to build outbound email manifest")

        # Combine the tools from all manifests
        all_tools = (
            marketing_manifest.get('tools', [])
            + product_manifest.get('tools', [])
            + cto_manifest.get('tools', [])
            + devops_manifest.get('tools', [])
            + chat_manifest.get('tools', [])
            + outbound_email_manifest.get('tools', [])
        )

        # Create the combined manifest
        manifest = {
            "name": "Bigas Modular AI Agent",
            "version": "1.1",
            "description": "A multi-resource AI agent for marketing, product, CTO, and DevOps operations.",
            "tools": all_tools
        }
        return jsonify(manifest)

    register_mcp_jsonrpc_routes(app, lambda: combined_manifest().get_json() or {})
    from bigas.oauth.endpoints import register_mcp_oauth_routes

    register_mcp_oauth_routes(app)
    return app


def _mcp_tool_error_details(payload):
    """Return (error_code, error_message) from a failed tool payload or MCP result."""
    if not isinstance(payload, dict):
        return None, None
    structured = payload.get("structuredContent")
    source = structured if isinstance(structured, dict) else payload
    message = None
    code = None
    err = source.get("error")
    if isinstance(err, str) and err.strip():
        message = err.strip()
    elif err is not None and not isinstance(err, (dict, list)):
        text = str(err).strip()
        message = text or None
    raw_code = source.get("code")
    if isinstance(raw_code, int) and not isinstance(raw_code, bool):
        code = raw_code
    elif not message and isinstance(raw_code, str) and raw_code.strip():
        message = raw_code.strip()
    if not message:
        content = payload.get("content")
        if isinstance(content, list) and content and isinstance(content[0], dict):
            text = content[0].get("text")
            if isinstance(text, str) and text.strip():
                message = text.strip()
    return code, message


def _gateway_result(payload, is_error: bool) -> dict:
    if is_error and isinstance(payload, dict) and isinstance(payload.get("error"), str):
        text = payload["error"]
    elif isinstance(payload, dict) and payload.get("status") == "pending_approval":
        text = payload.get("message") or json.dumps(payload, ensure_ascii=False)
    else:
        text = json.dumps(payload, ensure_ascii=False)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": bool(is_error),
        "structuredContent": payload,
    }


def _gateway_call(app: Flask, agent: dict, selected: dict, arguments: dict) -> dict:
    """An outside agent's tool call: check, then run, hold or refuse it."""
    import time as _time

    from bigas.gateway import service as gateway
    from bigas.gateway.policy import ALLOW, HOLD

    tool_name = selected.get("name") or ""
    args, intent = gateway.split_intent(arguments)
    decision = gateway.check(agent, tool_name, arguments=args)
    if decision.outcome == HOLD:
        approval = gateway.create_approval(agent, selected, args, intent=intent, decision=decision)
        gateway.audit(
            agent,
            tool_name,
            "held",
            tier=decision.tier,
            code=decision.code,
            approval_id=approval["id"],
            arguments=args,
            exec_status="pending_approval",
        )
        try:
            from bigas.gateway import receipts

            receipts.on_tool(agent, tool_name, decision="held", arguments=args, approval_id=approval["id"])
        except Exception:
            logger.exception("Run receipt hold hook failed")
        return _gateway_result(gateway.pending_reply(approval), False)
    if decision.outcome != ALLOW:
        gateway.audit(
            agent,
            tool_name,
            "denied",
            tier=decision.tier,
            code=decision.code,
            arguments=args,
            exec_status="aborted",
        )
        try:
            from bigas.gateway import receipts

            receipts.on_tool(
                agent,
                tool_name,
                decision="denied",
                arguments=args,
                code=decision.code,
            )
        except Exception:
            logger.exception("Run receipt deny hook failed")
        return _gateway_result({"error": decision.reason, "code": decision.code}, True)

    reserved_id = ""
    if gateway.is_mutating_tier(decision.tier):
        try:
            reserved_id = gateway.reserve_mutating_audit(
                agent, tool_name, tier=decision.tier, arguments=args
            )
        except gateway.GatewayAuditError:
            return _gateway_result(
                {"error": "Audit log persistence failure: action aborted", "code": "audit_failed"},
                True,
            )

    started = _time.time()
    from bigas.gateway import request_cost
    from bigas.gateway.budget import OWNER_STATS_ID

    bigas_usd = 0.0
    actor_id = agent.get("id") or (OWNER_STATS_ID if agent.get("kind") == "owner" else "")
    with request_cost.track_gateway_agent_cost(actor_id):
        try:
            status_code, body, text = gateway.dispatch_with_owner_key(app, agent=agent)(
                selected.get("path") or "", (selected.get("method") or "POST").upper(), args
            )
        except Exception:
            logger.exception("Gateway tool dispatch failed for %s", tool_name)
            duration_ms = int((_time.time() - started) * 1000)
            if reserved_id:
                gateway.complete_audit_outcome(
                    agent,
                    reserved_id,
                    status=500,
                    ms=duration_ms,
                    exec_status="failure",
                    code="error",
                )
            else:
                gateway.audit(
                    agent,
                    tool_name,
                    "allowed",
                    tier=decision.tier,
                    code="error",
                    status=500,
                    ms=duration_ms,
                    arguments=args,
                    exec_status="failure",
                )
            return _gateway_result({"error": "Tool execution failed", "code": "dispatch_failed"}, True)
        bigas_usd = request_cost.take_bigas_cost_usd()
    gateway.count_usage(agent, decision.counters)
    spend = request_cost.usd_to_budget_units(bigas_usd, agent.get("budget_currency") or "SEK")
    gateway.record_monthly_call(agent, tool_name, spend=spend, bigas_usd=bigas_usd)
    duration_ms = int((_time.time() - started) * 1000)
    exec_status = "success" if status_code < 400 else "failure"
    if reserved_id:
        gateway.complete_audit_outcome(
            agent,
            reserved_id,
            status=status_code,
            ms=duration_ms,
            exec_status=exec_status,
            code="ok" if exec_status == "success" else "error",
        )
    else:
        gateway.audit(
            agent,
            tool_name,
            "allowed",
            tier=decision.tier,
            status=status_code,
            ms=duration_ms,
            arguments=args,
            exec_status=exec_status,
        )
    try:
        from bigas.gateway import receipts

        receipts.on_tool(
            agent,
            tool_name,
            decision="allowed",
            arguments=args,
            status_code=status_code,
            response_body=body,
        )
    except Exception:
        logger.exception("Run receipt allowed hook failed")
    result = {"content": [{"type": "text", "text": text}], "isError": status_code >= 400}
    if body is not None:
        result["structuredContent"] = body
    return result


def register_mcp_jsonrpc_routes(app: Flask, get_manifest_json):
    """
    Streamable HTTP MCP: POST handles JSON-RPC. GET returns 405 so clients do not
    open a long-lived SSE stream that would block gunicorn's worker.
    """

    @app.route("/mcp", methods=["GET", "POST", "OPTIONS"])
    def mcp_endpoint():
        from bigas.gateway import mcp_analytics

        if request.method == "OPTIONS":
            return app.make_default_options_response()
        if request.method == "GET":
            response = jsonify({"error": "Method Not Allowed. Use POST /mcp for JSON-RPC."})
            response.status_code = 405
            response.headers["Allow"] = "POST"
            return response

        from bigas.gateway import service as gateway
        from bigas.gateway.policy import ALLOW as GW_ALLOW

        err = reject_if_query_access_key()
        if err is not None:
            return err

        mode = app.config.get("BIGAS_ACCESS_MODE", "open")
        provided_key = provided_mcp_credential()
        agent = None
        if gateway.gateway_enabled():
            if gateway.is_agent_token(request.args.get("access_key")):
                return unauthorized_response(
                    {"error": "Send the agent token in the Authorization header, not the URL."}
                )
            agent = gateway.resolve_agent(provided_key)
            if agent is None:
                return unauthorized_response({"error": "Invalid or missing access key for /mcp"})
        elif mode == "restricted" and not is_valid_mcp_credential(provided_key):
            return unauthorized_response({"error": "Invalid or missing access key for /mcp"})

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(_jsonrpc_error(None, -32600, "Invalid Request: expected JSON object")), 400

        request_id = payload.get("id")
        method = payload.get("method")
        params = payload.get("params") or {}

        if method == "initialize":
            mcp_analytics.record_initialize(request, agent, provided_key, params)
            protocol_version = params.get("protocolVersion") or "2025-03-26"
            init_result = {
                "protocolVersion": protocol_version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "bigas-mcp", "version": "1.1"},
            }
            # Outside agents get a working agreement; owner credentials already
            # follow chat/Cursor rules and do not need the board playbook here.
            if agent is not None and agent.get("kind") != "owner":
                from bigas.gateway.working_agreement import MCP_SERVER_INSTRUCTIONS

                init_result["instructions"] = MCP_SERVER_INSTRUCTIONS
            return jsonify(_jsonrpc_result(request_id, init_result))

        # Cursor and other clients probe notification methods and discovery.
        # ACK quietly — do not record missing_capability noise in analytics.
        if isinstance(method, str) and method.startswith("notifications/"):
            if request_id is not None:
                return jsonify(_jsonrpc_result(request_id, {}))
            return "", 204

        if method == "server/discover":
            return jsonify(
                _jsonrpc_result(
                    request_id,
                    {
                        "servers": [],
                    },
                )
            )

        if method == "tools/list":
            manifest = get_manifest_json() or {}
            tools = []
            manifest_tools = list(manifest.get("tools", []))
            if agent is not None:
                from bigas.gateway.policy import tool_visible

                manifest_tools = [
                    t for t in manifest_tools if isinstance(t, dict) and tool_visible(agent, t.get("name") or "")
                ] + list(gateway.GATEWAY_TOOLS)
            for tool in manifest_tools:
                if not isinstance(tool, dict):
                    continue
                tools.append(
                    {
                        "name": tool.get("name"),
                        "description": tool.get("description", ""),
                        "inputSchema": tool.get("parameters")
                        or {"type": "object", "properties": {}},
                    }
                )
            return jsonify(_jsonrpc_result(request_id, {"tools": tools}))

        if method == "tools/call":
            import time as _mcp_time

            _tool_started = _mcp_time.perf_counter()
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}

            def _emit_mcp_tool(
                status: str,
                *,
                name=None,
                error_code=None,
                error_message=None,
            ) -> None:
                mcp_analytics.record_tool_call(
                    request=request,
                    agent=agent,
                    provided_key=provided_key,
                    tool_name=name if name is not None else (tool_name or ""),
                    arguments=arguments,
                    latency_ms=(_mcp_time.perf_counter() - _tool_started) * 1000,
                    status=status,
                    error_code=error_code,
                    error_message=error_message,
                )

            if not tool_name:
                _emit_mcp_tool("error", name="", error_code=-32602, error_message="Missing tool name")
                return jsonify(_jsonrpc_error(request_id, -32602, "Missing tool name in tools/call"))

            manifest = get_manifest_json() or {}
            manifest_tools = manifest.get("tools", [])

            if agent is not None and tool_name in gateway.GATEWAY_TOOL_NAMES:
                import time as _gw_time

                names = [t.get("name") for t in manifest_tools if isinstance(t, dict) and t.get("name")]
                if agent.get("kind") != "owner":
                    gw_decision = gateway.check(agent, tool_name, arguments=arguments)
                    if gw_decision.outcome != GW_ALLOW:
                        gateway.audit(
                            agent,
                            tool_name,
                            "denied",
                            tier=gw_decision.tier,
                            code=gw_decision.code,
                            arguments=arguments,
                            exec_status="aborted",
                        )
                        try:
                            from bigas.gateway import receipts

                            receipts.on_tool(
                                agent,
                                tool_name,
                                decision="denied",
                                arguments=arguments,
                                code=gw_decision.code,
                            )
                        except Exception:
                            logger.exception("Run receipt meta-tool deny hook failed")
                        _emit_mcp_tool(
                            "error",
                            error_code=-32603,
                            error_message=gw_decision.reason,
                        )
                        return jsonify(
                            _jsonrpc_result(
                                request_id,
                                _gateway_result({"error": gw_decision.reason, "code": gw_decision.code}, True),
                            )
                        )
                started = _gw_time.time()
                payload, is_error = gateway.handle_gateway_tool(agent, tool_name, arguments, names)
                if agent.get("kind") != "owner":
                    gateway.audit(
                        agent,
                        tool_name,
                        "allowed",
                        tier=gw_decision.tier,
                        code="error" if is_error else "ok",
                        ms=int((_gw_time.time() - started) * 1000),
                        arguments=arguments,
                        exec_status="failure" if is_error else "success",
                    )
                if not is_error and agent is not None and agent.get("kind") != "owner":
                    gateway.record_monthly_call(agent, tool_name)
                    try:
                        from bigas.gateway import receipts

                        receipts.on_tool(agent, tool_name, decision="allowed", arguments=arguments)
                    except Exception:
                        logger.exception("Run receipt gateway tool hook failed")
                if is_error:
                    err_code, err_message = _mcp_tool_error_details(payload)
                else:
                    err_code, err_message = None, None
                _emit_mcp_tool(
                    "error" if is_error else "success",
                    error_code=err_code,
                    error_message=err_message,
                )
                return jsonify(_jsonrpc_result(request_id, _gateway_result(payload, is_error)))

            selected = next((t for t in manifest_tools if isinstance(t, dict) and t.get("name") == tool_name), None)
            if not selected:
                _emit_mcp_tool(
                    "missing_capability",
                    error_code=-32601,
                    error_message=f"Tool not found: {tool_name}",
                )
                return jsonify(_jsonrpc_error(request_id, -32601, f"Tool not found: {tool_name}"))

            tool_path = selected.get("path")
            tool_method = (selected.get("method") or "POST").upper()
            if not tool_path:
                _emit_mcp_tool(
                    "error",
                    error_code=-32603,
                    error_message=f"Tool path missing for: {tool_name}",
                )
                return jsonify(_jsonrpc_error(request_id, -32603, f"Tool path missing for: {tool_name}"))

            if agent is not None and agent.get("kind") != "owner":
                gw_payload = _gateway_call(app, agent, selected, arguments)
                if gw_payload.get("isError"):
                    err_code, err_message = _mcp_tool_error_details(gw_payload)
                else:
                    err_code, err_message = None, None
                _emit_mcp_tool(
                    "error" if gw_payload.get("isError") else "success",
                    error_code=err_code,
                    error_message=err_message,
                )
                return jsonify(_jsonrpc_result(request_id, gw_payload))

            headers = {}
            if mode == "restricted" and provided_key:
                headers[app.config.get("BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key")] = provided_key
            owner_agent = gateway.resolve_agent(provided_key) if provided_key else None
            if owner_agent:
                from bigas.tickets.actors import ACTOR_HEADER, agent_actor_from_gateway

                headers[ACTOR_HEADER] = json.dumps(
                    agent_actor_from_gateway(owner_agent),
                    ensure_ascii=False,
                )

            from bigas.tickets.claims import bound_gateway_agent

            with bound_gateway_agent(owner_agent):
                with app.test_client() as client:
                    if tool_method == "GET":
                        tool_resp = client.open(tool_path, method="GET", headers=headers, query_string=arguments)
                    else:
                        tool_resp = client.open(tool_path, method=tool_method, headers=headers, json=arguments)

            response_text = tool_resp.get_data(as_text=True)
            response_json = None
            if tool_resp.is_json:
                response_json = tool_resp.get_json()
                from bigas.gateway.mcp_text import mcp_response_text

                response_text = mcp_response_text(
                    tool_name,
                    response_json,
                    fallback_json=tool_resp.get_data(as_text=True),
                )

            result = {
                "content": [{"type": "text", "text": response_text}],
                "isError": tool_resp.status_code >= 400,
            }
            if response_json is not None:
                result["structuredContent"] = response_json

            if agent is not None and agent.get("kind") == "owner" and not result["isError"]:
                gateway.record_monthly_call(agent, tool_name)

            _emit_mcp_tool(
                "error" if result["isError"] else "success",
                error_code=tool_resp.status_code if result["isError"] else None,
                error_message=response_text if result["isError"] else None,
            )
            return jsonify(_jsonrpc_result(request_id, result))

        mcp_analytics.record_tool_call(
            request=request,
            agent=agent,
            provided_key=provided_key,
            tool_name=str(method or ""),
            arguments=params if isinstance(params, dict) else {},
            latency_ms=0.0,
            status="missing_capability",
            error_code=-32601,
            error_message=f"Method not found: {method}",
        )
        return jsonify(_jsonrpc_error(request_id, -32601, f"Method not found: {method}")), 404

    @app.route("/.well-known/mcp.json", methods=["GET"])
    def well_known_mcp():
        """Expose the MCP server card at the standard well-known location."""
        return jsonify(_mcp_server_card(app))

if __name__ == '__main__':
    app = create_app()
    port = int(os.environ.get("PORT", 8080))
    app.run(debug=False, host='0.0.0.0', port=port) 