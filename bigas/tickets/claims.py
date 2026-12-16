"""Atomic ticket checkout (claim locks) for board cards."""
from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, Optional, Tuple

logger = logging.getLogger(__name__)

from bigas.tickets.actors import (
    ACTOR_HEADER,
    actor_from_header,
    agent_actor_from_gateway,
    normalize_actor,
    parse_assignee_input,
)

CLAIM_AUDIT_MAX = 100
INTERNAL_AUTOMATION_AGENT = "bigas-internal-worker"
DEFAULT_TTL_SECONDS = 7200
# Friendly badge labels for well-known claim holders (raw id → UI text).
CLAIM_DISPLAY_LABELS = {
    INTERNAL_AUTOMATION_AGENT: "Bigas implement",
    "owner-key": "Owner",
}
_TERMINAL_IMPLEMENT_KINDS = frozenset({"pr_opened", "finished_no_pr", "failed"})
_TERMINAL_IMPLEMENT_STATUSES = frozenset(
    {"CANCELLED", "EXPIRED", "FINISHED", "ERROR", "FAILED", "COMPLETED"}
)

# Gateway dispatch runs the tool in a nested request. The agent dict is kept
# here so that request can copy it onto flask.g.gateway_agent.
_GATEWAY_AGENT: ContextVar[Optional[Dict[str, Any]]] = ContextVar(
    "bigas_claim_gateway_agent",
    default=None,
)


class TicketClaimConflict(RuntimeError):
    """Another agent holds an active claim on the card."""

    def __init__(
        self,
        message: str,
        *,
        claimed_by: str = "",
        claim_expires_at: str = "",
    ) -> None:
        super().__init__(message)
        self.claimed_by = claimed_by
        self.claim_expires_at = claim_expires_at


class TicketClaimError(ValueError):
    """Invalid claim request."""


def default_claim_ttl_seconds() -> int:
    raw = (os.environ.get("BIGAS_TICKET_CLAIM_TTL_SECONDS") or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_TTL_SECONDS
    except ValueError:
        value = DEFAULT_TTL_SECONDS
    return max(60, min(value, 24 * 3600))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _utcnow_iso() -> str:
    return _utcnow().isoformat()


def parse_claim_time(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def claim_is_active(ticket: Optional[Dict[str, Any]], *, now: Optional[datetime] = None) -> bool:
    if not ticket:
        return False
    claimed_by = str(ticket.get("claimed_by") or "").strip()
    if not claimed_by:
        return False
    expires = parse_claim_time(ticket.get("claim_expires_at"))
    if expires is None:
        return False
    moment = now or _utcnow()
    return moment < expires


def ticket_is_unclaimed(ticket: Dict[str, Any], *, now: Optional[datetime] = None) -> bool:
    return not claim_is_active(ticket, now=now)


def _append_claim_audit(
    ticket: Dict[str, Any],
    event: str,
    actor_id: str,
    detail: str = "",
) -> list:
    rows = list(ticket.get("claim_audit") or [])
    rows.append(
        {
            "at": _utcnow_iso(),
            "event": event,
            "by": (actor_id or "").strip(),
            "detail": (detail or "").strip(),
        }
    )
    if len(rows) > CLAIM_AUDIT_MAX:
        rows = rows[-CLAIM_AUDIT_MAX:]
    return rows


def _conflict_message(claimed_by: str, expires_at: str) -> str:
    raw = (expires_at or "").strip()
    expiry = ""
    if raw:
        dt = parse_claim_time(raw)
        if dt:
            expiry = dt.strftime("%H:%M UTC")
    holder = claimed_by or "another agent"
    return f"Card already claimed by {holder}{f' until {expiry}' if expiry else ''}"


def _claim_assignee(claimer_id: str, explicit: Any = None) -> Dict[str, str]:
    if explicit is not None and explicit != "":
        parsed = normalize_actor(explicit, required=False)
        if parsed:
            return parsed
    parsed = parse_assignee_input(claimer_id)
    if parsed:
        return parsed
    return {
        "type": "agent",
        "id": (claimer_id or "agent").strip().lower() or "agent",
        "display_name": (claimer_id or "Agent").strip() or "Agent",
    }


def compute_claim_updates(
    ticket: Dict[str, Any],
    *,
    claimer_id: str,
    assignee: Optional[Dict[str, str]],
    ttl_seconds: int,
    now: Optional[datetime] = None,
    overtake_non_privileged: bool = False,
) -> Tuple[Dict[str, Any], str]:
    moment = now or _utcnow()
    holder = str(ticket.get("claimed_by") or "").strip()
    expires = parse_claim_time(ticket.get("claim_expires_at"))
    active = bool(holder and expires and moment < expires)
    claimer = (claimer_id or "").strip().lower()
    if not claimer:
        raise TicketClaimError("claimer_id is required")

    overtaking = False
    if active and holder.lower() != claimer:
        # AI column runs must take over Outside Agent leases: comment/update
        # auto-claim before the status move would otherwise skip Cursor.
        if overtake_non_privileged and not is_privileged_claimer(holder):
            overtaking = True
        else:
            raise TicketClaimConflict(
                _conflict_message(holder, ticket.get("claim_expires_at") or ""),
                claimed_by=holder,
                claim_expires_at=str(ticket.get("claim_expires_at") or ""),
            )

    prev_holder = ""
    detail = ""
    if overtaking:
        prev_holder = holder
        event = "automation_claim_overtake"
        detail = f"previous={prev_holder}"
    elif active and holder.lower() == claimer:
        event = "claim_refresh"
        detail = f"ttl={ttl_seconds}s"
    elif holder and expires and moment >= expires:
        prev_holder = holder
        event = "expired_claim_overtake"
        detail = f"previous={prev_holder}"
    else:
        event = "claim"
        detail = f"ttl={ttl_seconds}s"

    new_expires = moment + timedelta(seconds=max(1, int(ttl_seconds)))
    version = int(ticket.get("claim_lock_version") or 0) + 1
    audit = _append_claim_audit(
        ticket,
        event,
        claimer,
        detail=detail,
    )
    updates = {
        "claimed_by": claimer,
        "claimed_at": moment.isoformat(),
        "claim_expires_at": new_expires.isoformat(),
        "claim_lock_version": version,
        "claim_audit": audit,
        "updated_at": _utcnow_iso(),
    }
    if assignee is not None:
        updates["assignee"] = assignee
    return updates, event


def compute_release_updates(
    ticket: Dict[str, Any],
    *,
    caller_id: str,
    force: bool = False,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    moment = now or _utcnow()
    holder = str(ticket.get("claimed_by") or "").strip()
    caller = (caller_id or "").strip().lower()
    if not holder:
        return {
            "claimed_by": "",
            "claimed_at": "",
            "claim_expires_at": "",
            "updated_at": _utcnow_iso(),
        }
    expires = parse_claim_time(ticket.get("claim_expires_at"))
    active = bool(expires and moment < expires)
    if active and not force and holder.lower() != caller:
        raise TicketClaimError(
            f"Only {holder} can release this claim (active until {ticket.get('claim_expires_at')})"
        )
    event = "force_release" if force and active and holder.lower() != caller else "release"
    audit = _append_claim_audit(ticket, event, caller or holder, detail=holder)
    return {
        "claimed_by": "",
        "claimed_at": "",
        "claim_expires_at": "",
        "claim_audit": audit,
        "updated_at": _utcnow_iso(),
    }


def compute_heartbeat_updates(
    ticket: Dict[str, Any],
    *,
    caller_id: str,
    extend_by_seconds: int,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    moment = now or _utcnow()
    holder = str(ticket.get("claimed_by") or "").strip()
    caller = (caller_id or "").strip().lower()
    if not holder or not claim_is_active(ticket, now=moment):
        raise TicketClaimError("No active claim on this card")
    if holder.lower() != caller:
        raise TicketClaimError(f"Only {holder} can heartbeat this claim")
    new_expires = moment + timedelta(seconds=max(1, int(extend_by_seconds)))
    audit = _append_claim_audit(
        ticket,
        "heartbeat",
        caller,
        detail=f"extend={extend_by_seconds}s",
    )
    return {
        "claim_expires_at": new_expires.isoformat(),
        "claim_audit": audit,
        "updated_at": _utcnow_iso(),
    }


def clear_claim_field_updates(ticket: Dict[str, Any], *, reason: str = "status_change") -> Dict[str, Any]:
    if not str(ticket.get("claimed_by") or "").strip():
        return {}
    audit = _append_claim_audit(ticket, "auto_release", str(ticket.get("claimed_by") or ""), detail=reason)
    return {
        "claimed_by": "",
        "claimed_at": "",
        "claim_expires_at": "",
        "claim_audit": audit,
        "updated_at": _utcnow_iso(),
    }


def actor_from_gateway_agent(agent: Dict[str, Any]) -> Dict[str, str]:
    return agent_actor_from_gateway(agent)


@contextmanager
def bound_gateway_agent(agent: Optional[Dict[str, Any]]) -> Iterator[None]:
    """Remember the gateway agent across the nested tool request."""
    if not isinstance(agent, dict) or not (agent.get("id") or agent.get("name")):
        yield
        return
    token = _GATEWAY_AGENT.set(agent)
    try:
        yield
    finally:
        _GATEWAY_AGENT.reset(token)


def bind_request_gateway_agent() -> None:
    """Copy the dispatching gateway agent onto flask.g for this request."""
    agent = _GATEWAY_AGENT.get()
    if not isinstance(agent, dict):
        return
    try:
        from flask import g, has_request_context

        if has_request_context():
            g.gateway_agent = agent
    except Exception:
        return


def resolve_claim_actor(
    *,
    explicit: Any = None,
    fallback_id: str = "",
) -> Tuple[str, Dict[str, str]]:
    if explicit is not None and str(explicit).strip():
        assignee = _claim_assignee(str(explicit).strip(), explicit)
        claimer_id = str(assignee.get("id") or "").strip().lower()
        return claimer_id, assignee
    try:
        from flask import g, has_request_context, request

        if has_request_context():
            header = actor_from_header(request.headers.get(ACTOR_HEADER))
            if header:
                claimer_id = str(header.get("id") or "").strip().lower()
                return claimer_id, header
            agent = getattr(g, "gateway_agent", None)
            if isinstance(agent, dict) and (agent.get("id") or agent.get("name")):
                gateway_actor = actor_from_gateway_agent(agent)
                claimer_id = str(gateway_actor.get("id") or "").strip().lower()
                if claimer_id:
                    return claimer_id, gateway_actor
    except Exception:
        pass
    fallback = (fallback_id or "").strip().lower()
    if fallback:
        assignee = _claim_assignee(fallback)
        return fallback, assignee
    raise TicketClaimError("Could not resolve claiming agent (set X-Bigas-Actor or claimer_id)")


class TicketClaimService:
    """High-level claim/release API backed by the ticket store."""

    def __init__(self) -> None:
        from bigas.tickets.store import get_ticket_store

        self._store = get_ticket_store()

    def claim(
        self,
        issue_key: str,
        *,
        claimer_id: str,
        assignee: Optional[Dict[str, str]] = None,
        ttl_seconds: Optional[int] = None,
        keep_assignee: bool = True,
        overtake_non_privileged: bool = False,
    ) -> Dict[str, Any]:
        """Take the Implementer lease. Never overwrites Owner (``assignee``).

        ``assignee`` / ``keep_assignee`` are accepted for call-site compatibility
        but claims always leave Owner unchanged. Set Owner via create/update.
        """
        key = (issue_key or "").strip().upper()
        if not key:
            raise TicketClaimError("issue_key is required")
        existing = self._store.get_ticket_by_key(key)
        if existing is None:
            raise TicketClaimError(f"Ticket {key} not found")
        guard_outside_agent_claim(existing, claimer_id)
        ttl = ttl_seconds if ttl_seconds is not None else default_claim_ttl_seconds()
        _ = (assignee, keep_assignee)  # Owner is separate from Implementer claim
        ticket = self._store.claim_ticket(
            key,
            claimer_id=claimer_id,
            assignee=None,
            ttl_seconds=ttl,
            overtake_non_privileged=overtake_non_privileged,
        )
        if ticket is None:
            raise TicketClaimError(f"Ticket {key} not found")
        return ticket

    def release(
        self,
        issue_key: str,
        *,
        caller_id: str,
        force: bool = False,
    ) -> Dict[str, Any]:
        key = (issue_key or "").strip().upper()
        if not key:
            raise TicketClaimError("issue_key is required")
        ticket = self._store.release_ticket(key, caller_id=caller_id, force=force)
        if ticket is None:
            raise TicketClaimError(f"Ticket {key} not found")
        return ticket

    def heartbeat(
        self,
        issue_key: str,
        *,
        caller_id: str,
        extend_by_seconds: Optional[int] = None,
    ) -> Dict[str, Any]:
        key = (issue_key or "").strip().upper()
        if not key:
            raise TicketClaimError("issue_key is required")
        extend = extend_by_seconds if extend_by_seconds is not None else default_claim_ttl_seconds()
        ticket = self._store.heartbeat_ticket(
            key,
            caller_id=caller_id,
            extend_by_seconds=extend,
        )
        if ticket is None:
            raise TicketClaimError(f"Ticket {key} not found")
        return ticket


def is_privileged_claimer(claimer_id: str) -> bool:
    """Owner credentials and internal automation may claim during an active Cursor run."""
    claimer = (claimer_id or "").strip().lower()
    if not claimer:
        return False
    if claimer == INTERNAL_AUTOMATION_AGENT:
        return True
    if claimer == "owner-key" or claimer.startswith("owner-oauth:") or claimer.startswith("owner-"):
        return True
    return False


def claim_display_name(claimed_by: str, *, ticket: Optional[Dict[str, Any]] = None) -> str:
    """Human-readable claim badge label for board / API."""
    holder = (claimed_by or "").strip()
    if not holder:
        return ""
    known = CLAIM_DISPLAY_LABELS.get(holder.lower())
    if known:
        return known
    if holder.lower().startswith("owner-oauth:"):
        return "Owner"
    if ticket:
        assignee = ticket.get("assignee") if isinstance(ticket.get("assignee"), dict) else {}
        if str(assignee.get("id") or "").strip().lower() == holder.lower():
            display = str(assignee.get("display_name") or "").strip()
            if display:
                return display
    return holder.replace("-", " ").replace("_", " ").strip().title() or holder


def implement_cursor_still_running(result: Optional[Dict[str, Any]]) -> bool:
    """True when ImplementHandler returned while the Cursor cloud agent is still working."""
    if not isinstance(result, dict):
        return False
    agent_url = str(result.get("agent_url") or "").strip()
    agent_id = str(result.get("agent_id") or "").strip()
    if not agent_url and not agent_id:
        return False
    outcome = result.get("outcome")
    if not isinstance(outcome, dict) or not outcome:
        # Launched, but sync-wait timed out without a classified outcome.
        return True
    if str(outcome.get("pr_url") or "").strip():
        return False
    kind = str(outcome.get("kind") or "").strip().lower()
    if kind in _TERMINAL_IMPLEMENT_KINDS:
        return False
    status = str(outcome.get("status") or "").strip().upper()
    if status in _TERMINAL_IMPLEMENT_STATUSES:
        return False
    return True


def ticket_has_active_implement_run(ticket: Optional[Dict[str, Any]]) -> bool:
    """Board still shows an unfinished Cursor implement (In Progress + agent, no PR)."""
    if not ticket:
        return False
    from bigas.tickets.review import infer_agent_url

    if not infer_agent_url(ticket):
        return False
    status = str(ticket.get("status") or "").strip().lower()
    if "in progress" not in status:
        return False
    review = ticket.get("review") if isinstance(ticket.get("review"), dict) else {}
    if str(review.get("pr_url") or "").strip():
        return False
    if str(ticket.get("pr_created_at") or "").strip():
        return False
    return True


def _implement_result_failed(result: Optional[Dict[str, Any]]) -> bool:
    """True when this handler result is a crash or an explicit failure.

    An exception leaves ``result`` as ``{}``. A payload with ``ok`` false or
    ``error`` set is a failed run even if it still carries an agent URL.
    """
    if not isinstance(result, dict) or not result:
        return True
    if result.get("ok") is False:
        return True
    if str(result.get("error") or "").strip():
        return True
    return False


def should_hold_implement_claim(
    result: Optional[Dict[str, Any]] = None,
) -> bool:
    """Hold the worker claim only when this result shows Cursor still running.

    A failed or empty result must not extend the claim from a leftover agent
    URL already stored on the card.
    """
    if _implement_result_failed(result):
        return False
    return implement_cursor_still_running(result)


def guard_outside_agent_claim(ticket: Dict[str, Any], claimer_id: str) -> None:
    """Outside Agents may not claim a card while the implement worker still holds it.

    A leftover agent URL after force-release, claim expiry, or a finished run
    (including one that ended without a pull request) is not an active lock.
    """
    claimer = (claimer_id or "").strip().lower()
    if is_privileged_claimer(claimer):
        return
    holder = str(ticket.get("claimed_by") or "").strip().lower()
    if holder and holder == claimer and claim_is_active(ticket):
        return
    if not (claim_is_active(ticket) and holder == INTERNAL_AUTOMATION_AGENT):
        return
    if not ticket_has_active_implement_run(ticket):
        return
    from bigas.tickets.review import infer_agent_url

    url = infer_agent_url(ticket) or "Cursor agent"
    raise TicketClaimConflict(
        (
            f"Cursor implement is still running on this card ({url}). "
            "Outside agents cannot claim it until the run finishes or the owner force-releases."
        ),
        claimed_by=holder or INTERNAL_AUTOMATION_AGENT,
        claim_expires_at=str(ticket.get("claim_expires_at") or ""),
    )


def current_gateway_agent() -> Optional[Dict[str, Any]]:
    """Gateway agent bound for this MCP tool dispatch, if any."""
    try:
        from flask import g, has_request_context

        if not has_request_context():
            return None
        agent = getattr(g, "gateway_agent", None)
        if isinstance(agent, dict) and (agent.get("id") or agent.get("name")):
            return agent
    except Exception:
        return None
    return None


def is_outside_gateway_agent(agent: Optional[Dict[str, Any]]) -> bool:
    """True for limited Outside Agents (not owner credentials)."""
    if not isinstance(agent, dict):
        return False
    kind = str(agent.get("kind") or "").strip().lower()
    if kind == "owner":
        return False
    agent_id = str(agent.get("id") or "").strip().lower()
    if not agent_id or is_privileged_claimer(agent_id):
        return False
    return True


def outside_agent_assignee_if_needed(
    explicit_assignee: Optional[Dict[str, str]] = None,
) -> Optional[Dict[str, str]]:
    """Default Owner (assignee) for create_ticket when an Outside Agent omits owner."""
    if explicit_assignee is not None:
        return explicit_assignee
    agent = current_gateway_agent()
    if not is_outside_gateway_agent(agent):
        return None
    return agent_actor_from_gateway(agent)


def ticket_owner_is_empty(ticket: Optional[Dict[str, Any]]) -> bool:
    if not ticket:
        return True
    assignee = ticket.get("assignee")
    if not isinstance(assignee, dict):
        return True
    return not str(assignee.get("id") or "").strip()


def outside_agent_card_write_updates(
    ticket: Dict[str, Any],
    *,
    agent_id: str,
    assignee: Any,
) -> Dict[str, Any]:
    """Field updates for an Outside Agent card write, applied inside the store lock.

    Raises ``TicketClaimConflict`` when another Implementer holds the lease.
    Returns an assignee write only when Owner is empty; otherwise ``{}``.
    """
    agent = (agent_id or "").strip().lower()
    if claim_is_active(ticket):
        holder = str(ticket.get("claimed_by") or "").strip().lower()
        if holder and holder != agent:
            guard_outside_agent_claim(ticket, agent)
            raise TicketClaimConflict(
                _conflict_message(holder, ticket.get("claim_expires_at") or ""),
                claimed_by=holder,
                claim_expires_at=str(ticket.get("claim_expires_at") or ""),
            )
    if not ticket_owner_is_empty(ticket):
        return {}
    owner = parse_assignee_input(assignee)
    if not owner:
        return {}
    return {"assignee": owner, "updated_at": _utcnow_iso()}


def ensure_outside_agent_card_write(issue_key: str) -> Optional[Dict[str, Any]]:
    """Gate Outside Agent update/comment: block concurrent Implementers; set Owner if empty.

    Does **not** take an Implementer claim. Owner drives the pipeline without a lease.
    Claim only for research / plan / implement via ``claim_ticket`` or AI automation.

    The claim check and the empty-Owner write run in one store lock (memory) or
    Firestore transaction, so a concurrent claim or a second writer cannot slip
    between the read and the assignee update.

    - No gateway agent / owner / privileged → no-op (returns None).
    - Active claim held by someone else → ``TicketClaimConflict`` (409).
    - Owner empty → set Owner to this agent (no lease).
    - Otherwise return the ticket unchanged.
    """
    agent = current_gateway_agent()
    if not is_outside_gateway_agent(agent):
        return None
    agent_id = str(agent.get("id") or "").strip().lower()
    if not agent_id:
        return None
    key = (issue_key or "").strip().upper()
    if not key:
        raise TicketClaimError("issue_key is required")

    from bigas.tickets.store import get_ticket_store

    updated = get_ticket_store().apply_outside_agent_card_write(
        key,
        agent_id=agent_id,
        assignee=agent_actor_from_gateway(agent),
    )
    if updated is None:
        raise TicketClaimError(f"Ticket {key} not found")
    return updated


def ensure_outside_agent_card_claim(issue_key: str) -> Optional[Dict[str, Any]]:
    """Deprecated alias for :func:`ensure_outside_agent_card_write` (no longer claims)."""
    return ensure_outside_agent_card_write(issue_key)


def try_automation_claim(
    issue_key: str,
    *,
    agent_id: str = INTERNAL_AUTOMATION_AGENT,
) -> Tuple[bool, str]:
    """Claim a card for an internal AI pipeline step. Returns (ok, reason).

    Takes the Implementer lease without changing Owner. Overtakes leftover
    Outside Agent leases so Cursor still starts. An owner credential lease
    still conflicts. Refreshing this worker's own lease is ok.
    """
    try:
        TicketClaimService().claim(
            issue_key,
            claimer_id=agent_id,
            overtake_non_privileged=True,
        )
        return True, ""
    except TicketClaimConflict as exc:
        return False, str(exc)
    except TicketClaimError as exc:
        return False, str(exc)
    except Exception as exc:
        # Never let claim plumbing crash the AI column (no agent + no comment).
        logger.exception("Automation claim failed for %s", issue_key)
        return False, f"claim error: {exc}"


def finish_automation_claim(
    issue_key: str,
    *,
    agent_id: str = INTERNAL_AUTOMATION_AGENT,
) -> None:
    try:
        TicketClaimService().release(issue_key, caller_id=agent_id, force=False)
    except Exception:
        pass


def complete_automation_claim(
    issue_key: str,
    *,
    handler: str = "",
    result: Optional[Dict[str, Any]] = None,
    agent_id: str = INTERNAL_AUTOMATION_AGENT,
) -> str:
    """Release after Research/Design, or hold/heartbeat when Implement is still running.

    Returns ``held`` when the claim TTL was extended, ``released`` when the
    claim was dropped, or ``unextended`` when a hold was required but the
    heartbeat did not persist. Never raises.
    """
    handler_key = (handler or "").strip().lower()
    is_implement = handler_key in {"implement", "implementation"}
    if is_implement and should_hold_implement_claim(result):
        try:
            TicketClaimService().heartbeat(issue_key, caller_id=agent_id)
        except Exception:
            logger.exception(
                "Failed to heartbeat implement claim for %s; TTL was not extended",
                issue_key,
            )
            return "unextended"
        logger.info(
            "Holding implement claim on %s while Cursor agent is still running",
            issue_key,
        )
        return "held"
    finish_automation_claim(issue_key, agent_id=agent_id)
    return "released"
