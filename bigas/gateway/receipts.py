"""Agent run receipts: one readable summary per gateway run (claim → outcome)."""
from __future__ import annotations

import copy
import logging
import re
import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from bigas.gateway.store import as_epoch, get_gateway_store
from bigas.portfolio import ISSUE_KEY_RE as _issue_key_re
from bigas.tickets.cycle_time import is_in_progress_status

logger = logging.getLogger(__name__)

IDLE_SECONDS = 15 * 60
RETENTION_SECONDS = 365 * 24 * 3600

STATUS_IN_PROGRESS = "in_progress"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_TIMED_OUT = "timed_out"

TERMINAL_DEPLOY_TOOLS = frozenset(
    {
        "trigger_deployment",
        "prepare_deploy",
        "confirm_deploy",
        "cancel_deploy",
        "cherry_pick_hotfix",
        "fix_failed_deployment",
        "ship_project_release",
    }
)
PR_TOOLS = frozenset({"create_github_pr", "review_and_comment_pr"})
CARD_MOVE_TOOLS = frozenset({"update_ticket"})

_lock = threading.Lock()


def _now() -> float:
    return time.time()


def _new_id() -> str:
    return f"run_{secrets.token_urlsafe(9)}"


def _normalize_card(value: Any) -> str:
    text = str(value or "").strip().upper()
    if not text:
        return ""
    if _issue_key_re.match(text):
        return text
    # Ranges like BIG-15 to BIG-18: take the first key.
    part = re.split(r"[\s,]+", text.replace(" TO ", " "))[0].strip().upper()
    if _issue_key_re.match(part):
        return part
    return ""


def extract_card_id(arguments: Optional[Dict[str, Any]]) -> str:
    args = arguments or {}
    for key in ("issue_key", "ticket_key", "card_id", "key"):
        found = _normalize_card(args.get(key))
        if found:
            return found
    keys = args.get("issue_keys")
    if isinstance(keys, list):
        for item in keys:
            found = _normalize_card(item)
            if found:
                return found
    return ""


def _blank_receipt(agent: Dict[str, Any], *, card_id: str = "", ad_hoc: bool = False) -> Dict[str, Any]:
    now = _now()
    return {
        "id": _new_id(),
        "agent_id": agent["id"],
        "agent_name": agent.get("name") or agent["id"],
        "agent_level": agent.get("level") or "",
        "card_id": card_id or "",
        "card_title": "",
        "started_at": now,
        "ended_at": None,
        "duration_seconds": None,
        "status": STATUS_IN_PROGRESS,
        "outcome": "",
        "tool_calls_count": 0,
        "tools_used": {},
        "approvals": {"requested": 0, "granted": 0, "denied": 0},
        "spend_micros": 0,
        "spend_recorded": False,
        "artifacts": {"pr_url": "", "card_url": "", "branch": "", "deploy_url": ""},
        "failure_reason": "",
        "ad_hoc": bool(ad_hoc and not card_id),
        "last_activity_at": now,
        "created_at": now,
        "expires_at": now + RETENTION_SECONDS,
    }


def _active_runs(agent_id: str) -> List[Dict[str, Any]]:
    return get_gateway_store().list_receipts(agent_id=agent_id, status=STATUS_IN_PROGRESS, limit=20)


def _find_active(agent_id: str, card_id: str = "") -> Optional[Dict[str, Any]]:
    rows = _active_runs(agent_id)
    if card_id:
        for row in rows:
            if (row.get("card_id") or "").upper() == card_id.upper():
                return row
        return None
    for row in rows:
        if row.get("card_id"):
            return row
    for row in rows:
        if row.get("ad_hoc"):
            return row
    return rows[0] if rows else None


def _save_receipt(receipt: Dict[str, Any]) -> Dict[str, Any]:
    get_gateway_store().put_receipt(copy.deepcopy(receipt))
    return receipt


def _pending_approvals(receipt: Dict[str, Any]) -> bool:
    approvals = receipt.get("approvals") or {}
    requested = int(approvals.get("requested") or 0)
    decided = int(approvals.get("granted") or 0) + int(approvals.get("denied") or 0)
    return requested > decided


def _close_idle_runs() -> None:
    """Time out idle ad-hoc and card runs (skip runs waiting on owner approval)."""
    store = get_gateway_store()
    now = _now()
    for row in store.list_receipts(status=STATUS_IN_PROGRESS, limit=200):
        if _pending_approvals(row):
            continue
        last = as_epoch(row.get("last_activity_at") or row.get("started_at"))
        if now - last >= IDLE_SECONDS:
            _finalize(row, STATUS_TIMED_OUT, "timed out", outcome="timed out")


def _close_idle_adhoc() -> None:
    """Backward-compatible alias used by older tests and call sites."""
    _close_idle_runs()


def _ensure_run(agent: Dict[str, Any], card_id: str = "", *, force_new: bool = False) -> Dict[str, Any]:
    if agent.get("kind") == "owner":
        return {}
    agent_id = agent["id"]
    card_id = _normalize_card(card_id)
    if not force_new:
        existing = _find_active(agent_id, card_id) if card_id else _find_active(agent_id, "")
        if existing:
            return existing
    if card_id:
        ad_hoc = False
        # Card work replaces an idle ad-hoc session run.
        adhoc = _find_active(agent_id, "")
        if adhoc and adhoc.get("ad_hoc"):
            _finalize(adhoc, STATUS_COMPLETED, "", outcome="")
    else:
        ad_hoc = True
    receipt = _blank_receipt(agent, card_id=card_id, ad_hoc=ad_hoc)
    return _save_receipt(receipt)


def _finalize(
    receipt: Dict[str, Any],
    status: str,
    failure_reason: str = "",
    *,
    outcome: str = "",
) -> Dict[str, Any]:
    if receipt.get("status") != STATUS_IN_PROGRESS:
        return receipt
    now = _now()
    started = as_epoch(receipt.get("started_at"), default=now)
    receipt["status"] = status
    receipt["ended_at"] = now
    receipt["duration_seconds"] = max(0, int(round(now - started)))
    if outcome:
        receipt["outcome"] = outcome
    if failure_reason:
        receipt["failure_reason"] = failure_reason[:500]
    return _save_receipt(receipt)


def _bump_tool(receipt: Dict[str, Any], tool: str) -> None:
    receipt["tool_calls_count"] = int(receipt.get("tool_calls_count") or 0) + 1
    tools = dict(receipt.get("tools_used") or {})
    tools[tool] = int(tools.get(tool) or 0) + 1
    receipt["tools_used"] = tools
    receipt["last_activity_at"] = _now()


def _tools_used_list(receipt: Dict[str, Any]) -> List[Dict[str, Any]]:
    tools = receipt.get("tools_used") or {}
    return [{"tool": name, "count": count} for name, count in sorted(tools.items())]


def _maybe_close_from_ticket_status(
    receipt: Dict[str, Any],
    arguments: Dict[str, Any],
    status_code: Optional[int],
    *,
    decision: str,
) -> None:
    """Close the run only when an allowed ticket move returned a 2xx or 3xx."""
    if decision != "allowed" or status_code is None or not (200 <= status_code < 400):
        return
    status = str((arguments or {}).get("status") or "").strip()
    if not status:
        return
    card = extract_card_id(arguments) or receipt.get("card_id") or ""
    if card and is_in_progress_status(status):
        if not receipt.get("card_id"):
            receipt["card_id"] = card
            receipt["ad_hoc"] = False
        return
    if card and not is_in_progress_status(status):
        if status in {
            "Final Review",
            "Final approval (manual)",
            "Done",
            "To Do",
            "Won't Do",
        }:
            _finalize(receipt, STATUS_COMPLETED, outcome="card moved")


def _maybe_close_from_pr(receipt: Dict[str, Any], tool: str, status_code: int, body: Any) -> None:
    if tool not in PR_TOOLS or status_code >= 400:
        if tool in PR_TOOLS and status_code >= 400:
            _finalize(receipt, STATUS_FAILED, "tool returned an error", outcome="failed")
        return
    artifacts = dict(receipt.get("artifacts") or {})
    if isinstance(body, dict):
        url = str(body.get("html_url") or body.get("pr_url") or "").strip()
        branch = str(body.get("head_branch") or body.get("new_branch_name") or body.get("branch") or "").strip()
        if url:
            artifacts["pr_url"] = url
        if branch:
            artifacts["branch"] = branch
    receipt["artifacts"] = artifacts
    outcome = "PR reviewed" if tool == "review_and_comment_pr" else "PR opened"
    _finalize(receipt, STATUS_COMPLETED, outcome=outcome)


def _maybe_close_deploy(receipt: Dict[str, Any], tool: str, status_code: int, body: Any) -> None:
    if tool not in TERMINAL_DEPLOY_TOOLS:
        return
    if status_code >= 400:
        _finalize(receipt, STATUS_FAILED, "deploy tool failed", outcome="failed")
        return
    artifacts = dict(receipt.get("artifacts") or {})
    if isinstance(body, dict):
        url = str(body.get("deploy_url") or body.get("url") or body.get("run_url") or "").strip()
        if url:
            artifacts["deploy_url"] = url
    receipt["artifacts"] = artifacts
    _finalize(receipt, STATUS_COMPLETED, outcome="deploy done")


def _maybe_close_from_release(
    receipt: Dict[str, Any],
    tool: str,
    *,
    decision: str,
    status_code: Optional[int],
) -> None:
    """Close the card run when the agent explicitly releases its claim."""
    if tool != "release_ticket" or decision != "allowed":
        return
    if status_code is None or not (200 <= status_code < 400):
        return
    if receipt.get("status") != STATUS_IN_PROGRESS:
        return
    _finalize(receipt, STATUS_COMPLETED, outcome="claim released")


def on_tool(
    agent: Dict[str, Any],
    tool: str,
    *,
    decision: str,
    arguments: Optional[Dict[str, Any]] = None,
    status_code: Optional[int] = None,
    response_body: Any = None,
    approval_id: str = "",
    code: str = "",
) -> None:
    """Record one gateway tool invocation on the active run."""
    if agent.get("kind") == "owner":
        return
    args = dict(arguments or {})
    try:
        with _lock:
            _close_idle_runs()
            card_id = extract_card_id(args)
            isolated = tool == "run_up_next"
            receipt = _ensure_run(agent, card_id, force_new=isolated)
            if not receipt:
                return
            if isolated and not receipt.get("card_id"):
                receipt["ad_hoc"] = False
            if card_id and not receipt.get("card_id"):
                receipt["card_id"] = card_id
                receipt["ad_hoc"] = False
            title = str(args.get("title") or args.get("summary") or "").strip()
            if title and card_id:
                receipt["card_title"] = title[:200]

            if decision == "held":
                approvals = dict(receipt.get("approvals") or {})
                approvals["requested"] = int(approvals.get("requested") or 0) + 1
                receipt["approvals"] = approvals
            elif decision in {"denied", "denied_by_owner"}:
                if decision == "denied_by_owner" or code == "denied_by_owner":
                    approvals = dict(receipt.get("approvals") or {})
                    approvals["denied"] = int(approvals.get("denied") or 0) + 1
                    receipt["approvals"] = approvals
                _bump_tool(receipt, tool)
                if decision == "denied_by_owner":
                    _finalize(receipt, STATUS_FAILED, "approval denied", outcome="aborted")
                elif code == "budget_exhausted":
                    _finalize(receipt, STATUS_FAILED, "budget exhausted", outcome="failed")
                else:
                    _save_receipt(receipt)
                return
            elif decision == "allowed" and approval_id:
                approvals = dict(receipt.get("approvals") or {})
                approvals["granted"] = int(approvals.get("granted") or 0) + 1
                receipt["approvals"] = approvals

            if decision == "allowed" and tool not in ("gateway",):
                _bump_tool(receipt, tool)

            if tool in CARD_MOVE_TOOLS:
                _maybe_close_from_ticket_status(receipt, args, status_code, decision=decision)

            if decision == "allowed" and status_code is not None:
                _maybe_close_from_pr(receipt, tool, status_code, response_body)
                _maybe_close_deploy(receipt, tool, status_code, response_body)
                _maybe_close_from_release(
                    receipt, tool, decision=decision, status_code=status_code
                )
                if isolated and receipt.get("status") == STATUS_IN_PROGRESS:
                    ok = status_code < 400
                    _finalize(
                        receipt,
                        STATUS_COMPLETED if ok else STATUS_FAILED,
                        "" if ok else "run_up_next failed",
                        outcome="completed" if ok else "failed",
                    )

            _save_receipt(receipt)
    except Exception:
        logger.exception("Run receipt update failed for agent %s tool %s", agent.get("id"), tool)


def on_approval_denied(agent: Dict[str, Any], tool: str) -> None:
    on_tool(agent, tool, decision="denied_by_owner", code="denied_by_owner")


def on_approval_granted(
    agent: Dict[str, Any],
    tool: str,
    *,
    status_code: int,
    response_body: Any,
    approval_id: str = "",
    arguments: Optional[Dict[str, Any]] = None,
) -> None:
    on_tool(
        agent,
        tool,
        decision="allowed",
        status_code=status_code,
        response_body=response_body,
        approval_id=approval_id,
        arguments=arguments,
    )


def add_spend(agent: Dict[str, Any], spend: float) -> None:
    if agent.get("kind") == "owner" or spend <= 0:
        return
    micros = int(round(float(spend) * 1_000_000))
    if micros <= 0:
        return
    with _lock:
        rows = get_gateway_store().list_receipts(agent_id=agent["id"], status=STATUS_IN_PROGRESS, limit=5)
        receipt = rows[0] if rows else None
        if not receipt:
            receipt = _ensure_run(agent)
        if not receipt:
            return
        receipt["spend_micros"] = int(receipt.get("spend_micros") or 0) + micros
        receipt["spend_recorded"] = True
        receipt["last_activity_at"] = _now()
        _save_receipt(receipt)


def get_receipt(run_id: str) -> Optional[Dict[str, Any]]:
    return get_gateway_store().get_receipt(run_id)


def list_receipts(
    *,
    agent_id: Optional[str] = None,
    card_id: Optional[str] = None,
    outcome: Optional[str] = None,
    limit: int = 50,
    cursor: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    with _lock:
        _close_idle_runs()
    store = get_gateway_store()
    rows = store.list_receipts(
        agent_id=agent_id,
        card_id=card_id,
        outcome=outcome,
        limit=min(max(limit, 1), 100) + 1,
        cursor=cursor,
    )
    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor = None
    if has_more and items:
        last = items[-1]
        next_cursor = f"{as_epoch(last.get('started_at')):.6f}:{last.get('id')}"
    return [receipt_view(r) for r in items], next_cursor


def receipt_view(receipt: Dict[str, Any]) -> Dict[str, Any]:
    try:
        spend_micros = int(receipt.get("spend_micros") or 0)
    except (TypeError, ValueError):
        spend_micros = 0
    cost_known = bool(receipt.get("spend_recorded")) and spend_micros > 0
    try:
        tool_calls = int(receipt.get("tool_calls_count") or 0)
    except (TypeError, ValueError):
        tool_calls = 0
    out = {
        "id": receipt.get("id"),
        "agent_id": receipt.get("agent_id"),
        "agent_name": receipt.get("agent_name"),
        "agent_level": receipt.get("agent_level"),
        "card_id": receipt.get("card_id") or "",
        "card_title": receipt.get("card_title") or "",
        "started_at": as_epoch(receipt.get("started_at")) or None,
        "ended_at": as_epoch(receipt.get("ended_at")) or None,
        "duration_seconds": receipt.get("duration_seconds"),
        "status": receipt.get("status"),
        "outcome": receipt.get("outcome") or "",
        "tool_calls_count": tool_calls,
        "tools_used": _tools_used_list(receipt),
        "approvals": dict(receipt.get("approvals") or {}),
        "spend_micros": spend_micros,
        "cost_known": cost_known,
        "cost_display": _cost_display(spend_micros, cost_known),
        "artifacts": dict(receipt.get("artifacts") or {}),
        "failure_reason": receipt.get("failure_reason") or "",
    }
    return out


def _cost_display(spend_micros: int, cost_known: bool) -> str:
    if not cost_known or spend_micros <= 0:
        return "unknown"
    return f"{spend_micros / 1_000_000:.4f}"


def receipt_markdown(receipt: Dict[str, Any]) -> str:
    view = receipt_view(receipt)
    lines = [
        f"## Agent run `{view['id']}`",
        "",
        f"- **Agent:** {view['agent_name']} ({view['agent_level'] or '—'})",
    ]
    if view.get("card_id"):
        lines.append(f"- **Card:** {view['card_id']}")
    lines.extend(
        [
            f"- **Outcome:** {view.get('outcome') or view.get('status')}",
            f"- **Tools:** {view.get('tool_calls_count')} calls",
            f"- **Cost:** {view.get('cost_display')}",
            f"- **Approvals:** {view['approvals'].get('requested', 0)} requested, "
            f"{view['approvals'].get('granted', 0)} granted, {view['approvals'].get('denied', 0)} denied",
        ]
    )
    arts = view.get("artifacts") or {}
    if arts.get("pr_url"):
        lines.append(f"- **PR:** {arts['pr_url']}")
    if arts.get("branch"):
        lines.append(f"- **Branch:** {arts['branch']}")
    return "\n".join(lines)


def reset_receipts_for_tests() -> None:
    """Drop in-memory receipt state (store reset handles persistence)."""
    with _lock:
        pass