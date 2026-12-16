"""DevOps specialist MCP tool endpoints."""
from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, Optional, Tuple

from flask import Blueprint, jsonify, request

from bigas.resources.devops.service import (
    DevOpsError,
    check_deployment_risk,
    check_website_health,
    create_github_pr,
    fetch_github_action_logs,
    get_deployment_status,
    trigger_deployment,
)
from bigas.resources.devops.self_healing import (
    SelfHealingError,
    _run_self_healing_job,
    enqueue_self_healing,
    get_self_healing_job,
    parse_workflow_run_payload,
    self_healing_enabled,
    should_process_workflow_run,
    verify_github_signature,
    webhook_secret,
)
from bigas.resources.marketing.utils import sanitize_error_message, validate_request_data
from bigas.resources.product.jira_automation.service import (
    extract_webhook_secret_from_headers,
    verify_webhook_secret,
)

devops_bp = Blueprint("devops_bp", __name__, url_prefix="/mcp/tools")
logger = logging.getLogger(__name__)


def _gateway_outside_agent_id() -> str:
    """Outside-agent id, or the owner id when the gateway credential is an owner token.

    Policy allows owner credentials to call these tools. Rejecting them here
    turned a permitted call into HTTP 400.
    """
    from bigas.tickets.claims import current_gateway_agent, is_outside_gateway_agent

    agent = current_gateway_agent()
    kind = str(agent.get("kind") or "").strip().lower() if isinstance(agent, dict) else ""
    if not is_outside_gateway_agent(agent) and kind != "owner":
        raise DevOpsError(
            "prepare_deploy and related tools require an outside agent or owner gateway token."
        )
    aid = (agent.get("id") or "").strip() if isinstance(agent, dict) else ""
    if not aid:
        raise DevOpsError("Could not resolve gateway agent identity.")
    return aid


def _gateway_release_request() -> Tuple[Optional[Dict[str, Any]], Any]:
    """JSON object for the gateway release tools, or a 400 response."""
    data = request.get_json(silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return None, (jsonify({"error": "JSON body must be an object"}), 400)
    project_key = data.get("project_key")
    if not isinstance(project_key, str) or not project_key.strip():
        return None, (jsonify({"error": "project_key is required"}), 400)
    cleaned = dict(data)
    cleaned["project_key"] = project_key.strip()
    return cleaned, None


# Hotfix PRs ship full file contents (e.g. README ~100KB+). Keep marketing's
# 10KB default elsewhere; only this endpoint needs the larger ceiling.
CREATE_GITHUB_PR_MAX_CHARS = 1_000_000


@devops_bp.route("/check_deployment_risk", methods=["POST"])
def check_deployment_risk_endpoint():
    """
    Assess production deployment risk by comparing git refs for migration/config changes.

    Request JSON (all optional except one of repo or project_key when target is not in maps):
      {
        "repo": "owner/repo",
        "project_key": "ACME",
        "base_ref": "v1.2.0",
        "head_ref": "main",
        "github_token": "optional override"
      }
    """
    data = request.json or {}
    try:
        result = check_deployment_risk(
            repo=data.get("repo"),
            project_key=data.get("project_key"),
            base_ref=data.get("base_ref"),
            head_ref=data.get("head_ref"),
            github_token=data.get("github_token"),
        )
        return jsonify(result)
    except DevOpsError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.exception("check_deployment_risk failed")
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@devops_bp.route("/trigger_deployment", methods=["POST"])
def trigger_deployment_endpoint():
    """
    Trigger GitHub Actions deployment workflow(s) via workflow_dispatch.

    Request JSON:
      {
        "project_key": "ACME",
        "repo": "owner/repo",
        "workflows": ["deploy-backend.yml", "deploy-web.yml"],
        "ref": "main",
        "github_token": "optional override"
      }

    Unchanged backend/web/app surfaces are skipped automatically.
    """
    data = request.json or {}
    workflows = data.get("workflows")
    if isinstance(workflows, str):
        workflows = [w.strip() for w in workflows.split(",") if w.strip()]
    try:
        result = trigger_deployment(
            repo=data.get("repo"),
            project_key=data.get("project_key"),
            workflows=workflows,
            ref=data.get("ref"),
            github_token=data.get("github_token"),
        )
        return jsonify(result)
    except DevOpsError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.exception("trigger_deployment failed")
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@devops_bp.route("/prepare_deploy", methods=["POST"])
def prepare_deploy_endpoint():
    """
    Versioned prepare deploy: merge staging-x.y.z onto main, then risk-check.

    Outside agents (Operate on the project, Deploy / sites Write) or an owner gateway token.
    Request JSON:
      {"project_key": "ACME", "version": "0.12.0"}  # version optional (default board release)
    """
    from bigas.resources.devops.gateway_release import (
        GatewayReleaseError,
        gateway_prepare_deploy,
    )

    data, error_response = _gateway_release_request()
    if not isinstance(data, dict):
        return error_response
    project_key = data["project_key"]
    try:
        result = gateway_prepare_deploy(
            agent_id=_gateway_outside_agent_id(),
            project_key=project_key,
            version=data.get("version"),
        )
        return jsonify(result)
    except (DevOpsError, GatewayReleaseError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.exception("prepare_deploy failed")
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@devops_bp.route("/get_deploy_risk_report", methods=["POST"])
def get_deploy_risk_report_endpoint():
    """
    Read the production risk report for a prepared deploy (after prepare_deploy).

    Request JSON:
      {"project_key": "ACME", "release_pr_number": 99}  # PR number optional when unambiguous
    """
    from bigas.resources.devops.gateway_release import (
        GatewayReleaseError,
        gateway_get_deploy_risk_report,
    )

    data, error_response = _gateway_release_request()
    if not isinstance(data, dict):
        return error_response
    project_key = data["project_key"]
    pr_raw = data.get("release_pr_number")
    pr_number = None
    if pr_raw is not None and pr_raw != "":
        try:
            pr_number = int(pr_raw)
        except (TypeError, ValueError):
            return jsonify({"error": "release_pr_number must be an integer"}), 400
    try:
        result = gateway_get_deploy_risk_report(
            agent_id=_gateway_outside_agent_id(),
            project_key=project_key,
            release_pr_number=pr_number,
        )
        return jsonify(result)
    except (DevOpsError, GatewayReleaseError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.exception("get_deploy_risk_report failed")
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@devops_bp.route("/confirm_deploy", methods=["POST"])
def confirm_deploy_endpoint():
    """
    Deploy main to production for a prepared release (yes on prepare confirm).

    Request JSON:
      {"project_key": "ACME", "release_pr_number": 99}
    """
    from bigas.resources.devops.gateway_release import (
        GatewayReleaseError,
        gateway_confirm_deploy,
    )

    data, error_response = _gateway_release_request()
    if not isinstance(data, dict):
        return error_response
    project_key = data["project_key"]
    pr_raw = data.get("release_pr_number")
    pr_number = None
    if pr_raw is not None and pr_raw != "":
        try:
            pr_number = int(pr_raw)
        except (TypeError, ValueError):
            return jsonify({"error": "release_pr_number must be an integer"}), 400
    try:
        result = gateway_confirm_deploy(
            agent_id=_gateway_outside_agent_id(),
            project_key=project_key,
            release_pr_number=pr_number,
        )
        return jsonify(result)
    except (DevOpsError, GatewayReleaseError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.exception("confirm_deploy failed")
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@devops_bp.route("/cancel_deploy", methods=["POST"])
def cancel_deploy_endpoint():
    """
    Cancel a prepared deploy without shipping (no / close release PR).

    Request JSON:
      {"project_key": "ACME", "release_pr_number": 99, "version": "0.12.0", "reason": "optional note"}
    """
    from bigas.resources.devops.gateway_release import (
        GatewayReleaseError,
        gateway_cancel_deploy,
    )

    data, error_response = _gateway_release_request()
    if not isinstance(data, dict):
        return error_response
    project_key = data["project_key"]
    pr_raw = data.get("release_pr_number")
    pr_number = None
    if pr_raw is not None and pr_raw != "":
        try:
            pr_number = int(pr_raw)
        except (TypeError, ValueError):
            return jsonify({"error": "release_pr_number must be an integer"}), 400
    try:
        result = gateway_cancel_deploy(
            agent_id=_gateway_outside_agent_id(),
            project_key=project_key,
            release_pr_number=pr_number,
            reason=data.get("reason"),
            version=data.get("version"),
        )
        return jsonify(result)
    except (DevOpsError, GatewayReleaseError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.exception("cancel_deploy failed")
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@devops_bp.route("/get_deployment_status", methods=["POST"])
def get_deployment_status_endpoint():
    """
    Get status of a GitHub Actions workflow run.

    Request JSON:
      {"repo": "owner/repo", "run_id": 12345678}
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data, required_fields=["repo", "run_id"])
    if not is_valid:
        return jsonify({"error": error_msg}), 400
    try:
        run_id = int(data["run_id"])
    except (TypeError, ValueError):
        return jsonify({"error": "run_id must be a valid integer"}), 400
    try:
        result = get_deployment_status(
            repo=data["repo"],
            run_id=run_id,
            github_token=data.get("github_token"),
        )
        return jsonify(result)
    except DevOpsError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.exception("get_deployment_status failed")
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@devops_bp.route("/fetch_github_action_logs", methods=["POST"])
def fetch_github_action_logs_endpoint():
    """
    Download and parse logs from failed jobs on a GitHub Actions workflow run.

    Request JSON:
      {"repo": "owner/repo", "run_id": 12345678}
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data, required_fields=["repo", "run_id"])
    if not is_valid:
        return jsonify({"error": error_msg}), 400
    try:
        run_id = int(data["run_id"])
    except (TypeError, ValueError):
        return jsonify({"error": "run_id must be a valid integer"}), 400
    try:
        result = fetch_github_action_logs(
            repo=data["repo"],
            run_id=run_id,
            github_token=data.get("github_token"),
        )
        return jsonify(result)
    except DevOpsError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.exception("fetch_github_action_logs failed")
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@devops_bp.route("/create_github_pr", methods=["POST"])
def create_github_pr_endpoint():
    """
    Create a hotfix branch with file changes and open a pull request.

    Request JSON:
      {
        "repo": "owner/repo",
        "base_branch": "main",
        "new_branch_name": "bigas-hotfix/run-123",
        "title": "fix(ci): ...",
        "body": "Root cause ...",
        "files_to_change": {"path/to/file.py": "full new contents"}
      }
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(
        data,
        required_fields=["repo", "new_branch_name", "title", "files_to_change"],
        max_chars=CREATE_GITHUB_PR_MAX_CHARS,
    )
    if not is_valid:
        return jsonify({"error": error_msg}), 400
    files = data.get("files_to_change")
    if not isinstance(files, dict) or not files:
        return jsonify({"error": "files_to_change must be a non-empty object"}), 400
    try:
        result = create_github_pr(
            repo=data["repo"],
            base_branch=data.get("base_branch") or "main",
            new_branch_name=data["new_branch_name"],
            title=data["title"],
            body=data.get("body") or "",
            files_to_change={str(k): str(v) for k, v in files.items()},
            github_token=data.get("github_token"),
        )
        return jsonify(result)
    except DevOpsError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.exception("create_github_pr failed")
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@devops_bp.route("/github_workflow_run", methods=["POST"])
def github_workflow_run_webhook():
    """
    GitHub webhook for workflow_run events (self-healing CI/CD).

    Configure the repo webhook with content type application/json and
    subscribe to Workflow runs. Verifies X-Hub-Signature-256 when
    GITHUB_WEBHOOK_SECRET is set, or X-Bigas-Webhook-Secret otherwise.

    Completed runs also resume any matching chat deploy post-check so the
    spinner does not depend on the browser tab staying open.

    Self-healing only processes completed runs with conclusion failure.
    Ignores branches starting with bigas-hotfix/ to prevent infinite fix loops.
    """
    payload_bytes = request.get_data() or b""
    try:
        payload = request.get_json(force=True, silent=True) or {}
    except Exception:
        payload = {}

    secret = webhook_secret()
    if not secret:
        logger.error("github_workflow_run webhook rejected: GITHUB_WEBHOOK_SECRET not configured")
        return jsonify({"error": "webhook secret not configured"}), 503

    sig_ok = verify_github_signature(
        payload_bytes,
        request.headers.get("X-Hub-Signature-256"),
        secret,
    )
    header_secret = extract_webhook_secret_from_headers(request.headers)
    header_ok = verify_webhook_secret(header_secret, secret)
    if not sig_ok and not header_ok:
        return jsonify({"error": "unauthorized"}), 401

    event = (request.headers.get("X-GitHub-Event") or "").strip().lower()
    if event and event != "workflow_run":
        return jsonify({"ok": True, "ignored": True, "reason": f"event:{event}"}), 200

    try:
        from bigas.tickets.releases import maybe_close_board_release_from_workflow

        closed = maybe_close_board_release_from_workflow(
            payload if isinstance(payload, dict) else {}
        )
        if closed and not closed.get("already_released"):
            logger.info(
                "Closed board release after deploy: %s",
                (closed.get("release") or {}).get("name"),
            )
    except Exception:
        logger.exception("Board release close from workflow_run failed")

    postcheck: Dict[str, Any] = {}
    try:
        from bigas.resources.devops.pipeline import resume_deploy_postcheck_from_workflow

        postcheck = resume_deploy_postcheck_from_workflow(
            payload if isinstance(payload, dict) else {}
        )
    except Exception:
        logger.exception("Deploy post-check resume from workflow_run failed")

    should_run, reason = should_process_workflow_run(payload if isinstance(payload, dict) else {})
    if not should_run:
        resumed = int((postcheck or {}).get("resumed") or 0)
        return jsonify(
            {
                "ok": True,
                "ignored": resumed == 0,
                "reason": reason,
                "postcheck": postcheck or None,
            }
        ), 200

    if not self_healing_enabled():
        return jsonify({"ok": True, "ignored": True, "reason": "self_healing_disabled"}), 200

    try:
        context = parse_workflow_run_payload(payload)
    except (TypeError, ValueError) as e:
        return jsonify({"error": sanitize_error_message(str(e))}), 400

    sync = bool((payload or {}).get("sync", False))
    if sync:
        try:
            from bigas.resources.devops.self_healing import run_self_healing_fix

            result = run_self_healing_fix(
                repo=context["repo"],
                run_id=int(context["run_id"]),
                head_sha=context.get("head_sha") or "",
                head_branch=context.get("head_branch") or "main",
                workflow_name=context.get("workflow_name") or "workflow",
                html_url=context.get("html_url") or "",
                github_token=(payload or {}).get("github_token"),
            )
            return jsonify({"ok": True, **result}), 200
        except (DevOpsError, SelfHealingError) as e:
            return jsonify({"error": sanitize_error_message(str(e))}), 400
        except Exception as e:
            logger.exception("github_workflow_run sync failed")
            return jsonify({"error": sanitize_error_message(str(e))}), 500

    job_id = str(uuid.uuid4())
    enqueue_self_healing(context, job_id=job_id)
    return jsonify({
        "ok": True,
        "accepted": True,
        "job_id": job_id,
        **context,
        "warning": (
            "Async self-healing runs in a separate HTTP worker request (Cloud Run-safe). "
            "Poll self_healing_ci_job or set sync=true for inline processing."
        ),
    }), 202


@devops_bp.route("/self_healing_ci_worker", methods=["POST"])
def self_healing_ci_worker_endpoint():
    """
    Internal worker endpoint for async self-healing CI jobs.

    Dispatched via HTTP from enqueue_self_healing so Cloud Run allocates CPU
    for the full LLM + GitHub workflow instead of relying on background threads.
    """
    secret = webhook_secret()
    header_secret = extract_webhook_secret_from_headers(request.headers)
    if not secret or not verify_webhook_secret(header_secret, secret):
        return jsonify({"error": "unauthorized"}), 401

    data = request.json or {}
    job_id = (data.get("job_id") or "").strip()
    if not job_id:
        return jsonify({"error": "job_id is required"}), 400

    context = {
        key: data[key]
        for key in ("repo", "run_id", "head_sha", "head_branch", "workflow_name", "html_url", "github_token")
        if key in data
    }
    if not context.get("repo") or not context.get("run_id"):
        return jsonify({"error": "repo and run_id are required"}), 400

    _run_self_healing_job(job_id, context)
    job = get_self_healing_job(job_id) or {}
    status = job.get("status") or "unknown"
    if status == "error":
        return jsonify({"ok": False, "job_id": job_id, **job}), 500
    return jsonify({"ok": True, "job_id": job_id, **job}), 200


@devops_bp.route("/self_healing_ci_job", methods=["POST"])
def self_healing_ci_job_endpoint():
    """Poll status of an async self-healing CI job."""
    data = request.json or {}
    job_id = (data.get("job_id") or "").strip()
    if not job_id:
        return jsonify({"error": "job_id is required"}), 400
    job = get_self_healing_job(job_id)
    if not job:
        return jsonify({"error": "job not found"}), 404
    return jsonify(job)


@devops_bp.route("/check_website_health", methods=["POST"])
def check_website_health_endpoint():
    """
    Perform a post-deployment HTTP health check on a URL.

    Request JSON:
      {"url": "https://vcfieldassistant.com"}
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data, required_fields=["url"])
    if not is_valid:
        return jsonify({"error": error_msg}), 400
    try:
        result = check_website_health(data["url"])
        return jsonify(result)
    except DevOpsError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.exception("check_website_health failed")
        return jsonify({"error": sanitize_error_message(str(e))}), 500


def _trigger_deployment_description() -> str:
    """Describe deploy targets from the portfolio, not example repos."""
    from bigas.portfolio import deploy_repo_map, deploy_workflow_map, portfolio_key_phrase

    keys = portfolio_key_phrase()
    parts = [
        "Trigger GitHub Actions deployment workflow(s) via workflow_dispatch. "
        f"Always pass the project the user named ({keys}) — never a leftover pending project. "
        "Skips backend, web, or app workflows that have no file changes vs the current prod tag."
    ]
    workflows = deploy_workflow_map()
    multi = [key for key, names in workflows.items() if len(names) > 1]
    if multi:
        listed = ", ".join(f"{key} ({', '.join(workflows[key])})" for key in multi)
        parts.append(f"Projects with more than one workflow: {listed}.")
    repos = deploy_repo_map()
    if repos:
        listed = ", ".join(f"{key} dispatches on {repo}" for key, repo in repos.items())
        parts.append(
            "These projects dispatch on the mapped infra repo when portfolio deploy_repo "
            f"or BIGAS_DEPLOY_REPO_MAP is set: {listed}."
        )
    parts.append("eas-preview-ios.yml only queues an iOS preview build.")
    return " ".join(parts)


def get_manifest():
    """Return the DevOps tools manifest for the combined MCP manifest."""
    from bigas.portfolio import portfolio_key_phrase

    keys = portfolio_key_phrase()
    return {
        "name": "DevOps Tools",
        "description": (
            "Pre-flight deployment risk checks, GitHub Actions triggers, post-deploy health checks, "
            "CI log fetching, and self-healing hotfix PR creation."
        ),
        "tools": [
            {
                "name": "check_deployment_risk",
                "description": (
                    "Assess deployment risk before production: compares git refs and flags "
                    "database migrations, dependency changes, and deploy/infrastructure config."
                ),
                "path": "/mcp/tools/check_deployment_risk",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "repo": {
                            "type": "string",
                            "description": "Repository owner/repo (optional if project_key is mapped)",
                        },
                        "project_key": {
                            "type": "string",
                            "description": "Portfolio project key (" + keys + "). Resolves the repo from the portfolio or BIGAS_JIRA_PROJECT_REPO_MAP.",
                        },
                        "base_ref": {
                            "type": "string",
                            "description": "Base ref/tag to compare from (default: latest deploy-backend/web tags)",
                        },
                        "head_ref": {
                            "type": "string",
                            "description": "Head ref to deploy (default: default branch)",
                        },
                    },
                },
            },
            {
                "name": "prepare_deploy",
                "description": (
                    "Production-mode versioned prepare: open or reuse the release PR from "
                    "staging-x.y.z onto main, run review/merge, then risk-check before deploy. "
                    "Outside agents need Operate on the project and Deploy / sites on Write."
                ),
                "path": "/mcp/tools/prepare_deploy",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Portfolio project key (" + keys + "). Required.",
                        },
                        "version": {
                            "type": "string",
                            "description": "Release semver X.Y.Z (optional; default board release)",
                        },
                    },
                    "required": ["project_key"],
                },
            },
            {
                "name": "get_deploy_risk_report",
                "description": (
                    "Read the production risk report for the current prepared deploy "
                    "(after prepare_deploy reached await confirm). Operate + Deploy Write only."
                ),
                "path": "/mcp/tools/get_deploy_risk_report",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Portfolio project key (" + keys + "). Required.",
                        },
                        "release_pr_number": {
                            "type": "integer",
                            "description": "Release PR number when several prepares are open",
                        },
                    },
                    "required": ["project_key"],
                },
            },
            {
                "name": "confirm_deploy",
                "description": (
                    "Ship the prepared release: trigger production deploy for main after a "
                    "successful prepare_deploy risk check. Operate + Deploy Write only."
                ),
                "path": "/mcp/tools/confirm_deploy",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Portfolio project key (" + keys + "). Required.",
                        },
                        "release_pr_number": {
                            "type": "integer",
                            "description": "Release PR when several prepares are open",
                        },
                    },
                    "required": ["project_key"],
                },
            },
            {
                "name": "cancel_deploy",
                "description": (
                    "Abort a prepared deploy: clear the yes/no confirm or close an in-flight "
                    "release PR without deploying. Operate + Deploy Write only."
                ),
                "path": "/mcp/tools/cancel_deploy",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Portfolio project key (" + keys + "). Required.",
                        },
                        "release_pr_number": {
                            "type": "integer",
                            "description": "Release PR when several are open",
                        },
                        "version": {
                            "type": "string",
                            "description": (
                                "Release semver X.Y.Z when release_pr_number is omitted "
                                "(optional; default board release)"
                            ),
                        },
                        "reason": {
                            "type": "string",
                            "description": "Optional note posted when closing a release PR",
                        },
                    },
                    "required": ["project_key"],
                },
            },
            {
                "name": "trigger_deployment",
                "description": _trigger_deployment_description(),
                "path": "/mcp/tools/trigger_deployment",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Portfolio project key the user named (" + keys + "). Required.",
                        },
                        "repo": {
                            "type": "string",
                            "description": "Repository owner/repo (optional if project_key is mapped)",
                        },
                        "workflows": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Workflow filenames to trigger (default from BIGAS_DEPLOY_WORKFLOW_MAP)",
                        },
                        "ref": {
                            "type": "string",
                            "description": "Git ref/branch to deploy (default: default branch)",
                        },
                    },
                },
            },
            {
                "name": "get_deployment_status",
                "description": "Check status of a GitHub Actions workflow run by run ID.",
                "path": "/mcp/tools/get_deployment_status",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "repo": {
                            "type": "string",
                            "description": "Repository owner/repo (required)",
                        },
                        "run_id": {
                            "type": "integer",
                            "description": "GitHub Actions run ID (required)",
                        },
                    },
                    "required": ["repo", "run_id"],
                },
            },
            {
                "name": "check_website_health",
                "description": (
                    "Post-deployment HTTP health check: GET the URL and report status code and response time."
                ),
                "path": "/mcp/tools/check_website_health",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": "Site URL to check e.g. https://vcfieldassistant.com (required)",
                        },
                    },
                    "required": ["url"],
                },
            },
            {
                "name": "fetch_github_action_logs",
                "description": (
                    "Download and parse error logs from failed jobs on a GitHub Actions workflow run. "
                    "Uses the run logs zip when small enough, otherwise fetches per-job logs."
                ),
                "path": "/mcp/tools/fetch_github_action_logs",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "repo": {
                            "type": "string",
                            "description": "Repository owner/repo (required)",
                        },
                        "run_id": {
                            "type": "integer",
                            "description": "GitHub Actions run ID (required)",
                        },
                    },
                    "required": ["repo", "run_id"],
                },
            },
            {
                "name": "create_github_pr",
                "description": (
                    "Create a hotfix branch with updated file contents and open a pull request. "
                    "Branch name must start with bigas-hotfix/."
                ),
                "path": "/mcp/tools/create_github_pr",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "repo": {"type": "string", "description": "Repository owner/repo (required)"},
                        "base_branch": {
                            "type": "string",
                            "description": "Base branch for the PR (default: repo default branch)",
                        },
                        "new_branch_name": {
                            "type": "string",
                            "description": "New branch name; must start with bigas-hotfix/ (required)",
                        },
                        "title": {"type": "string", "description": "PR title (required)"},
                        "body": {"type": "string", "description": "PR description"},
                        "files_to_change": {
                            "type": "object",
                            "description": "Map of file path → full new file contents (required)",
                        },
                    },
                    "required": ["repo", "new_branch_name", "title", "files_to_change"],
                },
            },
            # github_workflow_run stays as an HTTP webhook route only — not listed
            # here so MCP agents do not call it and get unauthorized.
        ],
    }
