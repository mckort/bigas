"""Internal ticket AI column automation (mirrors Jira webhook flow)."""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, Optional

from bigas.resources.product.jira_automation.config import (
    BIGAS_COMMENT_MARKER,
    HANDLER_DESIGN,
    HANDLER_IMPLEMENT,
    HANDLER_RESEARCH,
    JiraAutomationConfig,
)
from bigas.resources.product.jira_automation.design import DesignPlanHandler
from bigas.resources.product.jira_automation.implement import ImplementHandler
from bigas.resources.product.jira_automation.research import ResearchDescribeHandler
from bigas.resources.product.jira_automation.service import _IDEMPOTENCY, _get_quota
from bigas.tickets.jira_adapter import TicketJiraAdapter

logger = logging.getLogger(__name__)


class InternalTicketAutomation:
    """Route internal ticket status changes to existing AI handlers."""

    def __init__(self) -> None:
        self._config = JiraAutomationConfig.from_env()
        self._adapter = TicketJiraAdapter()

    def handle_status_change(
        self,
        *,
        issue_key: str,
        to_status: str,
        from_status: str = "",
        project_key: str = "",
    ) -> Dict[str, Any]:
        issue_key = (issue_key or "").strip()
        to_status = (to_status or "").strip()
        project_key = (project_key or "").strip().upper()
        if not project_key and issue_key and "-" in issue_key:
            from bigas.portfolio import project_key_from_issue_key

            project_key = project_key_from_issue_key(issue_key)

        handler = self._config.handler_for_status(to_status)
        ticket = self._adapter._ticket(issue_key)
        if ticket:
            from bigas.okr.engine import handle_objective_status_change
            from bigas.okr.model import is_objective

            if is_objective(ticket) and handler in (
                HANDLER_RESEARCH,
                HANDLER_DESIGN,
                HANDLER_IMPLEMENT,
            ):
                result = handle_objective_status_change(
                    ticket, to_status=to_status, from_status=from_status
                )
                if (
                    handler == HANDLER_RESEARCH
                    and result.get("handler") == "okr_research"
                    and result.get("moved_to")
                    and not result.get("skipped")
                ):
                    self._notify_pm(
                        issue_key,
                        result,
                        result.get("moved_to") or self._config.status_description_approval,
                    )
                elif (
                    handler == HANDLER_DESIGN
                    and result.get("handler") == "okr_plan"
                    and result.get("moved_to")
                    and not result.get("skipped")
                ):
                    self._notify_okr_plan(
                        issue_key,
                        result,
                        result.get("moved_to") or self._config.status_design_approval,
                    )
                return result

        if not handler:
            return {"ok": True, "skipped": True, "reason": "no handler for status"}

        if not self._config.is_project_allowed(project_key):
            return {"ok": True, "skipped": True, "reason": "project not in allowlist"}

        repo = self._config.repo_for_project(project_key)
        if not repo:
            return {"ok": True, "skipped": True, "reason": "no repo mapped"}

        idem = f"internal:{issue_key}:{to_status}:{from_status}"
        cache_key = f"{handler}:{idem}"
        if not _IDEMPOTENCY.try_claim(cache_key):
            return {"ok": True, "skipped": True, "reason": "duplicate delivery"}

        quota = _get_quota(self._config.daily_quota)
        ok_quota, used, limit = quota.try_acquire()
        if not ok_quota:
            _IDEMPOTENCY.clear(cache_key)
            self._adapter.add_comment(
                issue_key,
                f"{BIGAS_COMMENT_MARKER} Skipped AI run: daily quota reached ({used}/{limit}).",
            )
            return {"ok": True, "skipped": True, "reason": "daily_quota_exceeded"}

        from bigas.tickets.claims import complete_automation_claim, try_automation_claim

        jira = self._adapter
        # Up next gate must run AFTER complete_automation_claim. Otherwise Design
        # still holds the worker claim when Implement tries to claim again, and
        # a nested In Progress (AI) run can crash before launching Cursor.
        # Claim itself stays outside try/finally so a failed acquire does not
        # release a lock this invocation never held.
        # Implement may *hold* the claim (heartbeat) when Cursor is still running
        # after sync-wait timeout — do not release early for Outside Agents.
        pending_gate: Optional[str] = None
        result: Dict[str, Any] = {}
        ok_claim, claim_reason = try_automation_claim(issue_key)
        if not ok_claim:
            quota.release()
            _IDEMPOTENCY.clear(cache_key)
            self._adapter.add_comment(
                issue_key,
                f"{BIGAS_COMMENT_MARKER} Skipped AI run: {claim_reason}",
            )
            return {
                "ok": True,
                "skipped": True,
                "reason": "claim_held",
                "detail": claim_reason,
            }

        try:
            if handler == HANDLER_RESEARCH:
                result = ResearchDescribeHandler(jira=jira).run(
                    issue_key=issue_key,
                    repo=repo,
                    approval_status=self._config.status_description_approval,
                )
                self._notify_pm(issue_key, result, self._config.status_description_approval)
                pending_gate = self._config.status_description_approval
            elif handler == HANDLER_DESIGN:
                result = DesignPlanHandler(jira=jira).run(
                    issue_key=issue_key,
                    repo=repo,
                    approval_status=self._config.status_design_approval,
                )
                self._notify_cto(issue_key, result, self._config.status_design_approval)
                pending_gate = self._config.status_design_approval
            else:
                ticket = self._adapter._ticket(issue_key)
                labels = []
                if ticket:
                    from bigas.tickets.labels import resolve_ticket_labels

                    labels = resolve_ticket_labels(ticket)
                result = ImplementHandler(jira=jira).run(
                    issue_key=issue_key,
                    repo=repo,
                    base_branch=self._config.automerge_branch_for_project(
                        project_key,
                        repo,
                        labels=labels,
                    ),
                )
                self._notify_cto_implement(issue_key, result, repo)
            out = {"ok": True, "handler": handler, "issue_key": issue_key, **(result or {})}
        except Exception as exc:
            logger.exception("Internal ticket automation failed for %s", issue_key)
            quota.release()
            _IDEMPOTENCY.clear(cache_key)
            try:
                jira.add_comment(issue_key, f"{BIGAS_COMMENT_MARKER} Automation error: {exc}")
            except Exception:
                pass
            return {"ok": False, "error": str(exc), "issue_key": issue_key}
        finally:
            complete_automation_claim(issue_key, handler=handler, result=result)

        if pending_gate:
            try:
                gate = self._maybe_up_next_auto_advance(
                    issue_key,
                    approval_status=pending_gate,
                )
                if gate:
                    out = {**out, "up_next_gate": gate}
            except Exception as exc:
                logger.exception("Up next auto-advance failed for %s", issue_key)
                out["up_next_gate_error"] = str(exc)
        return out

    def _maybe_up_next_auto_advance(
        self,
        issue_key: str,
        *,
        approval_status: str,
    ) -> Dict[str, Any]:
        from bigas.tickets.up_next import maybe_auto_advance_gate

        ticket = self._adapter._ticket(issue_key)
        artifact = str((ticket or {}).get("description") or "")
        try:
            return maybe_auto_advance_gate(
                issue_key=issue_key,
                approval_status=approval_status,
                artifact_text=artifact,
                add_comment=self._adapter.add_comment,
            )
        except Exception:
            logger.exception("Up next auto-advance failed for %s", issue_key)
            return {"ok": False, "error": "up_next_auto_advance_failed", "issue_key": issue_key}

    def _notify_okr_plan(self, issue_key: str, result: Dict[str, Any], approval: str) -> None:
        from bigas.discord_webhook import post_to_discord
        from bigas.resources.product.jira_automation.comments import issue_discord_label

        created = result.get("tasks_created") or []
        created_txt = ", ".join(
            str(item.get("key")) for item in created if isinstance(item, dict) and item.get("key")
        ) or "none"
        label = issue_discord_label(issue_key, result.get("summary"))
        post_to_discord(
            os.environ.get("DISCORD_WEBHOOK_URL_PRODUCT") or "",
            f"**OKR plan complete** {label}\nOpened {created_txt}.\nMoved to **{approval}** for review.",
            chat_agent_id="product",
        )

    def _notify_pm(self, issue_key: str, result: Dict[str, Any], approval: str) -> None:
        from bigas.discord_webhook import post_to_discord
        from bigas.resources.product.jira_automation.comments import issue_discord_label

        label = issue_discord_label(issue_key, result.get("summary"))
        post_to_discord(
            os.environ.get("DISCORD_WEBHOOK_URL_PRODUCT") or "",
            f"**Research complete** {label}\nMoved to **{approval}** for review.",
            chat_agent_id="product",
        )

    def _notify_cto(self, issue_key: str, result: Dict[str, Any], approval: str) -> None:
        from bigas.discord_webhook import post_to_discord
        from bigas.resources.product.jira_automation.comments import issue_discord_label

        label = issue_discord_label(issue_key, result.get("summary"))
        post_to_discord(
            os.environ.get("DISCORD_WEBHOOK_URL_CTO") or "",
            f"**Design/plan complete** {label}\nMoved to **{approval}** for review.",
            chat_agent_id="cto",
        )

    def _notify_cto_implement(
        self, issue_key: str, result: Dict[str, Any], repo: str
    ) -> None:
        from bigas.discord_webhook import post_to_discord
        from bigas.resources.product.jira_automation.comments import issue_discord_label

        label = issue_discord_label(issue_key, result.get("summary"))
        agent_url = result.get("agent_url") or result.get("cursor_agent_url") or ""
        msg = f"**Implement started** {label}\nRepo: `{repo}`"
        if agent_url:
            msg += f"\nCursor agent: {agent_url}"
        post_to_discord(
            os.environ.get("DISCORD_WEBHOOK_URL_CTO") or "",
            msg,
            chat_agent_id="cto",
        )
