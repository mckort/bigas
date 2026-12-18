from flask import Blueprint, jsonify, request
import logging
import os
import threading
import uuid

from bigas.access import require_bigas_access_key
from bigas.heartbeats import scheduled_heartbeat
from bigas.discord_webhook import post_long_to_discord, post_to_discord as post_discord_message
from bigas.resources.marketing.utils import (
    request_flag,
    sanitize_error_message,
    validate_request_data,
)
from bigas.resources.product.create_jira_issue.service import (
    CreateJiraIssueError,
    CreateJiraIssueService,
)
from bigas.resources.product.update_ticket import (
    UpdateTicketError,
    UpdateTicketService,
)
from bigas.resources.product.comment_ticket import (
    CommentTicketError,
    CommentTicketService,
)
from bigas.resources.product.create_jira_issue.lookup import (
    LookupJiraError,
    LookupJiraService,
)
from bigas.resources.product.search_jira.service import (
    SearchJiraError,
    SearchJiraService,
)
from bigas.resources.product.create_release_notes.jira_client import normalize_project_keys
from bigas.tickets.constants import normalize_issue_type
from bigas.resources.product.create_release_notes.service import CreateReleaseNotesService, ReleaseNotesError
from bigas.resources.product.jira_automation.service import (
    JiraAutomationError,
    JiraAutomationService,
    extract_webhook_secret_from_headers,
    parse_automation_payload,
    verify_webhook_secret,
)
from bigas.resources.product.github_activity import fetch_github_activity
from bigas.resources.product.progress_updates.github_commits import GitHubCommitsError
from bigas.resources.product.progress_updates.service import ProgressUpdatesService, ProgressUpdatesError
from bigas.chat.activity import post_to_agent_thread
from bigas.resources.product.x_posts.service import (
    XPostsError,
    XPostsService,
    format_discord_message,
)
from bigas.resources.product.external_publish.service import (
    ExternalPublishError,
    ExternalPublishService,
)
from bigas.resources.product.external_publish.channels import (
    can_publish as external_can_publish,
    channel_status as external_channel_status,
    publish_channel as external_publish_channel,
)
from bigas.resources.product.x_posts.signing import verify_draft_token


def _project_keys_from_request(data: dict):
    """Accept project_keys (list/str) or project_key (str) from request body."""
    if data.get("project_keys") is not None:
        return normalize_project_keys(data.get("project_keys"))
    if data.get("project_key") is not None:
        return normalize_project_keys(data.get("project_key"))
    return None

product_bp = Blueprint(
    'product_bp', __name__,
    url_prefix='/mcp/tools'
)

logger = logging.getLogger(__name__)

_JIRA_AI_JOBS: dict = {}
_JIRA_AI_JOBS_LOCK = threading.Lock()


def _jira_webhook_disabled_response():
    """404 the Jira Automation webhook unless Jira credentials are configured."""
    from bigas.tickets.config import jira_configured, use_internal_board

    if jira_configured() and not use_internal_board():
        return None
    return jsonify(
        {
            "error": "Jira webhook disabled",
            "reason": "Internal board is the ticket source",
        }
    ), 404


def _post_to_discord(webhook_url: str, message: str) -> None:
    post_discord_message(webhook_url, message, chat_agent_id="product")


def _post_to_discord_in_chunks(webhook_url: str, message: str, *, chunk_size: int = 1900) -> None:
    """
    Post long content to Discord by splitting into multiple messages.
    Discord hard limit is 2000 chars; we keep a margin.
    """
    if not message:
        return
    post_long_to_discord(webhook_url, message, chunk_size=chunk_size, chat_agent_id="product")


@product_bp.route('/product_resource_placeholder', methods=['POST'])
def product_placeholder():
    """
    This is a placeholder for a future Product Management AI Resource.
    """
    return jsonify({
        "status": "placeholder",
        "message": "This endpoint is reserved for a future Product AI Resource.",
        "details": "Potential integrations: Jira, Asana, Figma, etc."
    })

@product_bp.route('/create_release_notes', methods=['POST'])
def create_release_notes():
    """
    Create release notes by querying Jira issues for a Fix Version.

    Request JSON:
      {
        "fix_version": "1.1.0",
        "jql_extra": "AND statusCategory = Done",
        "project_key": "ACME",
        "project_keys": ["ACME", "WAYW"]
      }
      (jql_extra / project_key(s) optional; default uses JIRA_PROJECT_KEY from env, supports "ACME,WAYW")
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data, required_fields=["fix_version"])
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    fix_version = data.get("fix_version")
    jql_extra = (data.get("jql_extra") or "").strip()
    project_keys = _project_keys_from_request(data)
    create_github_release_flag = request_flag(data, "create_github_release")
    mark_released = request_flag(data, "mark_released")
    github_repo = (data.get("github_repo") or "").strip() or None
    release_target_ref = (data.get("release_target_ref") or "").strip() or None
    try:
        service = CreateReleaseNotesService()
        result = service.create(
            fix_version=fix_version,
            jql_extra=jql_extra,
            project_keys=project_keys,
            create_github_release_flag=create_github_release_flag,
            mark_released=mark_released,
            github_repo=github_repo,
            release_target_ref=release_target_ref,
        )

        # Optional: post the release notes to the product Discord channel
        webhook_url = os.environ.get("DISCORD_WEBHOOK_URL_PRODUCT")
        if webhook_url:
            title = result.get("release_title") or f"Release {result.get('release_version', fix_version)}"
            sections = result.get("sections") or {}
            new_features = sections.get("features") or []
            improvements = sections.get("improvements") or []
            bug_fixes = sections.get("bug_fixes") or []

            lines = [f"# 🚀 {title}", ""]
            lines.append("**New features:**")
            lines.extend([f"- {x}" for x in new_features] or ["- (None)"])
            lines.append("")
            lines.append("**Improvements:**")
            lines.extend([f"- {x}" for x in improvements] or ["- (None)"])
            lines.append("")
            lines.append("**Bug Fixes:**")
            lines.extend([f"- {x}" for x in bug_fixes] or ["- (None)"])

            _post_to_discord_in_chunks(webhook_url, "\n".join(lines))

            # Add comms pack: social drafts + blog draft (as additional messages)
            social = result.get("social") or {}
            social_msg = "\n".join(
                [
                    "## 📣 Social drafts",
                    "",
                    f"**X:** {social.get('x','')}".strip(),
                    "",
                    f"**LinkedIn:** {social.get('linkedin','')}".strip(),
                    "",
                    f"**Facebook:** {social.get('facebook','')}".strip(),
                    "",
                    f"**Instagram:** {social.get('instagram','')}".strip(),
                ]
            ).strip()
            _post_to_discord_in_chunks(webhook_url, social_msg)

            blog = result.get("blog_markdown") or ""
            if blog:
                _post_to_discord_in_chunks(webhook_url, "## 📝 Proposed blog post\n\n" + blog)

        return jsonify(result)
    except ReleaseNotesError as e:
        # If it's our validation, treat as 400; otherwise 500.
        msg = str(e)
        status = 400 if any(
            s in msg.lower()
            for s in ["fix_version", "invalid", "missing required", "required"]
        ) else 500
        return jsonify({"error": sanitize_error_message(msg)}), status
    except Exception as e:
        logger.error("Error in create_release_notes", exc_info=True)
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@product_bp.route('/cherry_pick_hotfix', methods=['POST'])
def cherry_pick_hotfix():
    """
    Cherry-pick a merged staging PR for a Jira issue onto main.

    Request JSON:
      {
        "issue_key": "ACME-123",
        "repo": "acme/shop",
        "staging_branch": "staging",
        "production_branch": "main",
        "use_workflow": true
      }

    Chat: `@bigas hotfix ACME-123`
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(data, required_fields=["issue_key"])
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    from bigas.resources.product.hotfix.service import HotfixError, HotfixService

    try:
        service = HotfixService()
        result = service.cherry_pick_to_main(
            issue_key=str(data.get("issue_key") or ""),
            repo=(data.get("repo") or "").strip() or None,
            staging_branch=(data.get("staging_branch") or "").strip() or None,
            production_branch=(data.get("production_branch") or "").strip() or None,
            use_workflow=request_flag(data, "use_workflow", default=True),
        )
        webhook_url = os.environ.get("DISCORD_WEBHOOK_URL_CTO") or os.environ.get(
            "DISCORD_WEBHOOK_URL_PRODUCT"
        )
        if webhook_url and result.get("pr_url"):
            _post_to_discord(
                webhook_url,
                f"**Hotfix PR opened** `{result.get('issue_key')}`\n{result.get('pr_url')}",
            )
        return jsonify(result)
    except HotfixError as e:
        return jsonify({"error": sanitize_error_message(str(e))}), 400
    except Exception as e:
        logger.error("Error in cherry_pick_hotfix", exc_info=True)
        return jsonify({"error": sanitize_error_message(str(e))}), 500


def _optional_release_target_ref(data: dict):
    """Return (stripped ref or None, error response). A non-string value is a 400."""
    raw = data.get("target_ref")
    if raw is None:
        return None, None
    if not isinstance(raw, str):
        return None, (jsonify({"error": "target_ref must be a string"}), 400)
    return raw.strip() or None, None


@product_bp.route("/ship_project_release", methods=["POST"])
@require_bigas_access_key
def ship_project_release():
    """
    Create GitHub Release vX.Y.Z (if missing) and deploy that tag.

    Board close happens after a green versioned deploy — call
    mark_project_release_released if lookup_board_releases still lists the cut
    under needs_mark_released.

    Request JSON:
      { "project_key": "ACME", "fix_version": "0.12.0", "target_ref": "main", "deploy": true }
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(
        data, required_fields=["project_key", "fix_version"]
    )
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    from bigas.tickets.releases import ReleaseError, ship_release

    project_key = str(data.get("project_key") or "").strip().upper()
    fix_version = str(data.get("fix_version") or "").strip()
    target_ref, ref_error = _optional_release_target_ref(data)
    if ref_error:
        return ref_error
    deploy = request_flag(data, "deploy", default=True)
    try:
        result = ship_release(
            project_key,
            fix_version,
            target_ref=target_ref,
            deploy=deploy,
        )
        return jsonify({"ok": True, **result})
    except ReleaseError as e:
        return jsonify({"ok": False, "error": sanitize_error_message(str(e))}), 400
    except Exception as e:
        logger.error("Error in ship_project_release", exc_info=True)
        return jsonify({"ok": False, "error": sanitize_error_message(str(e))}), 500


@product_bp.route("/mark_project_release_released", methods=["POST"])
@require_bigas_access_key
def mark_project_release_released():
    """
    Close a board cut when prod already has it: create GitHub Release vX.Y.Z if
    missing, mark the board release released, carry forward open tickets.

    Use after a green deploy of main (or after ship_project_release post-check)
    when lookup_board_releases.needs_mark_released still lists the version.
    Deploy of main alone does not close a board cut.

    Request JSON:
      { "project_key": "ACME", "fix_version": "0.12.0", "target_ref": "main" }
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(
        data, required_fields=["project_key", "fix_version"]
    )
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    from bigas.tickets.releases import ReleaseError, mark_release_released

    project_key = str(data.get("project_key") or "").strip().upper()
    fix_version = str(data.get("fix_version") or "").strip()
    target_ref, ref_error = _optional_release_target_ref(data)
    if ref_error:
        return ref_error
    try:
        result = mark_release_released(
            project_key,
            fix_version,
            target_ref=target_ref,
        )
        return jsonify({"ok": True, **result})
    except ReleaseError as e:
        return jsonify({"ok": False, "error": sanitize_error_message(str(e))}), 400
    except Exception as e:
        logger.error("Error in mark_project_release_released", exc_info=True)
        return jsonify({"ok": False, "error": sanitize_error_message(str(e))}), 500


@product_bp.route('/progress_updates', methods=['POST'])
def progress_updates():
    """
    Generate a team progress update from issues moved to Done in the last N days
    (Jira or the internal board).
    Request JSON (optional):
      { "days": 7, "post_to_discord": true, "post_to_chat": true, "jql_extra": "...",
        "project_keys": ["ACME","WAYW"], "group_by": "label", "ignore_labels": ["customer-request"] }
    Default jql_extra is "AND statusCategory = Done". Specify the period with `days` (default 7).
    group_by=label groups by remaining ticket labels (Unlabeled bucket; customer-request ignored by default).
    When chat is enabled, the same message is posted to the Product Manager thread.
    """
    data = request.json or {}
    days = int(data.get("days", 7))
    if days < 1 or days > 365:
        return jsonify({"error": "days must be between 1 and 365"}), 400
    post_to_discord = bool(data.get("post_to_discord", True))
    post_to_chat = True if data.get("post_to_chat") is None else bool(data.get("post_to_chat"))
    # Default jql_extra for progress report: narrow to statusCategory = Done (can override via request).
    jql_extra = (data.get("jql_extra") or "AND statusCategory = Done").strip()
    project_keys = _project_keys_from_request(data)
    group_by = (data.get("group_by") or "project")
    ignore_labels = data.get("ignore_labels")
    if str(group_by).strip().lower() not in ("project", "label"):
        return jsonify({"error": "group_by must be 'project' or 'label'"}), 400

    try:
        service = ProgressUpdatesService()
        result = service.run(
            days=days,
            jql_extra=jql_extra,
            project_keys=project_keys,
            group_by=group_by,
            ignore_labels=ignore_labels,
        )

        message = result.get("message", "")
        if post_to_discord and message:
            webhook_url = os.environ.get("DISCORD_WEBHOOK_URL_PRODUCT")
            if webhook_url:
                _post_to_discord_in_chunks(webhook_url, message)
                result["posted_to_discord"] = True
            else:
                result["posted_to_discord"] = False
        else:
            result["posted_to_discord"] = False
        if post_to_chat and message:
            chat_msg = post_to_agent_thread(
                "product",
                message,
                metadata={"source": "progress_updates"},
            )
            result["posted_to_chat"] = bool(chat_msg)
            if chat_msg:
                result["chat_thread_id"] = chat_msg.get("thread_id")
        else:
            result["posted_to_chat"] = False

        return jsonify(result)
    except ProgressUpdatesError as e:
        logger.warning("Progress updates error: %s", e)
        return jsonify({"error": sanitize_error_message(str(e))}), 500
    except Exception as e:
        logger.error("Error in progress_updates", exc_info=True)
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@product_bp.route("/weekly_okr_pulse", methods=["POST"])
@scheduled_heartbeat("bigas-monday-okr-pulse")
def weekly_okr_pulse():
    """
    Mechanical Monday OKR pulse from the ticket store → Chief of Staff chat
    (and DISCORD_WEBHOOK_URL_CHIEF, falling back to product).

    Counts always include sample size. Pass `"include_comment": true` to append an
    optional LLM note underneath; it must not replace the numbers.

    Request JSON (all optional):
      { "days": 7, "post_to_discord": true, "post_to_chat": true,
        "include_comment": false, "propose_work": true, "user_id": "..." }
    """
    from bigas.okr.pulse import build_weekly_okr_pulse, publish_weekly_okr_pulse
    from bigas.okr.scoreboard import DEFAULT_LOOKBACK_DAYS

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        data = {}
    try:
        days = int(data.get("days") if data.get("days") is not None else DEFAULT_LOOKBACK_DAYS)
    except (TypeError, ValueError):
        return jsonify({"error": "days must be an integer between 1 and 365"}), 400
    if days < 1 or days > 365:
        return jsonify({"error": "days must be between 1 and 365"}), 400
    post_to_discord = True if data.get("post_to_discord") is None else bool(
        data.get("post_to_discord")
    )
    post_to_chat = True if data.get("post_to_chat") is None else bool(data.get("post_to_chat"))
    include_comment = (
        False if data.get("include_comment") is None else bool(data.get("include_comment"))
    )
    propose_work = True if data.get("propose_work") is None else bool(data.get("propose_work"))
    user_id = str(data.get("user_id") or "").strip() or None
    from bigas.okr.scheduled import _parse_card_cap, parse_project_keys

    project_keys = parse_project_keys(data)
    try:
        card_cap = _parse_card_cap(data) if propose_work else None
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    try:
        result = build_weekly_okr_pulse(
            user_id=user_id,
            lookback_days=days,
            include_comment=include_comment,
            propose_work=propose_work,
            card_cap=card_cap if propose_work else None,
            project_keys=project_keys,
        )
        posted = {"posted_to_discord": False, "posted_to_chat": False}
        if post_to_discord or post_to_chat:
            posted = publish_weekly_okr_pulse(
                result["message"],
                post_to_discord=post_to_discord,
                post_to_chat=post_to_chat,
            )
        result.update(posted)
        return jsonify(result)
    except Exception as e:
        logger.error("Error in weekly_okr_pulse", exc_info=True)
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@product_bp.route("/weekly_okr_plan", methods=["POST"])
@scheduled_heartbeat("bigas-monday-okr-plan")
def weekly_okr_plan():
    """
    Weekly OKR plan only: run the in-progress loop and open To Do cards (card cap).
    Does not post the mechanical Monday scoreboard — use weekly_okr_pulse for that.
    """
    from bigas.okr.pulse import publish_weekly_okr_pulse
    from bigas.okr.scheduled import (
        _parse_card_cap,
        _resolve_user_id,
        parse_project_keys,
        parse_scheduler_body,
        run_weekly_okr_plan_batch,
    )

    data = parse_scheduler_body(request.get_json(silent=True) or {})
    try:
        card_cap = _parse_card_cap(data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    project_keys = parse_project_keys(data)
    user_id = _resolve_user_id(data)
    post_to_discord = True if data.get("post_to_discord") is None else bool(data.get("post_to_discord"))
    post_to_chat = True if data.get("post_to_chat") is None else bool(data.get("post_to_chat"))

    try:
        result = run_weekly_okr_plan_batch(
            user_id=user_id,
            card_cap=card_cap,
            project_keys=project_keys,
        )
        if result.get("error"):
            return jsonify(result), 400
        opened = result.get("cards_opened") or 0
        lines = [
            f"**Weekly OKR plan** (card cap {card_cap})",
            f"Objectives processed: {result.get('objectives_processed', 0)}",
            f"New To Do cards opened: {opened}",
        ]
        for item in result.get("results") or []:
            key = item.get("issue_key") or ""
            if item.get("skipped"):
                lines.append(f"- {key}: skipped ({item.get('reason')})")
                continue
            if not item.get("ok", True) or item.get("error"):
                lines.append(f"- {key}: failed ({item.get('error')})")
                continue
            created = item.get("tasks_created") or []
            keys = ", ".join(
                c.get("key") for c in created
                if isinstance(c, dict) and c.get("key")
            )
            if keys:
                lines.append(f"- {key}: opened {keys}")
            elif key:
                lines.append(f"- {key}: no new cards")
        message = "\n".join(lines)
        result["message"] = message
        if post_to_discord or post_to_chat:
            result.update(
                publish_weekly_okr_pulse(
                    message,
                    post_to_discord=post_to_discord,
                    post_to_chat=post_to_chat,
                )
            )
        return jsonify(result)
    except Exception as e:
        logger.error("Error in weekly_okr_plan", exc_info=True)
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@product_bp.route("/monthly_okr_impact_review", methods=["POST"])
@scheduled_heartbeat("bigas-monthly-okr-impact-review")
def monthly_okr_impact_review():
    """Monthly OKR impact review: verdicts on Done cards after the observation window."""
    from bigas.okr.pulse import publish_weekly_okr_pulse
    from bigas.okr.scheduled import (
        _resolve_user_id,
        parse_project_keys,
        parse_scheduler_body,
        run_monthly_okr_impact_review_batch,
    )

    data = parse_scheduler_body(request.get_json(silent=True) or {})
    project_keys = parse_project_keys(data)
    user_id = _resolve_user_id(data)
    post_to_discord = True if data.get("post_to_discord") is None else bool(data.get("post_to_discord"))
    post_to_chat = True if data.get("post_to_chat") is None else bool(data.get("post_to_chat"))
    days_after_done = data.get("days_after_done")
    force = bool(data.get("force"))
    card_id = (data.get("card_id") or "").strip() or None

    try:
        result = run_monthly_okr_impact_review_batch(
            user_id=user_id,
            project_keys=project_keys,
            days_after_done=int(days_after_done) if days_after_done is not None else None,
            force=force,
            card_id=card_id,
        )
        if result.get("error"):
            return jsonify(result), 400
        lines = [
            "**Monthly OKR impact review**",
            f"Cards reviewed: {result.get('reviewed_count', 0)}",
        ]
        for item in result.get("verdicts") or []:
            key = item.get("card_key") or ""
            verdict = item.get("verdict") or "unclear"
            reason = (item.get("reason") or "").strip()
            if key:
                lines.append(f"- {key}: **{verdict}** — {reason[:160]}")
        message = "\n".join(lines)
        result["message"] = message
        if post_to_discord or post_to_chat:
            result.update(
                publish_weekly_okr_pulse(
                    message,
                    post_to_discord=post_to_discord,
                    post_to_chat=post_to_chat,
                )
            )
        return jsonify(result)
    except Exception as e:
        logger.error("Error in monthly_okr_impact_review", exc_info=True)
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@product_bp.route("/monthly_okr_research", methods=["POST"])
@scheduled_heartbeat("bigas-monthly-okr-research")
def monthly_okr_research():
    """Monthly OKR research for Objectives still in Research and describe (AI)."""
    from bigas.okr.scheduled import (
        _resolve_user_id,
        parse_project_keys,
        parse_scheduler_body,
        run_monthly_okr_research_batch,
    )

    data = parse_scheduler_body(request.get_json(silent=True) or {})
    project_keys = parse_project_keys(data)
    user_id = _resolve_user_id(data)

    try:
        result = run_monthly_okr_research_batch(
            user_id=user_id,
            project_keys=project_keys,
        )
        if result.get("error"):
            return jsonify(result), 400
        return jsonify(result)
    except Exception as e:
        logger.error("Error in monthly_okr_research", exc_info=True)
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@product_bp.route('/generate_weekly_x_post', methods=['POST'])
def generate_weekly_x_post():
    """
    Draft a weekly X post per configured account from the internal board,
    git activity, and Jira (when credentials exist). Store it and send an
    approval link to marketing Discord and the Product Manager chat thread.
    Publishing happens only after a human approves or skips each account.

    Request JSON (all optional):
      {
        "days": 7,
        "accounts": ["bigasmyaiteam"],
        "post_to_discord": true,
        "post_to_chat": true,
        "dry_run": false,
        "project_keys": ["BIG", "ACME"]
      }
    """
    data = request.json or {}
    try:
        days = int(data.get("days", 7))
    except (TypeError, ValueError):
        return jsonify({"error": "days must be an integer between 1 and 365"}), 400
    if days < 1 or days > 365:
        return jsonify({"error": "days must be between 1 and 365"}), 400
    post_to_discord = bool(data.get("post_to_discord", True))
    post_to_chat = True if data.get("post_to_chat") is None else bool(data.get("post_to_chat"))
    dry_run = bool(data.get("dry_run", False))
    accounts = data.get("accounts")
    if accounts is not None and not isinstance(accounts, list):
        return jsonify({"error": "accounts must be a list of X account names"}), 400
    tweets = data.get("tweets")
    if tweets is not None and not isinstance(tweets, list):
        return jsonify({"error": "tweets must be a list of strings"}), 400
    project_keys = _project_keys_from_request(data)

    try:
        service = XPostsService()
        result = service.generate(
            days=days,
            accounts=accounts,
            project_keys=project_keys,
            public_url=request.host_url,
            dry_run=dry_run,
            tweets=tweets,
        )
        message = format_discord_message(result)
        if post_to_discord:
            webhook_url = os.environ.get("DISCORD_WEBHOOK_URL_MARKETING")
            if webhook_url:
                _post_to_discord_in_chunks(webhook_url, message)
                result["posted_to_discord"] = True
            else:
                result["posted_to_discord"] = False
        else:
            result["posted_to_discord"] = False
        if post_to_chat:
            chat_msg = post_to_agent_thread(
                "product",
                message,
                metadata={"source": "generate_weekly_x_post"},
            )
            result["posted_to_chat"] = bool(chat_msg)
            if chat_msg:
                result["chat_thread_id"] = chat_msg.get("thread_id")
        else:
            result["posted_to_chat"] = False
        return jsonify(result)
    except XPostsError as e:
        msg = str(e)
        status = 400 if any(
            s in msg.lower()
            for s in ["days must", "not configured", "no x credentials", "signing"]
        ) else 500
        return jsonify({"error": sanitize_error_message(msg)}), status
    except Exception as e:
        logger.error("Error in generate_weekly_x_post", exc_info=True)
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@product_bp.route("/draft_external_publish", methods=["POST"])
@require_bigas_access_key
def draft_external_publish():
    """
    Draft external-channel copy (Dev.to / HN / X). Does not publish.

    Request JSON:
      {
        "issue_key": "BIG-46",          # optional — loads brief/research/plan
        "summary": "...",
        "brief": "...",
        "research": "...",
        "plan": "...",
        "channels": ["devto", "hn"],
        "create_approval": true,        # Discord Approve link when keys exist
        "post_to_discord": true
      }
    """
    data = request.json or {}
    issue_key = str(data.get("issue_key") or "").strip()
    summary = str(data.get("summary") or "").strip()
    brief = str(data.get("brief") or "").strip()
    research = str(data.get("research") or "").strip()
    plan = str(data.get("plan") or "").strip()
    channels = data.get("channels")
    if channels is not None and not isinstance(channels, list):
        return jsonify({"error": "channels must be a list of strings"}), 400
    create_approval = bool(data.get("create_approval", True))
    post_to_discord = bool(data.get("post_to_discord", True))

    if issue_key and not (summary and brief):
        try:
            from bigas.tickets.jira_adapter import TicketJiraAdapter
            from bigas.resources.product.create_release_notes.jira_client import (
                adf_to_plain_text,
            )
            from bigas.resources.product.jira_automation.description import (
                PLAN_HEADING,
                RESEARCH_HEADING,
                extract_brief,
                extract_section,
            )

            adapter = TicketJiraAdapter()
            issue = adapter.get_issue(
                issue_key, fields=["summary", "description", "labels"]
            )
            fields = issue.get("fields") or {}
            summary = summary or (fields.get("summary") or "").strip()
            description_plain = adf_to_plain_text(fields.get("description"))
            brief = brief or extract_brief(description_plain) or description_plain
            research = research or extract_section(description_plain, RESEARCH_HEADING)
            plan = plan or extract_section(description_plain, PLAN_HEADING)
        except Exception as e:
            return jsonify({"error": sanitize_error_message(str(e))}), 400

    if not (summary or brief or research or plan):
        return jsonify(
            {"error": "Provide issue_key or summary/brief/research/plan text"}
        ), 400

    try:
        service = ExternalPublishService()
        deliverable = service.draft_deliverable(
            issue_key=issue_key or "ADHOC",
            summary=summary or "External publish draft",
            brief=brief,
            research=research,
            plan=plan,
            comments_text="(none)",
            channels=channels,
        )
        result: dict = {
            "ok": True,
            "issue_key": issue_key or None,
            "deliverable": deliverable,
            "channel_status": external_channel_status(channels),
        }
        if create_approval:
            pending = service.create_pending_publish(
                issue_key=issue_key or "ADHOC",
                summary=summary or "External publish draft",
                deliverable=deliverable,
                channels=channels,
                public_url=request.host_url,
            )
            result["pending"] = {
                k: pending.get(k)
                for k in (
                    "draft_id",
                    "review_url",
                    "publishable_channels",
                    "manual_channels",
                    "warning",
                )
            }
            if post_to_discord:
                result["posted_to_discord"] = service.notify_discord(
                    issue_key=issue_key or "ADHOC",
                    summary=summary or "External publish draft",
                    deliverable_preview=deliverable,
                    pending=pending,
                )
        return jsonify(result)
    except ExternalPublishError as e:
        return jsonify({"error": sanitize_error_message(str(e))}), 400
    except Exception as e:
        logger.error("Error in draft_external_publish", exc_info=True)
        return jsonify({"error": sanitize_error_message(str(e))}), 500


@product_bp.route("/publish_external_channel", methods=["POST"])
@require_bigas_access_key
def publish_external_channel_tool():
    """
    Publish to an external channel. Requires credentials.

    Prefer Discord Approve links from draft_external_publish. Direct publish:
      { "channel": "devto", "title": "...", "body_markdown": "..." }
      { "channel": "x", "tweets": ["..."] }
    Or approve a pending draft (HMAC token from the review URL):
      { "draft_id": "...", "channel": "devto", "token": "..." }
    """
    data = request.json or {}
    draft_id = str(data.get("draft_id") or "").strip()
    channel = str(data.get("channel") or "").strip().lower()
    if not channel:
        return jsonify({"error": "channel is required"}), 400

    try:
        if draft_id:
            token = str(data.get("token") or request.args.get("token") or "").strip()
            if not verify_draft_token(draft_id, token):
                return jsonify({"error": "Invalid or missing approval token"}), 403
            result = ExternalPublishService().approve(draft_id, channel=channel)
            return jsonify(result)
        if not external_can_publish(channel):
            return jsonify(
                {
                    "error": (
                        f"Channel {channel} is not configured to publish "
                        "(missing keys), or is paste-only (hn)."
                    )
                }
            ), 400
        payload = dict(data)
        payload.pop("draft_id", None)
        payload.pop("channel", None)
        payload.pop("token", None)
        posted = external_publish_channel(channel, payload)
        return jsonify({"ok": True, "channel": channel, "posted": posted})
    except ExternalPublishError as e:
        return jsonify({"error": sanitize_error_message(str(e))}), 400
    except Exception as e:
        logger.error("Error in publish_external_channel", exc_info=True)
        return jsonify({"error": sanitize_error_message(str(e))}), 500


def _optional_label_list(data, field):
    """Return ``(labels, error)``. Absent or null is ``(None, None)``.

    A non-list value is an error so a string is not silently ignored.
    """
    if not isinstance(data, dict) or field not in data or data.get(field) is None:
        return None, None
    raw = data.get(field)
    if isinstance(raw, (list, tuple)):
        return list(raw), None
    return None, f"{field} must be a list"


def _ensure_outside_agent_write_response(issue_key: str):
    """Gate Outside Agent writes: 409 if another Implementer holds the claim; set Owner if empty."""
    from bigas.tickets.claims import (
        TicketClaimConflict,
        TicketClaimError,
        ensure_outside_agent_card_write,
    )

    try:
        ensure_outside_agent_card_write(issue_key)
    except TicketClaimConflict as exc:
        return (
            jsonify(
                {
                    "ok": False,
                    "error": sanitize_error_message(str(exc)),
                    "claimed_by": exc.claimed_by,
                    "claim_expires_at": exc.claim_expires_at,
                }
            ),
            409,
        )
    except TicketClaimError as exc:
        msg = str(exc)
        status = 404 if "not found" in msg.lower() else 400
        return jsonify({"ok": False, "error": sanitize_error_message(msg)}), status
    return None


# Back-compat name used by older tests / callers.
_ensure_outside_agent_claim_response = _ensure_outside_agent_write_response


def _update_ticket_error_response(exc: UpdateTicketError):
    """Map ``UpdateTicketError`` the same way ``update_ticket`` always has."""
    msg = str(exc)
    status = 400 if any(
        s in msg.lower()
        for s in [
            "required",
            "unknown column",
            "not found",
            "not accessible",
        ]
    ) else 500
    return jsonify({"ok": False, "error": sanitize_error_message(msg)}), status


def _outside_agent_owner_baseline(issue_key: str):
    """Owner before write gate, so a rejected update can undo a just-set Owner."""
    from bigas.tickets.claims import (
        current_gateway_agent,
        is_outside_gateway_agent,
        ticket_owner_is_empty,
    )
    from bigas.tickets.store import get_ticket_store

    agent = current_gateway_agent()
    if not is_outside_gateway_agent(agent):
        return None
    agent_id = str(agent.get("id") or "").strip().lower()
    key = (issue_key or "").strip().upper()
    ticket = get_ticket_store().get_ticket_by_key(key) if key else None
    raw_assignee = ticket.get("assignee") if isinstance(ticket, dict) else None
    assignee = dict(raw_assignee) if isinstance(raw_assignee, dict) else raw_assignee
    return {
        "key": key,
        "agent_id": agent_id,
        "owner_was_empty": ticket_owner_is_empty(ticket),
        "assignee": assignee,
    }


def _rollback_rejected_update_owner(baseline) -> None:
    """Clear Owner this request just set when ``update_ticket`` is rejected."""
    if not baseline or not baseline.get("owner_was_empty"):
        return
    key = str(baseline.get("key") or "")
    agent_id = str(baseline.get("agent_id") or "")
    if not key or not agent_id:
        return
    from bigas.tickets.store import get_ticket_store

    try:
        store = get_ticket_store()
        ticket = store.get_ticket_by_key(key)
        if not ticket:
            return
        current = ticket.get("assignee") if isinstance(ticket.get("assignee"), dict) else {}
        if str(current.get("id") or "").strip().lower() != agent_id:
            return
        previous = baseline.get("assignee")
        store.update_ticket(
            ticket["ticket_id"],
            assignee=previous if previous is not None else "",
        )
    except Exception:
        logger.warning("Could not roll back Owner touch on %s", key, exc_info=True)


@product_bp.route('/create_ticket', methods=['POST'])
@product_bp.route('/create_jira_issue', methods=['POST'])
@require_bigas_access_key
def create_ticket():
    """
    Create a ticket on the internal board (or Jira if that is the ticket source).

    Request JSON:
      {
        "project_key": "BIG",
        "summary": "Ticket title",
        "description": "Task description (markdown supported)",
        "issue_type": "Task",
        "marketing": false,
        "parent_epic_key": "BIG-10",
        "status": "Final Review"
      }

    Returns { "ok": true, "key": "BIG-42", "url": "https://..." } on success.
    Set marketing=true for marketing-related tickets (adds the Jira label "marketing").
    Optional parent_epic_key links the new Task/Bug/Feature/Improvement to a goal Epic (never creates Epics).
    Optional status sets the board column (aliases like "Final Review" work).
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(
        data,
        required_fields=["project_key", "summary", "description"],
    )
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    issue_type = normalize_issue_type(data.get("issue_type"))
    marketing = request_flag(data, "marketing", False)
    labels, label_error = _optional_label_list(data, "labels")
    if label_error:
        return jsonify({"ok": False, "error": label_error}), 400
    parent_epic_key = str(data.get("parent_epic_key") or "").strip() or None
    user_id = str(data.get("user_id") or "").strip() or None
    status = str(data.get("status") or "").strip() or None
    from bigas.tickets.actors import parse_assignee_input, request_creation_reporter
    from bigas.tickets.claims import outside_agent_assignee_if_needed

    # Owner is stored as assignee; accept ``owner`` as the preferred MCP alias.
    if "owner" in data:
        assignee = parse_assignee_input(data.get("owner"))
    elif "assignee" in data:
        assignee = parse_assignee_input(data.get("assignee"))
    else:
        assignee = outside_agent_assignee_if_needed(None)
    reporter = request_creation_reporter(data.get("reporter"))

    try:
        service = CreateJiraIssueService()
        result = service.create(
            project_key=data.get("project_key"),
            summary=data.get("summary"),
            description=data.get("description"),
            issue_type=issue_type,
            marketing=marketing,
            labels=labels,
            parent_epic_key=parent_epic_key,
            user_id=user_id,
            status=status,
            assignee=assignee,
            reporter=reporter,
        )
        return jsonify(result)
    except CreateJiraIssueError as e:
        msg = str(e)
        status = 400 if any(
            s in msg.lower()
            for s in [
                "required",
                "must be one of",
                "not found",
                "not accessible",
                "unknown column",
            ]
        ) else 500
        return jsonify({"ok": False, "error": sanitize_error_message(msg)}), status
    except Exception as e:
        logger.error("Error in create_ticket", exc_info=True)
        return jsonify({"ok": False, "error": sanitize_error_message(str(e))}), 500


@product_bp.route('/update_ticket', methods=['POST'])
@require_bigas_access_key
def update_ticket():
    """
    Update an existing ticket's board column, description, owner (assignee), Up next flag, and/or labels.

    Request JSON:
      {
        "issue_key": "ACME-48",
        "status": "Final Review",
        "description": "Updated markdown body",
        "up_next": true,
        "labels": ["fas-1"],
        "add_labels": ["backend"],
        "remove_labels": ["wontfix"]
      }

    At least one of status, description, owner, assignee, up_next, labels, add_labels,
    or remove_labels is required. ``labels`` replaces the full list.
    ``add_labels`` and ``remove_labels`` change it. Non-list label values
    are rejected. The response includes the current status and description
    for both the internal board and Jira, including fields this call left unchanged.
    """
    data = request.json or {}
    is_valid, error_msg = validate_request_data(
        data,
        required_fields=["issue_key"],
        max_chars=100_000,
    )
    if not is_valid:
        return jsonify({"error": error_msg}), 400

    status_raw = data.get("status")
    description = data.get("description") if "description" in data else None
    from bigas.tickets.actors import parse_assignee_input

    assignee_set = "assignee" in data or "owner" in data
    if "owner" in data:
        assignee = parse_assignee_input(data.get("owner"))
    elif "assignee" in data:
        assignee = parse_assignee_input(data.get("assignee"))
    else:
        assignee = None
    up_next_set = "up_next" in data
    up_next = request_flag(data, "up_next", False) if up_next_set else None
    labels_set = any(k in data for k in ("labels", "add_labels", "remove_labels"))
    labels, labels_error = _optional_label_list(data, "labels")
    add_labels, add_error = _optional_label_list(data, "add_labels")
    remove_labels, remove_error = _optional_label_list(data, "remove_labels")
    label_error = labels_error or add_error or remove_error
    if label_error:
        return jsonify({"ok": False, "error": label_error}), 400

    issue_key = str(data.get("issue_key") or "")
    try:
        UpdateTicketService().validate(
            issue_key=issue_key,
            status=None if status_raw is None else str(status_raw),
            description=None if description is None else str(description),
            assignee_set=assignee_set,
            up_next_set=up_next_set,
            labels_set=labels_set,
        )
    except UpdateTicketError as e:
        return _update_ticket_error_response(e)

    owner_baseline = _outside_agent_owner_baseline(issue_key)
    write_error = _ensure_outside_agent_write_response(issue_key)
    if write_error is not None:
        return write_error

    try:
        result = UpdateTicketService().update(
            issue_key=issue_key,
            status=None if status_raw is None else str(status_raw),
            description=None if description is None else str(description),
            assignee=assignee,
            assignee_set=assignee_set,
            up_next=up_next,
            up_next_set=up_next_set,
            labels=labels,
            add_labels=add_labels,
            remove_labels=remove_labels,
            labels_set=labels_set,
            user_id=str(data.get("user_id") or "").strip() or None,
        )
        return jsonify(result)
    except UpdateTicketError as e:
        _rollback_rejected_update_owner(owner_baseline)
        return _update_ticket_error_response(e)
    except Exception as e:
        _rollback_rejected_update_owner(owner_baseline)
        logger.error("Error in update_ticket", exc_info=True)
        return jsonify({"ok": False, "error": sanitize_error_message(str(e))}), 500


@product_bp.route("/comment_ticket", methods=["POST"])
@require_bigas_access_key
def comment_ticket():
    """Add a comment on an internal-board or Jira ticket."""
    data = request.json if isinstance(request.json, dict) else {}
    is_valid, error_msg = validate_request_data(
        data,
        max_chars=100_000,
    )
    if not is_valid:
        return jsonify({"ok": False, "error": error_msg}), 400
    issue_key = str(data.get("issue_key") or data.get("key") or "").strip()
    comment = str(data.get("comment") or data.get("body") or "").strip()
    if not issue_key:
        return jsonify({"ok": False, "error": "issue_key is required"}), 400
    if not comment:
        return jsonify({"ok": False, "error": "comment is required"}), 400
    write_error = _ensure_outside_agent_write_response(issue_key)
    if write_error is not None:
        return write_error
    from bigas.tickets.actors import actor_display, request_creation_reporter

    reporter = request_creation_reporter(data.get("author"))
    try:
        result = CommentTicketService().comment(
            issue_key=issue_key,
            comment=comment,
            author_name=actor_display(reporter),
            author_id=str(reporter.get("id") or "").strip() or None,
        )
        return jsonify(result)
    except CommentTicketError as exc:
        msg = str(exc)
        status = 404 if "not found" in msg.lower() else 400
        return jsonify({"ok": False, "error": sanitize_error_message(msg)}), status
    except Exception as e:
        logger.error("Error in comment_ticket", exc_info=True)
        return jsonify({"ok": False, "error": sanitize_error_message(str(e))}), 500


@product_bp.route('/lookup_ticket', methods=['POST'])
@product_bp.route('/lookup_jira', methods=['POST'])
@require_bigas_access_key
def lookup_ticket():
    """
    Look up one or more tickets (including parent Epic) and/or open Epics.

    Request JSON:
      {
        "issue_key": "BIG-15 to BIG-18",
        "issue_keys": ["SHOP-3", "SHOP-4"],
        "project_key": "SHOP"
      }

    At least one of issue_key / issue_keys or project_key is required.
    issue_key accepts a browse URL, comma-separated keys, or a range.
    """
    data = request.json or {}
    issue_key = (
        str(data.get("issue_key") or data.get("issue") or data.get("key") or "").strip()
        or None
    )
    issue_keys = data.get("issue_keys")
    project_key = str(data.get("project_key") or "").strip() or None
    include_description = data.get("include_description")
    include_comments = data.get("include_comments")
    raw_max_comments = data.get("max_comments", 5)
    if raw_max_comments is None or raw_max_comments == "":
        max_comments = 5
    elif isinstance(raw_max_comments, bool):
        return jsonify({"ok": False, "error": "max_comments must be an integer"}), 400
    else:
        try:
            max_comments = int(raw_max_comments)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "max_comments must be an integer"}), 400
    try:
        result = LookupJiraService().lookup(
            issue_key=issue_key,
            issue_keys=issue_keys,
            project_key=project_key,
            include_description=include_description,
            include_comments=include_comments,
            max_comments=max_comments,
        )
        return jsonify(result)
    except LookupJiraError as e:
        msg = str(e)
        status = 400 if any(
            s in msg.lower()
            for s in [
                "required",
                "not found",
                "not accessible",
            ]
        ) else 500
        return jsonify({"ok": False, "error": sanitize_error_message(msg)}), status
    except Exception as e:
        logger.error("Error in lookup_ticket", exc_info=True)
        return jsonify({"ok": False, "error": sanitize_error_message(str(e))}), 500


@product_bp.route('/lookup_board_releases', methods=['POST'])
@require_bigas_access_key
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


@product_bp.route('/fetch_github_activity', methods=['POST'])
@require_bigas_access_key
def fetch_github_activity_endpoint():
    """
    Read-only GitHub commits and merged PRs since a date. Never posts to Discord/chat.

    Request JSON:
      { "project_key": "ACME", "since": "2026-08-17", "include_prs": true }
      or { "repo": "acme/shop", "days": 14 }
    """
    data = request.json or {}
    project_key = str(data.get("project_key") or "").strip() or None
    repo = str(data.get("repo") or "").strip() or None
    since = str(data.get("since") or "").strip() or None
    include_prs = True if data.get("include_prs") is None else bool(data.get("include_prs"))
    days = data.get("days")
    try:
        result = fetch_github_activity(
            project_key=project_key,
            repo=repo,
            since=since,
            days=days,
            include_prs=include_prs,
        )
        return jsonify(result)
    except GitHubCommitsError as e:
        msg = str(e)
        status = 400 if any(
            s in msg.lower()
            for s in ["required", "invalid", "days must", "mapped"]
        ) else 500
        return jsonify({"ok": False, "error": sanitize_error_message(msg)}), status
    except Exception as e:
        logger.error("Error in fetch_github_activity", exc_info=True)
        return jsonify({"ok": False, "error": sanitize_error_message(str(e))}), 500


@product_bp.route('/run_up_next', methods=['POST'])
@require_bigas_access_key
def run_up_next_endpoint():
    """
    Start the Up next queue for a project board.

    Request JSON:
      { "project_key": "BIG", "dry_run": false, "parallel_cap": 3 }

    Marks are set on the board (Up next checkbox). This moves eligible To Do
    cards into Research and describe (AI) and retries auto-advance at
    Description/Design approval when safe. parallel_cap is clamped to 10.
    Prefer this over manually walking columns when the user says "big go",
    "big up next", or similar.
    """
    data = request.json if isinstance(request.json, dict) else {}
    project_key = str(data.get("project_key") or "").strip().upper()
    if not project_key:
        return jsonify({"ok": False, "error": "project_key is required"}), 400
    dry_run = request_flag(data, "dry_run", False)
    parallel_cap = data.get("parallel_cap", 3)
    try:
        cap = int(parallel_cap)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "parallel_cap must be an integer"}), 400
    try:
        from bigas.tickets.up_next import MAX_PARALLEL_CAP, run_up_next

        result = run_up_next(
            project_key=project_key,
            dry_run=dry_run,
            parallel_cap=max(1, min(cap, MAX_PARALLEL_CAP)),
        )
        return jsonify(result)
    except ValueError as e:
        return jsonify({"ok": False, "error": sanitize_error_message(str(e))}), 400
    except Exception as e:
        logger.error("Error in run_up_next", exc_info=True)
        return jsonify({"ok": False, "error": sanitize_error_message(str(e))}), 500


@product_bp.route('/search_tickets', methods=['POST'])
@product_bp.route('/search_jira', methods=['POST'])
@require_bigas_access_key
def search_tickets():
    """
    Search the board (or Jira) with JQL (read-only, scoped to the portfolio).

    Request JSON:
      { "jql": "type = Bug AND text ~ \\"Stripe\\"", "max_results": 25 }
    """
    data = request.json if isinstance(request.json, dict) else {}
    jql = str(data.get("jql") or data.get("query") or "").strip()
    max_results = data.get("max_results", data.get("maxResults", 25))
    project_key = data.get("project_key")
    assignee = data.get("assignee")
    reporter = data.get("reporter")
    unclaimed_only = request_flag(data, "unclaimed_only", False)
    try:
        result = SearchJiraService().search(
            jql=jql,
            project_key=str(project_key).strip() if project_key is not None else None,
            max_results=max_results,
            assignee=str(assignee).strip() if assignee is not None else None,
            reporter=str(reporter).strip() if reporter is not None else None,
            unclaimed_only=unclaimed_only,
        )
        return jsonify(result)
    except SearchJiraError as e:
        msg = str(e)
        status = 400 if any(
            s in msg.lower()
            for s in [
                "required",
                "outside the portfolio",
                "not configured",
                "requires jira cloud",
            ]
        ) else 500
        return jsonify({"ok": False, "error": sanitize_error_message(msg)}), status
    except Exception as e:
        logger.error("Error in search_tickets", exc_info=True)
        return jsonify({"ok": False, "error": sanitize_error_message(str(e))}), 500


def _claim_ticket_response(data: dict, *, action: str = "claim"):
    from bigas.tickets.claims import (
        TicketClaimConflict,
        TicketClaimError,
        TicketClaimService,
        default_claim_ttl_seconds,
        resolve_claim_actor,
    )
    from bigas.tickets.service import ticket_to_api

    issue_key = str(data.get("issue_key") or data.get("key") or "").strip()
    if not issue_key:
        return jsonify({"ok": False, "error": "issue_key is required"}), 400
    ttl_raw = data.get("ttl_seconds") if action == "claim" else data.get("extend_by_seconds")
    try:
        ttl = int(ttl_raw) if ttl_raw is not None else default_claim_ttl_seconds()
    except (TypeError, ValueError):
        ttl = default_claim_ttl_seconds()
    service = TicketClaimService()
    try:
        claimer_id = str(data.get("claimer_id") or "").strip()
        if claimer_id:
            assignee = None
            actor_id = claimer_id.lower()
        else:
            actor_id, assignee = resolve_claim_actor(
                explicit=data.get("assignee"),
                fallback_id=str(data.get("agent_id") or ""),
            )
        if action == "release":
            ticket = service.release(
                issue_key,
                caller_id=actor_id,
                force=bool(data.get("force")),
            )
        elif action == "heartbeat":
            ticket = service.heartbeat(
                issue_key,
                caller_id=actor_id,
                extend_by_seconds=ttl,
            )
        else:
            ticket = service.claim(
                issue_key,
                claimer_id=actor_id,
                assignee=assignee,
                ttl_seconds=ttl,
            )
        return jsonify({"ok": True, "ticket": ticket_to_api(ticket)})
    except TicketClaimConflict as exc:
        return (
            jsonify(
                {
                    "ok": False,
                    "error": sanitize_error_message(str(exc)),
                    "claimed_by": exc.claimed_by,
                    "claim_expires_at": exc.claim_expires_at,
                }
            ),
            409,
        )
    except TicketClaimError as exc:
        msg = str(exc)
        status = 404 if "not found" in msg.lower() else 400
        return jsonify({"ok": False, "error": sanitize_error_message(msg)}), status


@product_bp.route("/claim_ticket", methods=["POST"])
@require_bigas_access_key
def claim_ticket():
    """Atomically claim a board card for exclusive agent work."""
    data = request.json if isinstance(request.json, dict) else {}
    return _claim_ticket_response(data)


@product_bp.route("/release_ticket", methods=["POST"])
@require_bigas_access_key
def release_ticket_mcp():
    data = request.json if isinstance(request.json, dict) else {}
    return _claim_ticket_response(data, action="release")


@product_bp.route("/heartbeat_ticket", methods=["POST"])
@require_bigas_access_key
def heartbeat_ticket():
    data = request.json if isinstance(request.json, dict) else {}
    return _claim_ticket_response(data, action="heartbeat")


def _run_jira_automation_job(job_id: str, parsed: dict) -> None:
    with _JIRA_AI_JOBS_LOCK:
        _JIRA_AI_JOBS[job_id] = {"status": "running", **parsed}
    try:
        service = JiraAutomationService()
        result = service.handle_event(
            issue_key=parsed["issue_key"],
            to_status=parsed["to_status"],
            from_status=parsed.get("from_status") or "",
            project_key=parsed.get("project_key") or "",
            idempotency_key=parsed.get("idempotency_key") or "",
            sync=False,
        )
        with _JIRA_AI_JOBS_LOCK:
            _JIRA_AI_JOBS[job_id] = {"status": "done", "result": result}
    except Exception as e:
        logger.error("jira_status_automation job %s failed", job_id, exc_info=True)
        with _JIRA_AI_JOBS_LOCK:
            _JIRA_AI_JOBS[job_id] = {
                "status": "error",
                "error": sanitize_error_message(str(e)),
            }


@product_bp.route('/jira_status_automation', methods=['POST'])
def jira_status_automation():
    """
    Jira Automation webhook: when an issue enters an AI column, run the matching handler.

    Auth: header X-Bigas-Webhook-Secret (or Authorization: Bearer <secret>)
          must match JIRA_AUTOMATION_WEBHOOK_SECRET.
          Body webhook_secret is only accepted when
          BIGAS_JIRA_ALLOW_BODY_WEBHOOK_SECRET=1 (local curl).

    Body (flexible):
      {
        "issue_key": "ACME-1",
        "to_status": "Research and describe (AI)",
        "from_status": "To Do",
        "idempotency_key": "optional-unique-id",
        "sync": true
      }
    Or Jira-shaped: { "issue": { "key": "ACME-1", "fields": { "status": { "name": "..." } } } }

    Prefer "sync": true on Cloud Run (background threads are best-effort).
    Without sync, response is 202 + job_id; poll jira_status_automation_job.

    Disabled (404) when Jira is not configured — internal board drags use
    the authenticated loopback worker instead.
    """
    disabled = _jira_webhook_disabled_response()
    if disabled:
        return disabled

    data = request.json or {}
    try:
        service_cfg = JiraAutomationService().config
    except Exception as e:
        logger.error("jira_status_automation config error", exc_info=True)
        return jsonify({"error": sanitize_error_message(str(e))}), 500

    provided = extract_webhook_secret_from_headers(request.headers)
    allow_body_secret = (
        os.environ.get("BIGAS_JIRA_ALLOW_BODY_WEBHOOK_SECRET", "").strip().lower()
        in ("1", "true", "yes")
    )
    if not provided and allow_body_secret:
        provided = str(data.get("webhook_secret") or "").strip()

    if not verify_webhook_secret(provided, service_cfg.webhook_secret):
        return jsonify({"error": "unauthorized"}), 401

    parsed = parse_automation_payload(data)
    if not parsed.get("issue_key") or not parsed.get("to_status"):
        return jsonify({
            "error": "issue_key and to_status are required",
            "hint": "Send issue_key + to_status, or issue.key + issue.fields.status.name",
        }), 400

    # Default sync=true for Cloud Run reliability; Automation can set sync=false
    # if it needs a fast 202 ack (background work requires CPU-always / min instances).
    sync = bool(data.get("sync", True))
    if sync:
        try:
            result = JiraAutomationService().handle_event(
                issue_key=parsed["issue_key"],
                to_status=parsed["to_status"],
                from_status=parsed.get("from_status") or "",
                project_key=parsed.get("project_key") or "",
                idempotency_key=parsed.get("idempotency_key") or "",
                sync=True,
            )
            status = 200 if result.get("ok", True) else 500
            return jsonify(result), status
        except JiraAutomationError as e:
            return jsonify({"error": sanitize_error_message(str(e))}), 400
        except Exception as e:
            logger.error("jira_status_automation sync failed", exc_info=True)
            return jsonify({"error": sanitize_error_message(str(e))}), 500

    job_id = str(uuid.uuid4())
    with _JIRA_AI_JOBS_LOCK:
        _JIRA_AI_JOBS[job_id] = {"status": "queued", **parsed}
    t = threading.Thread(
        target=_run_jira_automation_job,
        args=(job_id, parsed),
        daemon=True,
        name=f"jira-ai-{job_id[:8]}",
    )
    t.start()
    return jsonify({
        "ok": True,
        "accepted": True,
        "job_id": job_id,
        "issue_key": parsed["issue_key"],
        "to_status": parsed["to_status"],
        "warning": (
            "async jobs are process-local and best-effort on Cloud Run; "
            "prefer sync=true unless CPU-always-allocated + min instances are set"
        ),
    }), 202


@product_bp.route('/jira_status_automation_job', methods=['POST'])
def jira_status_automation_job():
    """
    Poll a background jira_status_automation job: { "job_id": "..." }.
    Requires the same X-Bigas-Webhook-Secret as the webhook endpoint.
    Disabled (404) when Jira is not configured.
    """
    disabled = _jira_webhook_disabled_response()
    if disabled:
        return disabled

    data = request.json or {}
    try:
        service_cfg = JiraAutomationService().config
    except Exception as e:
        logger.error("jira_status_automation_job config error", exc_info=True)
        return jsonify({"error": sanitize_error_message(str(e))}), 500

    provided = extract_webhook_secret_from_headers(request.headers)
    allow_body_secret = (
        os.environ.get("BIGAS_JIRA_ALLOW_BODY_WEBHOOK_SECRET", "").strip().lower()
        in ("1", "true", "yes")
    )
    if not provided and allow_body_secret:
        provided = str(data.get("webhook_secret") or "").strip()
    if not verify_webhook_secret(provided, service_cfg.webhook_secret):
        return jsonify({"error": "unauthorized"}), 401

    job_id = str(data.get("job_id") or "").strip()
    if not job_id:
        return jsonify({"error": "job_id is required"}), 400
    with _JIRA_AI_JOBS_LOCK:
        job = _JIRA_AI_JOBS.get(job_id)
    if not job:
        return jsonify({"error": "job not found"}), 404
    return jsonify({"job_id": job_id, **job})


def get_manifest():
    """Returns the manifest for the product tools."""
    from bigas.chat.jira_formatting import lookup_board_releases_tool_description
    from bigas.portfolio import portfolio_key_phrase, versioned_release_subject

    keys = portfolio_key_phrase()
    release_subject = versioned_release_subject()
    manifest = {
        "name": "Product Tools",
        "description": "Tools for product management.",
        "tools": [
            {
                "name": "product_resource_placeholder",
                "description": "Placeholder for a future Product Management AI Resource.",
                "path": "/mcp/tools/product_resource_placeholder",
                "method": "POST"
            },
            {
                "name": "create_release_notes",
                "description": "Query the internal board (or Jira) by Fix Version and generate multi-channel release notes. Includes Done and Final approval. Optionally create a semver GitHub Release (vX.Y.Z) and mark the Fix Version released. To close a cut after deploy without drafting notes, use mark_project_release_released instead.",
                "path": "/mcp/tools/create_release_notes",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "fix_version": {"type": "string", "description": "Jira Fix Version, e.g. 1.1.0"},
                        "jql_extra": {"type": "string", "description": "Optional extra JQL. Do not use statusCategory = Done — Final approval is part of the shipped cut."},
                        "project_key": {"type": "string", "description": "Optional single portfolio project key override"},
                        "project_keys": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional portfolio project keys override. Defaults to the configured portfolio (or JIRA_PROJECT_KEY when set)."
                        },
                        "create_github_release": {
                            "type": "boolean",
                            "description": "When true, create GitHub Release tag v{fix_version} on the mapped product repo",
                            "default": False,
                        },
                        "mark_released": {
                            "type": "boolean",
                            "description": "When true, mark the Fix Version as released in Jira",
                            "default": False,
                        },
                        "github_repo": {
                            "type": "string",
                            "description": "Optional owner/repo override for GitHub release (defaults to BIGAS_JIRA_PROJECT_REPO_MAP)",
                        },
                        "release_target_ref": {
                            "type": "string",
                            "description": "Optional git ref/SHA for the GitHub release tag (default: repo default branch HEAD)",
                        },
                    },
                    "required": ["fix_version"]
                }
            },
            {
                "name": "ship_project_release",
                "description": "Ship a board cut that is not yet on prod: create GitHub Release vX.Y.Z if missing and deploy that tag. After green post-check, if lookup_board_releases.needs_mark_released still lists the version, call mark_project_release_released. Deploy of main alone does not close a board cut.",
                "path": "/mcp/tools/ship_project_release",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": f"Portfolio project key ({keys}).",
                        },
                        "fix_version": {
                            "type": "string",
                            "description": "Board release name / semver, e.g. 0.12.0",
                        },
                        "target_ref": {
                            "type": "string",
                            "description": "Optional git ref/SHA for the GitHub release tag (default: repo default branch HEAD)",
                        },
                        "deploy": {
                            "type": "boolean",
                            "description": "When true (default), dispatch deploy on the release tag after creating the GitHub release",
                            "default": True,
                        },
                    },
                    "required": ["project_key", "fix_version"],
                },
            },
            {
                "name": "mark_project_release_released",
                "description": "Close a board cut when prod already has it (or after ship_project_release post-check): create GitHub Release vX.Y.Z if missing, mark the board release released, carry forward open tickets. Required after a green versioned deploy when lookup_board_releases.needs_mark_released is non-empty. Deploy of main alone does not close a board cut.",
                "path": "/mcp/tools/mark_project_release_released",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": f"Portfolio project key ({keys}).",
                        },
                        "fix_version": {
                            "type": "string",
                            "description": "Board release name / semver, e.g. 0.12.0",
                        },
                        "target_ref": {
                            "type": "string",
                            "description": "Optional git ref/SHA for the GitHub release tag (default: repo default branch HEAD)",
                        },
                    },
                    "required": ["project_key", "fix_version"],
                },
            },
            {
                "name": "cherry_pick_hotfix",
                "description": "Cherry-pick a merged staging PR for a Jira issue onto main and open a hotfix PR. Chat: @bigas hotfix ACME-123",
                "path": "/mcp/tools/cherry_pick_hotfix",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "issue_key": {"type": "string", "description": "Jira issue key, e.g. ACME-123"},
                        "repo": {"type": "string", "description": "Optional owner/repo override"},
                        "staging_branch": {"type": "string", "description": "Staging branch (default from PROJECT_BRANCH_MAPPING)"},
                        "production_branch": {"type": "string", "description": "Production branch (default main or repo map)"},
                        "use_workflow": {
                            "type": "boolean",
                            "description": "Must be true; dispatches cherry_pick.yml via workflow_dispatch",
                            "default": True,
                        },
                    },
                    "required": ["issue_key"],
                },
            },
            {
                "name": "progress_updates",
                "description": "Generate a team progress update from issues moved to Done in the last N days (Jira or the internal board). Optional Discord and Product Manager chat post. Set group_by=label to group by ticket labels (ignores customer-request by default, Unlabeled bucket). Do not invent product-area headings. Specify days (default 7). Uses jql_extra default AND statusCategory = Done on Jira. Supports project_keys or JIRA_PROJECT_KEY=ACME,WAYW.",
                "path": "/mcp/tools/progress_updates",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "days": {"type": "integer", "description": "Number of days to look back (default 7)", "default": 7},
                        "post_to_discord": {"type": "boolean", "description": "Post the message to product Discord webhook", "default": True},
                        "post_to_chat": {"type": "boolean", "description": "Post the message to the Product Manager thread in bigas-chat", "default": True},
                        "jql_extra": {"type": "string", "description": "JQL fragment to narrow results; default AND statusCategory = Done", "default": "AND statusCategory = Done"},
                        "project_key": {"type": "string", "description": "Optional single Jira project key override (e.g. WAYW)"},
                        "project_keys": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional Jira project keys override. Defaults to all keys in JIRA_PROJECT_KEY env."
                        },
                        "group_by": {
                            "type": "string",
                            "enum": ["project", "label"],
                            "description": "How to group Done items. Use label when the user asks to group by Jira/board labels, ignore Customer request, or put unlabeled items in Unlabeled. Default project.",
                            "default": "project"
                        },
                        "ignore_labels": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Labels to skip as group headings when group_by=label. Default [\"customer-request\"]. Tickets still appear under remaining labels or Unlabeled."
                        }
                    }
                }
            },
            {
                "name": "weekly_okr_pulse",
                "description": (
                    "Monday OKR pulse from live Objectives: mechanical KR health, "
                    "then reasoned next steps per at-risk KR on In Progress Objectives "
                    "(may open To Do; human gates via existing_key; never auto-start). "
                    "Posts to Chief of Staff chat. Opt-in include_comment LLM note cannot replace counts."
                ),
                "path": "/mcp/tools/weekly_okr_pulse",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "days": {
                            "type": "integer",
                            "description": "Lookback window for Done tickets (default 7).",
                            "default": 7,
                        },
                        "post_to_discord": {
                            "type": "boolean",
                            "description": "Post to Chief Discord (mirrors Chief chat). Default true.",
                            "default": True,
                        },
                        "post_to_chat": {
                            "type": "boolean",
                            "description": "Post to Chief of Staff chat if Discord is skipped. Default true.",
                            "default": True,
                        },
                        "include_comment": {
                            "type": "boolean",
                            "description": "Append a short LLM comment under the counts. Default true.",
                            "default": True,
                        },
                        "propose_work": {
                            "type": "boolean",
                            "description": (
                                "After the numbers, run the In Progress OKR loop and open "
                                "To Do cards toward off-track KRs. Default true. "
                                "Cloud Scheduler should set false on the pulse-only job; "
                                "use weekly_okr_plan for card creation."
                            ),
                            "default": True,
                        },
                        "card_cap": {
                            "type": "integer",
                            "description": (
                                "Max new To Do cards to open across all Objectives when "
                                "propose_work is true (default from BIGAS_OKR_WEEKLY_CARD_CAP, usually 3)."
                            ),
                        },
                        "project_keys": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional board project keys to include (e.g. SHOP, ACME).",
                        },
                    },
                },
            },
            {
                "name": "weekly_okr_plan",
                "description": (
                    "Weekly OKR plan: in-progress loop with a board-wide card cap. "
                    "Does not post the mechanical scoreboard."
                ),
                "path": "/mcp/tools/weekly_okr_plan",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "card_cap": {"type": "integer", "default": 3},
                        "project_keys": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "post_to_discord": {"type": "boolean", "default": True},
                        "post_to_chat": {"type": "boolean", "default": True},
                        "user_id": {"type": "string"},
                    },
                },
            },
            {
                "name": "monthly_okr_impact_review",
                "description": (
                    "Monthly OKR impact review: compare GA4 before/after Done cards "
                    "and record keep/kill/unclear verdicts plus learnings."
                ),
                "path": "/mcp/tools/monthly_okr_impact_review",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_keys": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "post_to_discord": {"type": "boolean", "default": True},
                        "post_to_chat": {"type": "boolean", "default": True},
                        "user_id": {"type": "string"},
                    },
                },
            },
            {
                "name": "monthly_okr_research",
                "description": (
                    "Monthly OKR research refresh for Objectives still in "
                    "Research and describe (AI)."
                ),
                "path": "/mcp/tools/monthly_okr_research",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_keys": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "user_id": {"type": "string"},
                    },
                },
            },
            {
                "name": "generate_weekly_x_post",
                "description": (
                    "Draft a weekly X/Twitter post per X account from the board, git, and Jira when configured. "
                    "Only use this when the user asked to draft or post a tweet. "
                    "Not for answering what shipped — use fetch_github_activity and search_tickets."
                ),
                "path": "/mcp/tools/generate_weekly_x_post",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "days": {"type": "integer", "description": "Lookback window in days (default 7)", "default": 7},
                        "accounts": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "X account names to publish to. Defaults to X_ACCOUNTS."
                        },
                        "post_to_discord": {"type": "boolean", "description": "Post the draft (or skip notice) to marketing Discord", "default": True},
                        "post_to_chat": {"type": "boolean", "description": "Post the draft (or skip notice) to the Product Manager thread in bigas-chat", "default": True},
                        "dry_run": {"type": "boolean", "description": "Return the draft without storing it or creating an approval link", "default": False},
                        "tweets": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional tweet thread to post as-is (skips git/LLM filtering). Each string max 280 chars."
                        },
                        "project_key": {"type": "string", "description": "Optional single Jira project key override"},
                        "project_keys": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional Jira project keys whose mapped GitHub repos are included."
                        }
                    }
                }
            },
            {
                "name": "seed_social_posts",
                "description": (
                    "Load a version-controlled social post catalog into the /social-posts queue "
                    "(e.g. series=vfa-product-updates or ai-team-tips). Does not publish; "
                    "scheduled cron posts due rows. Set force=true to re-seed an existing series."
                ),
                "path": "/mcp/tools/seed_social_posts",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "series": {
                            "type": "string",
                            "description": "Catalog series id (filename without .json under data/social_post_catalogs/)",
                        },
                        "force": {
                            "type": "boolean",
                            "description": "Re-seed even if the series is already loaded (default false)",
                            "default": False,
                        },
                    },
                    "required": ["series"],
                },
            },
            {
                "name": "get_social_posting_brief",
                "description": (
                    "Read AI posting instructions, source URLs, and recent post texts for a "
                    "project before drafting X posts. Outside agents need X (Twitter) Look "
                    "and project access. source_urls are hub/entry pages—fetch each, then "
                    "follow same-host links to cases or articles (do not require every case "
                    "URL to be listed). Also use URLs named in ai_instructions. Do not "
                    "repeat recent_texts verbatim. Then call create_social_post."
                ),
                "path": "/mcp/tools/get_social_posting_brief",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Board project key (e.g. BIG, ACME)",
                        },
                        "channel": {
                            "type": "string",
                            "description": "Channel (default x). Outside agents may only use x.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": (
                                "Max recent texts to return (1–100, default 30)."
                            ),
                        },
                    },
                    "required": ["project_key"],
                },
            },
            {
                "name": "create_social_post",
                "description": (
                    "Queue a new X social post on /social-posts (scheduled_at, optional paused status). "
                    "Before drafting: call get_social_posting_brief for the project_key, fetch hub "
                    "source_urls and follow same-host links to the content you need, and avoid "
                    "repeating recent_texts. Does not publish; the scheduler posts when due. "
                    "Outside agents need X (Twitter) on Write and project access. Max 280 "
                    "characters. Avoid em-dashes (—) and en-dashes (–); prefer commas, periods, "
                    "or colons."
                ),
                "path": "/mcp/tools/create_social_post",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Board project key (e.g. BIG, ACME)",
                        },
                        "text": {
                            "type": "string",
                            "description": (
                                "Post body (max 280 characters). Avoid em-dashes (—) and "
                                "en-dashes (–); prefer commas, periods, or colons."
                            ),
                        },
                        "scheduled_at": {
                            "type": "string",
                            "description": (
                                "ISO-8601 UTC due date for the queue. The calendar date is enough: "
                                "an external weekday cron posts due rows at the project post hour. "
                                "Prefer that day's date at midnight UTC or the post hour from "
                                "get_social_posting_brief.cadence."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "description": "scheduled (default) or paused",
                        },
                        "channel": {
                            "type": "string",
                            "description": "Channel (default x). Outside agents may only use x.",
                        },
                        "account": {
                            "type": "string",
                            "description": (
                                "Optional X handle override (without @). "
                                "Outside agents cannot set this; the project account is used."
                            ),
                        },
                    },
                    "required": ["project_key", "text", "scheduled_at"],
                },
            },
            {
                "name": "schedule_social_post",
                "description": (
                    "Alias for create_social_post. Before drafting, call "
                    "get_social_posting_brief and fetch source URLs. For scheduled_at, "
                    "the date is enough; the external cron sets the weekday post time."
                ),
                "path": "/mcp/tools/schedule_social_post",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {"type": "string"},
                        "text": {"type": "string"},
                        "scheduled_at": {"type": "string"},
                        "status": {"type": "string"},
                        "channel": {"type": "string"},
                        "account": {"type": "string"},
                    },
                    "required": ["project_key", "text", "scheduled_at"],
                },
            },
            {
                "name": "list_social_posts",
                "description": (
                    "List queued social posts from /social-posts (project, channel, status filters). "
                    "Does not publish. Use update_social_post to edit text/schedule or set status "
                    "paused/cancelled. Outside agents only see allowed_projects and channel x "
                    "(optional limit 1–200, default 50). Prefer project_key=ACME "
                    "or BIG when cleaning a catalog. For drafting, prefer get_social_posting_brief."
                ),
                "path": "/mcp/tools/list_social_posts",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Optional board project key filter (e.g. ACME, BIG)",
                        },
                        "channel": {
                            "type": "string",
                            "description": (
                                "Optional channel filter (owners: default all). "
                                "Outside agents only receive channel x."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "description": (
                                "Optional status filter: scheduled, publishing, posted, "
                                "paused, failed, cancelled"
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "description": (
                                "Outside agents: max rows to return, from 1 to 200 (default 50). "
                                "Ignored for the owner access key."
                            ),
                        },
                    },
                },
            },
            {
                "name": "update_social_post",
                "description": (
                    "Edit a queued social post: text, scheduled_at, or status "
                    "(paused / cancelled to stop the cron from posting; scheduled to resume). "
                    "Does not publish. Get post_id from list_social_posts. When editing text, "
                    "avoid em-dashes (—) and en-dashes (–)."
                ),
                "path": "/mcp/tools/update_social_post",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "post_id": {
                            "type": "string",
                            "description": "Queue row id from list_social_posts",
                        },
                        "text": {
                            "type": "string",
                            "description": (
                                "Replacement post body (max 280 chars). Avoid em-dashes (—) "
                                "and en-dashes (–); prefer commas, periods, or colons."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "description": (
                                "scheduled | publishing | posted | paused | failed | cancelled. "
                                "Outside agents: scheduled, paused, or cancelled only."
                            ),
                        },
                        "scheduled_at": {
                            "type": "string",
                            "description": (
                                "ISO-8601 UTC due date. Calendar date is enough; the external "
                                "weekday cron posts at the project post hour."
                            ),
                        },
                        "account": {
                            "type": "string",
                            "description": "Optional X handle override (without @)",
                        },
                        "tags": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional tag list",
                        },
                        "pillar": {
                            "type": "string",
                            "description": "Optional pillar label",
                        },
                        "sort_order": {
                            "type": "integer",
                            "description": "Optional sort order within the series",
                        },
                    },
                    "required": ["post_id"],
                },
            },
            {
                "name": "draft_external_publish",
                "description": (
                    "Draft external publish copy (Dev.to, Hacker News, X) for a board ticket or freeform brief. "
                    "Does not publish. When channel credentials exist, may create a Discord Approve link. "
                    "HN is always copy/paste."
                ),
                "path": "/mcp/tools/draft_external_publish",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "issue_key": {"type": "string"},
                        "summary": {"type": "string"},
                        "brief": {"type": "string"},
                        "research": {"type": "string"},
                        "plan": {"type": "string"},
                        "channels": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "devto, hn, x, linkedin, email",
                        },
                        "create_approval": {"type": "boolean", "default": True},
                        "post_to_discord": {"type": "boolean", "default": True},
                    },
                },
            },
            {
                "name": "publish_external_channel",
                "description": (
                    "Publish to Dev.to or X when credentials exist. Prefer Discord Approve from "
                    "draft_external_publish. Pass draft_id, channel, and token (the token query "
                    "on review_url) to approve a pending draft, or channel plus payload "
                    "(title/body_markdown for devto, tweets for x). HN is not supported."
                ),
                "path": "/mcp/tools/publish_external_channel",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "draft_id": {"type": "string"},
                        "token": {
                            "type": "string",
                            "description": "HMAC token from the draft review_url. Required with draft_id.",
                        },
                        "channel": {"type": "string", "description": "devto or x"},
                        "title": {"type": "string"},
                        "body_markdown": {"type": "string"},
                        "tweets": {"type": "array", "items": {"type": "string"}},
                        "account": {"type": "string"},
                    },
                    "required": ["channel"],
                },
            },
            {
                "name": "create_ticket",
                "description": (
                    "Create a ticket on the internal board (or Jira if that is the ticket source). "
                    "Available to every chat agent and MCP client. "
                    "If an open ticket in the same project already has the same or near-identical title, "
                    "that ticket is returned with reused=true instead of creating a second card. "
                    "Returns the issue key (e.g. BIG-42) and browse URL. "
                    "For marketing-related tickets (website, SEO, content, ads), set marketing=true "
                    "to add the label \"marketing\" (no other labels are needed). "
                    "Optional status sets the board column (e.g. \"Final Review\" or "
                    "\"Final approval (manual)\"). "
                    "Returns fix_version when the board stamps a default release; "
                    "use that as the PR base for " + release_subject + " (staging-<version>)."
                ),
                "path": "/mcp/tools/create_ticket",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Portfolio project key (" + keys + ")",
                        },
                        "summary": {
                            "type": "string",
                            "description": "Ticket title",
                        },
                        "description": {
                            "type": "string",
                            "description": "Task description (markdown supported)",
                        },
                        "issue_type": {
                            "type": "string",
                            "description": (
                                "Issue type name (Task, Bug, Feature, or Improvement). Default Task. "
                                "Use Feature for new user-facing product work. Use Improvement for polish, "
                                "UX, copy, and other upgrades to existing behavior."
                            ),
                            "default": "Task",
                            "enum": ["Task", "Bug", "Feature", "Improvement"],
                        },
                        "marketing": {
                            "type": "boolean",
                            "description": (
                                "When true, adds the Jira label \"marketing\" for marketing-related work "
                                "(website, SEO, content, ads). Default false."
                            ),
                            "default": False,
                        },
                        "labels": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Optional labels (e.g. fas-1 for phase 1 review). Merged with marketing=true "
                                "via the same normalization as the board API."
                            ),
                        },
                        "parent_epic_key": {
                            "type": "string",
                            "description": (
                                "Optional existing Epic key only (e.g. SHOP-2). "
                                "Omit this field to create a standalone Task/Bug/Feature/Improvement — that is the default. "
                                "Do not pass a Task, Bug, Feature, or Improvement key or guess a parent."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "description": (
                                "Optional board column. Default To Do. Accepts exact names or aliases "
                                "such as Final Review → Final approval (manual)."
                            ),
                        },
                        "owner": {
                            "type": "string",
                            "description": (
                                "Optional card Owner (who drives the pipeline). Agent id such as grok "
                                "or a human name. Preferred over assignee. Omit to default to the "
                                "Outside Agent caller, or leave unassigned for owner credentials."
                            ),
                        },
                        "assignee": {
                            "type": "string",
                            "description": (
                                "Alias for owner (stored as assignee). Prefer the owner field."
                            ),
                        },
                    },
                    "required": ["project_key", "summary", "description"],
                },
            },
            {
                "name": "update_ticket",
                "description": (
                    "Update an existing internal-board (or Jira) ticket. "
                    "Move it to a column (Final Review / Final approval (manual) and aliases), "
                    "replace the description text (markdown), set Owner (owner/assignee), "
                    "set up_next, and/or change labels. "
                    "Pass at least one of status, description, owner, assignee, up_next, "
                    "labels, add_labels, or remove_labels. "
                    "As Owner you may comment/move without claim_ticket; 409 if another "
                    "Implementer holds the claim. "
                    "Returns the ticket's current status and description, "
                    "including fields this call left unchanged. "
                    "Outside agents at Description/Design approval: resolve open questions you can "
                    "answer (edit description + comment), escalate only true board-owner decisions, then "
                    "advance the card — do not leave solvable questions waiting for a human."
                ),
                "path": "/mcp/tools/update_ticket",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "issue_key": {
                            "type": "string",
                            "description": "Ticket key, e.g. ACME-48",
                        },
                        "status": {
                            "type": "string",
                            "description": (
                                "Optional board column. Accepts exact names or aliases "
                                "such as Final Review → Final approval (manual)."
                            ),
                        },
                        "description": {
                            "type": "string",
                            "description": (
                                "Optional replacement description (markdown). "
                                "Replaces the full body; omit to leave description unchanged."
                            ),
                        },
                        "owner": {
                            "type": "string",
                            "description": (
                                "Optional card Owner (who drives the pipeline). "
                                "Pass an empty string to clear. Preferred over assignee."
                            ),
                        },
                        "assignee": {
                            "type": "string",
                            "description": (
                                "Alias for owner. Prefer the owner field. "
                                "Pass an empty string to clear."
                            ),
                        },
                        "up_next": {
                            "type": "boolean",
                            "description": (
                                "Mark or clear the board Up next queue flag. "
                                "Prefer run_up_next to start the queue for a project."
                            ),
                        },
                        "labels": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Replace the ticket's full label list when set.",
                        },
                        "add_labels": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Append labels to the ticket.",
                        },
                        "remove_labels": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Remove labels from the ticket.",
                        },
                    },
                    "required": ["issue_key"],
                },
            },
            {
                "name": "comment_ticket",
                "description": (
                    "Post a comment on a board or Jira ticket. Use at Description/Design approval "
                    "to answer open questions or record decisions."
                ),
                "path": "/mcp/tools/comment_ticket",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "issue_key": {
                            "type": "string",
                            "description": "Ticket key, e.g. BIG-309",
                        },
                        "comment": {
                            "type": "string",
                            "description": "Comment body (plain text or markdown).",
                        },
                    },
                    "required": ["issue_key", "comment"],
                },
            },
            {
                "name": "claim_ticket",
                "description": (
                    "Atomically claim a board card as Implementer for exclusive research/plan/implement work. "
                    "Sets claimed_by and claim_expires_at; does not change Owner (assignee). "
                    "Fails with 409 if another agent holds an active claim. "
                    "Call release_ticket when that step finishes, or heartbeat_ticket on long runs. "
                    "Owner pipeline work (comments, approval moves) does not need a claim."
                ),
                "path": "/mcp/tools/claim_ticket",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "issue_key": {"type": "string", "description": "Ticket key, e.g. BIG-234"},
                        "ttl_seconds": {
                            "type": "integer",
                            "description": "Claim lease in seconds (default from BIGAS_TICKET_CLAIM_TTL_SECONDS or 7200).",
                            "default": 7200,
                        },
                    },
                    "required": ["issue_key"],
                },
            },
            {
                "name": "release_ticket",
                "description": "Release your claim on a board card so other agents can pick it up.",
                "path": "/mcp/tools/release_ticket",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "issue_key": {"type": "string", "description": "Ticket key, e.g. BIG-234"},
                        "force": {
                            "type": "boolean",
                            "description": "Owner-only: break another agent's active claim.",
                            "default": False,
                        },
                    },
                    "required": ["issue_key"],
                },
            },
            {
                "name": "heartbeat_ticket",
                "description": "Extend your active claim lease on a card you are still working.",
                "path": "/mcp/tools/heartbeat_ticket",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "issue_key": {"type": "string", "description": "Ticket key, e.g. BIG-234"},
                        "extend_by_seconds": {
                            "type": "integer",
                            "description": "Seconds to extend from now (default 7200).",
                            "default": 7200,
                        },
                    },
                    "required": ["issue_key"],
                },
            },
            {
                "name": "lookup_ticket",
                "description": (
                    "Look up tickets (summary, type, status, labels, description, comments, parent Epic) "
                    "and/or list open Epics in a project. Accepts one key, several keys, or a range "
                    "(e.g. BIG-15 to BIG-18). For a single key, description and recent comments are "
                    "included by default; batch lookups omit them unless requested. "
                    "Use this to answer status questions and resolve open questions at approval gates. "
                    "A parent on a referenced ticket is not automatically the parent "
                    "for a new ticket — only link parent_epic_key if the new work belongs under "
                    "that Epic; otherwise create a standalone Task, Bug, Feature, or Improvement."
                ),
                "path": "/mcp/tools/lookup_ticket",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "issue_key": {
                            "type": "string",
                            "description": (
                                "Issue key, browse URL, comma-separated keys, or a range "
                                "like BIG-15 to BIG-18."
                            ),
                        },
                        "issue_keys": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional extra issue keys to look up together.",
                        },
                        "project_key": {
                            "type": "string",
                            "description": "Project whose open Epics should be listed, e.g. SHOP.",
                        },
                        "include_description": {
                            "type": "boolean",
                            "description": "Include ticket description. Default true for one key, false for batches.",
                        },
                        "include_comments": {
                            "type": "boolean",
                            "description": "Include recent comments. Default true for one key, false for batches.",
                        },
                        "max_comments": {
                            "type": "integer",
                            "description": "Max comments when include_comments is true (default 5, max 20).",
                            "default": 5,
                        },
                    },
                },
            },
            {
                "name": "lookup_board_releases",
                "description": lookup_board_releases_tool_description(),
                "path": "/mcp/tools/lookup_board_releases",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Portfolio project key (" + keys + ").",
                        },
                    },
                    "required": ["project_key"],
                },
            },
            {
                "name": "fetch_github_activity",
                "description": (
                    "Read-only GitHub commits and merged PRs since a date (or last N days). "
                    "Use this to answer what launched, shipped, or changed. "
                    "Pass project_key (" + keys + ") or repo (owner/repo). "
                    "Does not post to Discord or chat."
                ),
                "path": "/mcp/tools/fetch_github_activity",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Portfolio project key (" + keys + "). Resolves the mapped GitHub repo.",
                        },
                        "repo": {
                            "type": "string",
                            "description": "GitHub repository as owner/repo. Optional if project_key is mapped.",
                        },
                        "since": {
                            "type": "string",
                            "description": "ISO date (YYYY-MM-DD) to include activity on or after. Prefer this over days when the user named a date.",
                        },
                        "days": {
                            "type": "integer",
                            "description": "Lookback window in days if since is omitted (default 14).",
                            "default": 14,
                        },
                        "include_prs": {
                            "type": "boolean",
                            "description": "Include merged pull requests (default true).",
                            "default": True,
                        },
                    },
                },
            },
            {
                "name": "run_up_next",
                "description": (
                    "Start the board Up next queue for a project (e.g. BIG). "
                    "Call this when the user says go, up next, big go, big up next, or similar. "
                    "Loads tickets marked Up next, plans parallel vs sequential work, moves "
                    "eligible To Do cards to Research and describe (AI), and auto-advances "
                    "Description/Design approval when there are no important open questions. "
                    "When paused on open questions, outside agents should answer what they can "
                    "(or escalate owner-only decisions), clear the blockers, and re-run so the "
                    "card continues toward Implement → PR review → ready to merge. "
                    "Implement uses In Progress (AI) / Cursor cloud — do not implement those "
                    "tickets yourself in local chat. Final approval stays manual. "
                    "Returns a short summary for the chat reply."
                ),
                "path": "/mcp/tools/run_up_next",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Portfolio project key (" + keys + ").",
                        },
                        "dry_run": {
                            "type": "boolean",
                            "description": "If true, return the plan without moving tickets.",
                            "default": False,
                        },
                        "parallel_cap": {
                            "type": "integer",
                            "description": (
                                "Max To Do tickets to kick into Research at once "
                                "(default 3, maximum 10)."
                            ),
                            "default": 3,
                        },
                    },
                    "required": ["project_key"],
                },
            },
            {
                "name": "search_tickets",
                "description": (
                    "Search the internal board (or Jira) with JQL when the user described a "
                    "filter instead of issue keys (status, type, text, assignee, labels, up_next). "
                    "Write the JQL yourself. Results are limited to portfolio projects "
                    "(" + keys + "). "
                    "Never use SHARED or SHARED_VM as a board project key. "
                    "Outside agents: include project_key, an issue key, or repo in the call. "
                    "Use lookup_ticket when the user named keys or a range (BIG-15 to BIG-18). "
                    "For starting the Up next queue, prefer run_up_next over manually walking columns. "
                    "After search, answer in your own words — do not paste this dump as the reply."
                ),
                "path": "/mcp/tools/search_tickets",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "jql": {
                            "type": "string",
                            "description": (
                                "JQL query, e.g. type = Bug AND text ~ \"Stripe\" "
                                "AND statusCategory != Done, or up_next = true. "
                                "Project scope is added automatically when omitted."
                            ),
                        },
                        "project_key": {
                            "type": "string",
                            "description": (
                                "Portfolio project key (" + keys + "). "
                                "Scopes search to this project when JQL has no project clause. "
                                "Must match any project = clause in JQL."
                            ),
                        },
                        "max_results": {
                            "type": "integer",
                            "description": "Max issues to return (default 25, cap 50).",
                            "default": 25,
                        },
                        "assignee": {
                            "type": "string",
                            "description": "Optional assignee filter (agent id such as grok, or a human name).",
                        },
                        "reporter": {
                            "type": "string",
                            "description": "Optional reporter filter.",
                        },
                        "unclaimed_only": {
                            "type": "boolean",
                            "description": (
                                "When true, return only cards with no active claim "
                                "(or an expired claim)."
                            ),
                            "default": False,
                        },
                    },
                    "required": ["jql"],
                },
            },
        ]
    }
    from bigas.tickets.config import jira_configured, use_internal_board

    if jira_configured() and not use_internal_board():
        manifest["tools"].extend(
            [
                {
                    "name": "jira_status_automation",
                    "description": "Jira Automation webhook for AI columns. Research and describe → Description approval + Discord PM; Design and plan → Design approval + Discord CTO. Auth via X-Bigas-Webhook-Secret.",
                    "path": "/mcp/tools/jira_status_automation",
                    "method": "POST",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "issue_key": {"type": "string", "description": "Jira issue key, e.g. ACME-1"},
                            "to_status": {"type": "string", "description": "Status the issue was moved into"},
                            "from_status": {"type": "string"},
                            "idempotency_key": {"type": "string"},
                            "sync": {
                                "type": "boolean",
                                "description": "If true, run inline and return result (recommended on Cloud Run). Default true. Set false for 202 + job_id (best-effort).",
                                "default": True,
                            },
                        },
                        "required": ["issue_key", "to_status"],
                    },
                },
                {
                    "name": "jira_status_automation_job",
                    "description": "Poll status/result for a jira_status_automation background job.",
                    "path": "/mcp/tools/jira_status_automation_job",
                    "method": "POST",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "job_id": {"type": "string"},
                        },
                        "required": ["job_id"],
                    },
                },
            ]
        )
    return manifest
