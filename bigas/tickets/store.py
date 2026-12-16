"""Persistence for internal Kanban boards and tickets."""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from bigas.okr.model import (
    merge_key_results_progress,
    normalize_key_results,
    promote_objective_type,
)
from bigas.portfolio import ISSUE_KEY_RE as _ISSUE_KEY_RE
from bigas.portfolio import issue_number_from_key, project_key_from_issue_key
from bigas.tickets.constants import ISSUE_TYPES, columns_for_board, is_valid_status, normalize_issue_type
from bigas.tickets.cycle_time import (
    DESIGN_AI_STATUS,
    DESIGN_APPROVAL_STATUS,
    DESCRIPTION_APPROVAL_STATUS,
    RESEARCH_AI_STATUS,
    is_final_approval_status,
    is_in_progress_status,
)
from bigas import firestore_cache as fc
from bigas.tickets.actors import (
    normalize_actor,
    normalize_ticket_actors,
    parse_assignee_input,
    request_creation_reporter,
)
from bigas.tickets.labels import has_marketing, normalize_labels, resolve_ticket_labels


def _is_epic_ticket(ticket: Optional[Dict[str, Any]]) -> bool:
    return str((ticket or {}).get("issue_type") or "").strip().title() == "Epic"


_GOAL_ISSUE_TYPES = ISSUE_TYPES


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _public_ticket(ticket: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not ticket:
        return None
    return normalize_ticket_actors(dict(ticket))


def normalize_updated_since(value: Optional[str]) -> Optional[str]:
    """Return an ISO timestamp for an incremental ticket query, or None.

    None means the caller should read the whole board. Invalid values are
    dropped so a bad cursor cannot turn into an unbounded or failing query.
    """
    text = (value or "").strip()
    if not text or len(text) > 40:
        return None
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return text


def _board_prefix(project_key: Optional[str]) -> str:
    if project_key:
        return project_key.strip().upper()
    return "PERS"


def _apply_legacy_board_name_migrations(
    *,
    user_id: str,
    by_project: Dict[str, Dict[str, Any]],
    update_board,
) -> None:
    from bigas.portfolio import board_name_migration_target, known_project_keys

    for key in known_project_keys():
        norm_key = (key or "").strip().upper()
        board = by_project.get(norm_key)
        if not board:
            continue
        new_name = board_name_migration_target(norm_key, board.get("name"))
        if not new_name:
            continue
        update_board(board["board_id"], user_id=user_id, name=new_name)


def _make_comment(
    body: str,
    *,
    author_name: Optional[str] = None,
    author_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    text = (body or "").strip()
    if not text:
        return None
    comment: Dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "body": text,
        "created_at": _utcnow_iso(),
    }
    name = (author_name or "").strip()
    if name:
        comment["author_name"] = name
    uid = (author_id or "").strip()
    if uid:
        comment["author_id"] = uid
    return comment


def _compose_ticket(
    *,
    ticket_id: str,
    board_id: str,
    key: str,
    title: str,
    description: str,
    status: str,
    issue_type: str,
    assignee: Optional[Dict[str, Any]],
    reporter: Dict[str, Any],
    fix_version: Optional[str],
    labels: List[str],
    parent_key: Optional[str],
    parent_kr_id: Optional[str],
    kr_link_source: Optional[str],
    thread_id: Optional[str],
    project_key: Optional[str],
    key_results: Optional[List[Dict[str, Any]]],
    okr_cycle: Optional[str],
    okr_owner: Optional[str],
    okr_briefing: Optional[str],
    okr_phase: Optional[str],
    now: str,
) -> Dict[str, Any]:
    normalized = normalize_labels(labels)
    itype = promote_objective_type(issue_type, normalized)
    return {
        "ticket_id": ticket_id,
        "board_id": board_id,
        "key": key,
        "title": title,
        "description": description,
        "status": status,
        "issue_type": itype,
        "assignee": assignee,
        "reporter": reporter,
        "fix_version": fix_version,
        "labels": normalized,
        "marketing": has_marketing(normalized),
        "parent_key": parent_key,
        "parent_kr_id": parent_kr_id,
        "kr_link_source": (kr_link_source or "").strip().lower() or None,
        "thread_id": thread_id,
        "key_results": normalize_key_results(key_results),
        "okr_cycle": (okr_cycle or "").strip() or None,
        "okr_owner": (okr_owner or "").strip() or None,
        "okr_briefing": (okr_briefing or "").strip(),
        "okr_phase": (okr_phase or "").strip(),
        "comments": [],
        "attachments": [],
        "agent_url": "",
        "agent_id": "",
        "review": {"pr_url": "", "pr_title": "", "items": []},
        "done_processed": False,
        "up_next": False,
        "project_key": project_key,
        "created_at": now,
        "updated_at": now,
        "done_at": now if status == "Done" else "",
        "in_progress_at": now if is_in_progress_status(status) else "",
        "pr_created_at": "",
        "pr_merged_at": "",
        "research_started_at": now if status == RESEARCH_AI_STATUS else "",
        "research_finished_at": "",
        "design_started_at": now if status == DESIGN_AI_STATUS else "",
        "design_finished_at": "",
    }


def _prepare_ticket_values(
    board: Dict[str, Any],
    *,
    title: str,
    description: str = "",
    status: str = "To Do",
    issue_type: str = "Task",
    assignee: Any = None,
    reporter: Any = None,
    fix_version: Optional[str] = None,
    marketing: bool = False,
    labels: Optional[List[Any]] = None,
    parent_key: Optional[str] = None,
    parent_kr_id: Optional[str] = None,
    thread_id: Optional[str] = None,
    key_results: Optional[List[Any]] = None,
    okr_cycle: Optional[str] = None,
    okr_owner: Optional[str] = None,
    okr_briefing: Optional[str] = None,
    okr_phase: Optional[str] = None,
) -> Dict[str, Any]:
    proj = board.get("project_key")
    cols = columns_for_board(project_key=proj)
    st = (status or cols[0]).strip()
    if st not in cols:
        st = cols[0]
    summary = (title or "").strip()
    if not summary:
        raise ValueError("title is required")
    itype = normalize_issue_type(issue_type)
    if itype not in _GOAL_ISSUE_TYPES:
        itype = "Task"
    labels_norm = normalize_labels(labels, marketing=bool(marketing))
    itype = promote_objective_type(itype, labels_norm)
    parent = (parent_key or "").strip().upper() or None
    if parent and not _ISSUE_KEY_RE.match(parent):
        parent = None
    kr_id = (parent_kr_id or "").strip() or None
    return {
        "title": summary,
        "description": (description or "").strip(),
        "status": st,
        "issue_type": itype,
        "assignee": parse_assignee_input(assignee),
        "reporter": normalize_actor(reporter or request_creation_reporter(), required=True),
        "fix_version": (fix_version or "").strip() or None,
        "labels": labels_norm,
        "parent_key": parent,
        "parent_kr_id": kr_id,
        "kr_link_source": None,
        "thread_id": (thread_id or "").strip() or None,
        "project_key": proj,
        "key_results": normalize_key_results(key_results),
        "okr_cycle": (okr_cycle or "").strip() or None,
        "okr_owner": (okr_owner or "").strip() or None,
        "okr_briefing": (okr_briefing or "").strip(),
        "okr_phase": (okr_phase or "").strip(),
    }


def _apply_ticket_field_updates(
    ticket: Dict[str, Any],
    fields: Dict[str, Any],
    *,
    project_key: Optional[str],
) -> Dict[str, Any]:
    updates: Dict[str, Any] = {}
    allowed = {
        "title",
        "description",
        "status",
        "issue_type",
        "assignee",
        "reporter",
        "fix_version",
        "thread_id",
        "marketing",
        "labels",
        "parent_key",
        "parent_kr_id",
        "kr_link_source",
        "key_results",
        "okr_cycle",
        "okr_owner",
        "okr_briefing",
        "okr_phase",
        "okr_next_steps",
        "created_at",
        "updated_at",
        "done_processed",
        "up_next",
        "agent_url",
        "agent_id",
        "review",
        "impact_score",
        "okr_impact_score",
        "predicted_effect",
        "okr_predicted_effect",
        "verdict",
        "okr_verdict",
        "impact_review",
        "okr_metric",
        "metric",
        "target_kr",
        "okr_learning_log",
        "done_at",
        "in_progress_at",
        "pr_created_at",
        "pr_merged_at",
        "cycle_stamps_verified_at",
        "research_started_at",
        "research_finished_at",
        "design_started_at",
        "design_finished_at",
    }
    for key, value in fields.items():
        if key not in allowed:
            continue
        if key == "status":
            st = (value or "").strip()
            if not is_valid_status(st, project_key=project_key):
                continue
            from bigas.okr.model import objective_terminal_block_reason

            incoming_krs = fields.get("key_results")
            if incoming_krs is not None:
                incoming_krs = normalize_key_results(incoming_krs)
            blocked = objective_terminal_block_reason(
                ticket, st, key_results=incoming_krs
            )
            if blocked:
                raise ValueError(blocked)
            updates["status"] = st
            old_status = (ticket.get("status") or "").strip()
            if st == "Done" and old_status != "Done":
                updates["done_at"] = _utcnow_iso()
            elif st != "Done" and old_status == "Done":
                updates["done_at"] = ""
            # First entry into In Progress wins; re-entry does not reset the stamp.
            if (
                is_in_progress_status(st)
                and not is_in_progress_status(old_status)
                and not str(ticket.get("in_progress_at") or "").strip()
                and "in_progress_at" not in fields
            ):
                updates["in_progress_at"] = _utcnow_iso()
            if (
                is_final_approval_status(st)
                and not is_final_approval_status(old_status)
                and not str(ticket.get("pr_merged_at") or "").strip()
                and "pr_merged_at" not in fields
            ):
                updates["pr_merged_at"] = _utcnow_iso()
            # Research / Design stage wall clocks (first enter / first leave).
            if (
                st == RESEARCH_AI_STATUS
                and old_status != RESEARCH_AI_STATUS
                and not str(ticket.get("research_started_at") or "").strip()
                and "research_started_at" not in fields
            ):
                updates["research_started_at"] = _utcnow_iso()
            if (
                st == DESCRIPTION_APPROVAL_STATUS
                and old_status == RESEARCH_AI_STATUS
                and not str(ticket.get("research_finished_at") or "").strip()
                and "research_finished_at" not in fields
            ):
                updates["research_finished_at"] = _utcnow_iso()
            if (
                st == DESIGN_AI_STATUS
                and old_status != DESIGN_AI_STATUS
                and not str(ticket.get("design_started_at") or "").strip()
                and "design_started_at" not in fields
            ):
                updates["design_started_at"] = _utcnow_iso()
            if (
                st == DESIGN_APPROVAL_STATUS
                and old_status == DESIGN_AI_STATUS
                and not str(ticket.get("design_finished_at") or "").strip()
                and "design_finished_at" not in fields
            ):
                updates["design_finished_at"] = _utcnow_iso()
            # Up next queue ends once the card reaches Final approval or Done.
            if (is_final_approval_status(st) or st == "Done") and ticket.get("up_next"):
                updates["up_next"] = False
            merged_status_ticket = {**ticket, **updates}
            if (
                (st == "Done" or is_final_approval_status(st))
                and str(merged_status_ticket.get("claimed_by") or "").strip()
            ):
                from bigas.tickets.claims import clear_claim_field_updates

                updates.update(clear_claim_field_updates(merged_status_ticket))
        elif key == "title":
            title = (value or "").strip()
            if title:
                updates["title"] = title
        elif key == "description":
            updates["description"] = str(value or "")
        elif key == "assignee":
            updates["assignee"] = parse_assignee_input(value)
        elif key == "reporter":
            normalized = normalize_actor(value, required=False)
            if normalized:
                updates["reporter"] = normalized
        elif key == "fix_version":
            updates["fix_version"] = (value or "").strip() or None
        elif key == "thread_id":
            updates["thread_id"] = (value or "").strip() or None
        elif key == "parent_key":
            pk = (value or "").strip().upper() or None
            updates["parent_key"] = pk if pk and _ISSUE_KEY_RE.match(pk) else None
        elif key == "parent_kr_id":
            updates["parent_kr_id"] = (value or "").strip() or None
        elif key == "kr_link_source":
            src = (value or "").strip().lower()
            if src in {"ai", "manual"}:
                updates["kr_link_source"] = src
            elif src in {"", "none", "null"}:
                updates["kr_link_source"] = None
        elif key == "key_results":
            incoming = normalize_key_results(value)
            previous = normalize_key_results(ticket.get("key_results"))
            updates["key_results"] = merge_key_results_progress(previous, incoming)
        elif key == "okr_cycle":
            updates["okr_cycle"] = (value or "").strip() or None
        elif key == "okr_owner":
            updates["okr_owner"] = (value or "").strip() or None
        elif key == "okr_briefing":
            updates["okr_briefing"] = str(value or "")
        elif key == "okr_phase":
            updates["okr_phase"] = (value or "").strip()
        elif key == "okr_next_steps":
            from bigas.okr.plan import normalize_okr_next_steps

            updates["okr_next_steps"] = normalize_okr_next_steps(value)
        elif key == "created_at":
            stamp = str(value or "").strip()
            if stamp:
                updates["created_at"] = stamp
        elif key == "done_processed":
            updates["done_processed"] = bool(value)
        elif key == "up_next":
            updates["up_next"] = bool(value)
        elif key == "agent_url":
            updates["agent_url"] = str(value or "").strip()
        elif key == "agent_id":
            updates["agent_id"] = str(value or "").strip()
        elif key == "review":
            from bigas.tickets.review import normalize_review

            updates["review"] = normalize_review(value)
        elif key in {"impact_score", "okr_impact_score"}:
            try:
                updates[key] = float(value)
            except (TypeError, ValueError):
                continue
        elif key in {"predicted_effect", "okr_predicted_effect"}:
            updates[key] = str(value or "").strip()
        elif key in {"verdict", "okr_verdict"}:
            updates[key] = str(value or "").strip().lower()
        elif key == "impact_review":
            from bigas.okr.impact_review import normalize_impact_review

            norm = normalize_impact_review(value)
            if norm:
                updates["impact_review"] = norm
        elif key in {"okr_metric", "metric"}:
            text = str(value or "").strip()[:240]
            if text:
                updates["okr_metric"] = text
        elif key == "target_kr":
            updates["target_kr"] = (value or "").strip() or None
        elif key == "okr_learning_log":
            from bigas.okr.learning_log import normalize_learning_log

            updates["okr_learning_log"] = normalize_learning_log(value)
        elif key == "done_at":
            stamp = str(value or "").strip()
            updates["done_at"] = stamp
        elif key == "updated_at":
            stamp = str(value or "").strip()
            if stamp:
                updates["updated_at"] = stamp
        elif key in {
            "in_progress_at",
            "pr_created_at",
            "pr_merged_at",
            "cycle_stamps_verified_at",
            "research_started_at",
            "research_finished_at",
            "design_started_at",
            "design_finished_at",
        }:
            # Explicit writes win (tests / rare backfills). Empty clears.
            updates[key] = str(value or "").strip()
        elif key == "issue_type":
            itype = normalize_issue_type(value)
            if itype in _GOAL_ISSUE_TYPES:
                updates["issue_type"] = itype
    if "labels" in fields or "marketing" in fields:
        current = fields["labels"] if "labels" in fields else resolve_ticket_labels(ticket)
        marketing_flag = bool(fields["marketing"]) if "marketing" in fields else has_marketing(current)
        labels = normalize_labels(current, marketing=marketing_flag)
        if "marketing" in fields and not fields["marketing"]:
            labels = [item for item in labels if item != "marketing"]
        existing_labels = resolve_ticket_labels(ticket)
        if labels != existing_labels:
            updates["labels"] = labels
            updates["marketing"] = has_marketing(labels)
    merged_type = updates.get("issue_type") or ticket.get("issue_type") or "Task"
    merged_labels = updates.get("labels") if "labels" in updates else resolve_ticket_labels(ticket)
    promoted = promote_objective_type(merged_type, merged_labels)
    if promoted != (ticket.get("issue_type") or "Task") or "issue_type" in updates:
        updates["issue_type"] = promoted
    # A later stamp rewrite needs a fresh GitHub check. Keep a verification
    # written in this same update.
    stamps_changed = False
    for stamp_key in ("pr_created_at", "pr_merged_at"):
        if stamp_key not in updates:
            continue
        if str(updates.get(stamp_key) or "").strip() != str(ticket.get(stamp_key) or "").strip():
            stamps_changed = True
            break
    if (
        stamps_changed
        and "cycle_stamps_verified_at" not in fields
        and str(ticket.get("cycle_stamps_verified_at") or "").strip()
    ):
        updates["cycle_stamps_verified_at"] = ""
    return updates


def _key_number(key: str, prefix: str) -> Optional[int]:
    return issue_number_from_key(key, prefix)


class MemoryTicketStore:
    """Thread-safe in-memory store for boards and tickets."""

    def __init__(self, documents: Optional[Any] = None) -> None:
        from bigas.tickets.doc_persistence import DictTicketStorage, DocumentTicketStorage

        self._lock = threading.RLock()
        if documents is None:
            self._s: Any = DictTicketStorage()
        else:
            self._s = DocumentTicketStorage(documents)

    @property
    def _boards(self) -> Dict[str, Dict[str, Any]]:
        inner = getattr(self._s, "_boards", None)
        if inner is not None:
            return inner
        raise AttributeError("_boards is only available for in-process DictTicketStorage")

    @property
    def _tickets(self) -> Dict[str, Dict[str, Any]]:
        inner = getattr(self._s, "_tickets", None)
        if inner is not None:
            return inner
        raise AttributeError("_tickets is only available for in-process DictTicketStorage")

    @property
    def _key_index(self) -> Dict[str, str]:
        inner = getattr(self._s, "_key_index", None)
        if inner is not None:
            return inner
        raise AttributeError("_key_index is only available for in-process DictTicketStorage")

    @property
    def _counters(self) -> Dict[str, int]:
        inner = getattr(self._s, "_counters", None)
        if inner is not None:
            return inner
        raise AttributeError("_counters is only available for in-process DictTicketStorage")

    def _allocate_key(self, board: Dict[str, Any], requested: Optional[str] = None) -> str:
        display = (requested or "").strip().upper()
        prefix = _board_prefix(board.get("project_key"))
        with self._lock:
            if display:
                if not _ISSUE_KEY_RE.match(display):
                    raise ValueError(f"invalid key {requested!r}")
                if self._s.key_in_index(display):
                    raise ValueError(f"key {display} already exists")
                number = _key_number(display, prefix)
                if number is not None:
                    self._s.counter_put(prefix, max(self._s.counter_get(prefix), number))
                self._s.key_index_put(display, "")
                return display
            seq = self._s.counter_get(prefix) + 1
            display = f"{prefix}-{seq}"
            while self._s.key_in_index(display):
                seq += 1
                display = f"{prefix}-{seq}"
            self._s.counter_put(prefix, seq)
            self._s.key_index_put(display, "")
            return display

    def list_boards(self, user_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            boards = [dict(b) for b in self._s.board_values() if b.get("user_id") == user_id]
        return sorted(boards, key=lambda b: (b.get("project_key") or "ZZZ", b.get("name", "")))

    def get_board(self, board_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            board = self._s.board_get(board_id)
            return dict(board) if board else None

    def create_board(
        self,
        user_id: str,
        *,
        name: str,
        project_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        title = (name or "").strip()
        if not title:
            raise ValueError("name is required")
        proj = (project_key or "").strip().upper() or None
        board_id = str(uuid.uuid4())
        now = _utcnow_iso()
        board = {
            "board_id": board_id,
            "user_id": user_id,
            "name": title,
            "project_key": proj,
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            self._s.board_put(board_id, board)
        return dict(board)

    def delete_board(self, board_id: str, *, user_id: str) -> bool:
        with self._lock:
            board = self._s.board_get(board_id)
            if not board or board.get("user_id") != user_id:
                return False
            ticket_ids = [
                tid for tid, t in self._s.ticket_items() if t.get("board_id") == board_id
            ]
            for tid in ticket_ids:
                ticket_row = self._s.ticket_get(tid)
                key = (ticket_row or {}).get("key")
                if key:
                    self._s.key_index_remove(key)
                self._s.ticket_delete(tid)
            self._s.board_delete(board_id)
        return True

    def update_board(
        self,
        board_id: str,
        *,
        user_id: str,
        name: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            board = self._s.board_get(board_id)
            if not board or board.get("user_id") != user_id:
                return None
            if name is not None:
                title = (name or "").strip()
                if title:
                    board["name"] = title
            board["updated_at"] = _utcnow_iso()
            self._s.board_put(board_id, board)
            return dict(board)

    def ensure_default_boards(self, user_id: str) -> List[Dict[str, Any]]:
        from bigas.portfolio import board_name_for_project, known_project_keys

        existing = self.list_boards(user_id)
        by_project = {
            (b.get("project_key") or "").strip().upper(): b
            for b in existing
            if (b.get("project_key") or "").strip()
        }
        has_personal = any(not (b.get("project_key") or "").strip() for b in existing)

        if not existing:
            self.create_board(user_id, name="Personal tasks", project_key=None)
            for key in known_project_keys():
                norm_key = (key or "").strip().upper()
                if norm_key:
                    self.create_board(
                        user_id,
                        name=board_name_for_project(norm_key),
                        project_key=norm_key,
                    )
            return self.list_boards(user_id)

        if not has_personal:
            self.create_board(user_id, name="Personal tasks", project_key=None)

        for key in known_project_keys():
            norm_key = (key or "").strip().upper()
            if norm_key and norm_key not in by_project:
                board = self.create_board(
                    user_id,
                    name=board_name_for_project(norm_key),
                    project_key=norm_key,
                )
                by_project[norm_key] = board

        _apply_legacy_board_name_migrations(
            user_id=user_id,
            by_project=by_project,
            update_board=self.update_board,
        )

        return self.list_boards(user_id)

    def list_tickets(
        self,
        board_id: str,
        *,
        user_id: Optional[str] = None,
        updated_since: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        board = self.get_board(board_id)
        if not board:
            return []
        if user_id and board.get("user_id") != user_id:
            return []
        with self._lock:
            tickets = [
                dict(t) for t in self._s.ticket_values() if t.get("board_id") == board_id
            ]
        if updated_since:
            tickets = [
                ticket
                for ticket in tickets
                if str(ticket.get("updated_at") or "") > updated_since
            ]
        return sorted(tickets, key=lambda t: t.get("created_at", ""))

    def list_tickets_for_user(self, user_id: str) -> List[Dict[str, Any]]:
        board_ids = {
            board["board_id"]
            for board in self.list_boards(user_id)
            if board.get("board_id")
        }
        if not board_ids:
            return []
        with self._lock:
            tickets = [
                dict(ticket)
                for ticket in self._s.ticket_values()
                if ticket.get("board_id") in board_ids
            ]
        return sorted(
            [_public_ticket(dict(t)) or dict(t) for t in tickets],
            key=lambda t: t.get("created_at", ""),
        )

    def get_ticket(self, ticket_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            ticket = self._s.ticket_get(ticket_id)
            return _public_ticket(dict(ticket) if ticket else None)

    def get_ticket_by_key(self, key: str) -> Optional[Dict[str, Any]]:
        display = (key or "").strip().upper()
        if not display:
            return None
        with self._lock:
            ticket_id = self._s.key_index_get(display)
            if not ticket_id or not str(ticket_id).strip():
                return None
            ticket = self._s.ticket_get(ticket_id)
            return _public_ticket(dict(ticket) if ticket else None)

    def create_ticket(
        self,
        board_id: str,
        *,
        title: str,
        description: str = "",
        status: str = "To Do",
        issue_type: str = "Task",
        assignee: Any = None,
        reporter: Any = None,
        fix_version: Optional[str] = None,
        marketing: bool = False,
        labels: Optional[List[Any]] = None,
        parent_key: Optional[str] = None,
        parent_kr_id: Optional[str] = None,
        thread_id: Optional[str] = None,
        user_id: Optional[str] = None,
        key: Optional[str] = None,
        key_results: Optional[List[Any]] = None,
        okr_cycle: Optional[str] = None,
        okr_owner: Optional[str] = None,
        okr_briefing: Optional[str] = None,
        okr_phase: Optional[str] = None,
    ) -> Dict[str, Any]:
        board = self.get_board(board_id)
        if not board:
            raise ValueError("board not found")
        if user_id and board.get("user_id") != user_id:
            raise ValueError("forbidden")
        values = _prepare_ticket_values(
            board,
            title=title,
            description=description,
            status=status,
            issue_type=issue_type,
            assignee=assignee,
            reporter=reporter,
            fix_version=fix_version,
            marketing=marketing,
            labels=labels,
            parent_key=parent_key,
            parent_kr_id=parent_kr_id,
            thread_id=thread_id,
            key_results=key_results,
            okr_cycle=okr_cycle,
            okr_owner=okr_owner,
            okr_briefing=okr_briefing,
            okr_phase=okr_phase,
        )

        ticket_id = str(uuid.uuid4())
        display_key = self._allocate_key(board, key)
        now = _utcnow_iso()
        ticket = _compose_ticket(
            ticket_id=ticket_id,
            board_id=board_id,
            key=display_key,
            now=now,
            **values,
        )
        with self._lock:
            self._s.ticket_put(ticket_id, ticket)
            self._s.key_index_put(display_key, ticket_id)
        return _public_ticket(ticket) or dict(ticket)

    def update_ticket(
        self,
        ticket_id: str,
        *,
        user_id: Optional[str] = None,
        **fields: Any,
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            ticket = self._s.ticket_get(ticket_id)
            if not ticket:
                return None
            board = self._s.board_get(ticket.get("board_id") or "")
            if user_id and board and board.get("user_id") != user_id:
                return None
            proj = board.get("project_key") if board else ticket.get("project_key")
            updates = _apply_ticket_field_updates(ticket, fields, project_key=proj)
            if updates:
                ticket.update(updates)
            if "updated_at" not in fields or not str(fields.get("updated_at") or "").strip():
                ticket["updated_at"] = _utcnow_iso()
            self._s.ticket_put(ticket_id, ticket)
            return _public_ticket(dict(ticket))

    def delete_ticket(self, ticket_id: str, *, user_id: Optional[str] = None) -> bool:
        with self._lock:
            ticket = self._s.ticket_get(ticket_id)
            if not ticket:
                return False
            board = self._s.board_get(ticket.get("board_id") or "")
            if user_id and board and board.get("user_id") != user_id:
                return False
            key = ticket.get("key")
            if key:
                self._s.key_index_remove(key)
            self._s.ticket_delete(ticket_id)
        return True

    def add_comment(
        self,
        ticket_id: str,
        body: str,
        *,
        author_name: Optional[str] = None,
        author_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        comment = _make_comment(body, author_name=author_name, author_id=author_id)
        if not comment:
            return None
        with self._lock:
            ticket = self._s.ticket_get(ticket_id)
            if not ticket:
                return None
            comments = list(ticket.get("comments") or [])
            comments.append(comment)
            ticket["comments"] = comments
            ticket["updated_at"] = _utcnow_iso()
            self._s.ticket_put(ticket_id, ticket)
            return comment

    def list_comments(self, ticket_id: str) -> List[Dict[str, Any]]:
        ticket = self.get_ticket(ticket_id)
        if not ticket:
            return []
        return list(ticket.get("comments") or [])

    def add_attachment(
        self,
        ticket_id: str,
        attachment: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        if not attachment or not attachment.get("id"):
            return None
        with self._lock:
            ticket = self._s.ticket_get(ticket_id)
            if not ticket:
                return None
            items = list(ticket.get("attachments") or [])
            items.append(attachment)
            ticket["attachments"] = items
            ticket["updated_at"] = _utcnow_iso()
            self._s.ticket_put(ticket_id, ticket)
            return dict(attachment)

    def remove_attachment(
        self,
        ticket_id: str,
        attachment_id: str,
    ) -> Optional[Dict[str, Any]]:
        aid = (attachment_id or "").strip()
        if not aid:
            return None
        with self._lock:
            ticket = self._s.ticket_get(ticket_id)
            if not ticket:
                return None
            items = list(ticket.get("attachments") or [])
            kept = []
            removed = None
            for item in items:
                if not removed and (item.get("id") or "") == aid:
                    removed = item
                    continue
                kept.append(item)
            if removed is None:
                return None
            ticket["attachments"] = kept
            ticket["updated_at"] = _utcnow_iso()
            self._s.ticket_put(ticket_id, ticket)
            return dict(removed)

    def update_attachment(
        self,
        ticket_id: str,
        attachment_id: str,
        **fields: Any,
    ) -> Optional[Dict[str, Any]]:
        aid = (attachment_id or "").strip()
        if not aid or not fields:
            return None
        with self._lock:
            ticket = self._s.ticket_get(ticket_id)
            if not ticket:
                return None
            items = list(ticket.get("attachments") or [])
            updated_item = None
            for index, item in enumerate(items):
                if (item.get("id") or "") != aid:
                    continue
                items[index] = {**item, **fields}
                updated_item = items[index]
                break
            if updated_item is None:
                return None
            ticket["attachments"] = items
            ticket["updated_at"] = _utcnow_iso()
            self._s.ticket_put(ticket_id, ticket)
            return dict(updated_item)

    def list_attachments(self, ticket_id: str) -> List[Dict[str, Any]]:
        ticket = self.get_ticket(ticket_id)
        if not ticket:
            return []
        return list(ticket.get("attachments") or [])

    def _boards_by_id(self) -> Dict[str, Dict[str, Any]]:
        return {board_id: board for board_id, board in self._s.board_items()}

    def list_tickets_by_project(
        self,
        project_key: str,
        *,
        status: Optional[str] = None,
        issue_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        proj = (project_key or "").strip().upper()
        with self._lock:
            boards = self._boards_by_id()
            tickets = []
            for ticket in self._s.ticket_values():
                board = boards.get(ticket.get("board_id") or "")
                if not board or board.get("project_key") != proj:
                    continue
                if status and ticket.get("status") != status:
                    continue
                if issue_type and ticket.get("issue_type") != issue_type:
                    continue
                tickets.append(_public_ticket(dict(ticket)) or dict(ticket))
        return sorted(tickets, key=lambda t: t.get("key", ""))

    def list_tickets_by_status(
        self,
        status: str,
        *,
        project_keys: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        wanted = {str(k).strip().upper() for k in (project_keys or []) if str(k).strip()}
        st = (status or "").strip()
        with self._lock:
            boards = self._boards_by_id()
            tickets = []
            for ticket in self._s.ticket_values():
                if ticket.get("status") != st:
                    continue
                board = boards.get(ticket.get("board_id") or "")
                proj = (
                    (board.get("project_key") if board else None)
                    or ticket.get("project_key")
                    or ""
                )
                proj = str(proj).strip().upper()
                if not proj:
                    continue
                if wanted and proj not in wanted:
                    continue
                tickets.append(dict(ticket))
        return sorted(tickets, key=lambda t: t.get("key", ""))

    def list_project_keys(self) -> List[str]:
        keys: set[str] = set()
        with self._lock:
            boards = self._boards_by_id()
            for board in boards.values():
                pk = (board.get("project_key") or "").strip().upper()
                if pk:
                    keys.add(pk)
            for ticket in self._s.ticket_values():
                ticket_board = boards.get(ticket.get("board_id") or "")
                proj = (
                    (ticket_board.get("project_key") if ticket_board else None)
                    or ticket.get("project_key")
                    or ""
                )
                proj = str(proj).strip().upper()
                if proj:
                    keys.add(proj)
                    continue
                key = (ticket.get("key") or "").strip().upper()
                if "-" in key:
                    keys.add(project_key_from_issue_key(key))
        return sorted(keys)

    def list_epics(self, project_key: str) -> List[Dict[str, Any]]:
        return [
            t
            for t in self.list_tickets_by_project(project_key)
            if _is_epic_ticket(t) and t.get("status") != "Done"
        ]

    def list_all_epics(self) -> List[Dict[str, Any]]:
        with self._lock:
            tickets = [
                dict(t)
                for t in self._s.ticket_values()
                if _is_epic_ticket(t) and t.get("status") != "Done"
            ]
        out: List[Dict[str, Any]] = []
        for ticket in tickets:
            board = self.get_board(ticket.get("board_id") or "")
            if board and board.get("project_key"):
                out.append(ticket)
        return sorted(out, key=lambda t: t.get("key", ""))

    def list_tickets_for_parent(self, parent_key: str) -> List[Dict[str, Any]]:
        key = (parent_key or "").strip().upper()
        if not key:
            return []
        with self._lock:
            tickets = [
                dict(t) for t in self._s.ticket_values() if (t.get("parent_key") or "").upper() == key
            ]
        return sorted(tickets, key=lambda t: t.get("key", ""))

    def find_board_for_project(self, project_key: str, user_id: str) -> Optional[Dict[str, Any]]:
        proj = (project_key or "").strip().upper()
        for board in self.list_boards(user_id):
            if board.get("project_key") == proj:
                return board
        return None

    def get_jira_sync(self, board_id: str) -> Optional[Dict[str, Any]]:
        board = self.get_board(board_id)
        if not board:
            return None
        return board.get("jira_sync") or {"status": "idle"}

    def try_begin_jira_sync(self, board_id: str, *, user_id: str) -> bool:
        with self._lock:
            board = self._s.board_get(board_id)
            if not board or board.get("user_id") != user_id:
                return False
            sync = board.get("jira_sync") or {}
            if sync.get("status") == "running":
                return False
            board["jira_sync"] = {
                "status": "running",
                "started_at": _utcnow_iso(),
                "finished_at": None,
                "result": None,
                "error": None,
            }
            board["updated_at"] = _utcnow_iso()
            self._s.board_put(board_id, board)
            return True

    def finish_jira_sync(
        self,
        board_id: str,
        *,
        user_id: str,
        status: str,
        result: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
    ) -> None:
        with self._lock:
            board = self._s.board_get(board_id)
            if not board or board.get("user_id") != user_id:
                return
            sync = board.get("jira_sync") or {}
            board["jira_sync"] = {
                **sync,
                "status": status,
                "finished_at": _utcnow_iso(),
                "result": result,
                "error": error,
            }
            board["updated_at"] = _utcnow_iso()
            self._s.board_put(board_id, board)

    def claim_ticket(
        self,
        issue_key: str,
        *,
        claimer_id: str,
        assignee: Optional[Dict[str, Any]],
        ttl_seconds: int,
        overtake_non_privileged: bool = False,
    ) -> Optional[Dict[str, Any]]:
        from bigas.tickets.claims import TicketClaimConflict, compute_claim_updates

        key = (issue_key or "").strip().upper()
        with self._lock:
            ticket_id = self._s.key_index_get(key)
            if not ticket_id:
                return None
            ticket = self._s.ticket_get(ticket_id)
            if not ticket:
                return None
            try:
                updates, _event = compute_claim_updates(
                    ticket,
                    claimer_id=claimer_id,
                    assignee=assignee,
                    ttl_seconds=ttl_seconds,
                    overtake_non_privileged=overtake_non_privileged,
                )
            except TicketClaimConflict:
                raise
            ticket.update(updates)
            self._s.ticket_put(ticket_id, ticket)
            return _public_ticket(dict(ticket))

    def release_ticket(
        self,
        issue_key: str,
        *,
        caller_id: str,
        force: bool = False,
    ) -> Optional[Dict[str, Any]]:
        from bigas.tickets.claims import TicketClaimError, compute_release_updates

        key = (issue_key or "").strip().upper()
        with self._lock:
            ticket_id = self._s.key_index_get(key)
            if not ticket_id:
                return None
            ticket = self._s.ticket_get(ticket_id)
            if not ticket:
                return None
            try:
                updates = compute_release_updates(ticket, caller_id=caller_id, force=force)
            except TicketClaimError:
                raise
            ticket.update(updates)
            self._s.ticket_put(ticket_id, ticket)
            return _public_ticket(dict(ticket))

    def heartbeat_ticket(
        self,
        issue_key: str,
        *,
        caller_id: str,
        extend_by_seconds: int,
    ) -> Optional[Dict[str, Any]]:
        from bigas.tickets.claims import TicketClaimError, compute_heartbeat_updates

        key = (issue_key or "").strip().upper()
        with self._lock:
            ticket_id = self._s.key_index_get(key)
            if not ticket_id:
                return None
            ticket = self._s.ticket_get(ticket_id)
            if not ticket:
                return None
            try:
                updates = compute_heartbeat_updates(
                    ticket,
                    caller_id=caller_id,
                    extend_by_seconds=extend_by_seconds,
                )
            except TicketClaimError:
                raise
            ticket.update(updates)
            self._s.ticket_put(ticket_id, ticket)
            return _public_ticket(dict(ticket))

    def apply_outside_agent_card_write(
        self,
        issue_key: str,
        *,
        agent_id: str,
        assignee: Optional[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """Claim-check and empty-Owner assignment under the same lock as claims."""
        from bigas.tickets.claims import TicketClaimConflict, outside_agent_card_write_updates

        key = (issue_key or "").strip().upper()
        with self._lock:
            ticket_id = self._s.key_index_get(key)
            if not ticket_id:
                return None
            ticket = self._s.ticket_get(ticket_id)
            if not ticket:
                return None
            try:
                updates = outside_agent_card_write_updates(
                    ticket,
                    agent_id=agent_id,
                    assignee=assignee,
                )
            except TicketClaimConflict:
                raise
            if updates:
                ticket.update(updates)
                self._s.ticket_put(ticket_id, ticket)
            return _public_ticket(dict(ticket))


class FirestoreTicketStore:
    """Firestore-backed ticket store."""

    def __init__(self, project_id: str) -> None:
        from google.cloud import firestore

        self._db = firestore.Client(project=project_id)
        self._boards = self._db.collection("ticket_boards")
        self._tickets = self._db.collection("tickets")
        self._counters = self._db.collection("ticket_counters")
        self._key_locks = self._db.collection("ticket_key_locks")

    def _invalidate_board_reads(
        self, board_id: str, *, user_id: Optional[str] = None
    ) -> None:
        fc.invalidate_firestore_cache("ticket_board", board_id)
        fc.invalidate_firestore_prefix("ticket_list", f"{board_id}:")
        if user_id:
            fc.invalidate_firestore_cache("ticket_boards_list", user_id)

    def _invalidate_ticket_reads(
        self,
        ticket_id: str,
        *,
        key: Optional[str] = None,
        board_id: Optional[str] = None,
    ) -> None:
        fc.invalidate_firestore_cache("ticket_doc", ticket_id)
        if key:
            fc.invalidate_firestore_cache("ticket_by_key", key.strip().upper())
        if board_id:
            fc.invalidate_firestore_prefix("ticket_list", f"{board_id}:")

    def _allocate_key(self, board: Dict[str, Any], requested: Optional[str] = None) -> str:
        from google.cloud import firestore

        display = (requested or "").strip().upper()
        prefix = _board_prefix(board.get("project_key"))
        counter_ref = self._counters.document(prefix)

        @firestore.transactional
        def _allocate(transaction):
            # Do not call twice in the same transaction: reads must precede all writes.
            if display:
                if not _ISSUE_KEY_RE.match(display):
                    raise ValueError(f"invalid key {requested!r}")

                lock_ref = self._key_locks.document(display)
                tickets_query = self._tickets.where("key", "==", display).limit(1)
                existing = list(tickets_query.stream(transaction=transaction))
                if existing:
                    raise ValueError(f"key {display} already exists")
                lock_snap = lock_ref.get(transaction=transaction)
                if lock_snap.exists:
                    raise ValueError(f"key {display} already exists")

                number = _key_number(display, prefix)
                counter_snap = counter_ref.get(transaction=transaction)
                current = (
                    int((counter_snap.to_dict() or {}).get("seq") or 0)
                    if counter_snap.exists
                    else 0
                )
                if number is not None:
                    next_seq = max(current, number)
                    if next_seq != current:
                        transaction.set(
                            counter_ref,
                            {"seq": next_seq, "prefix": prefix},
                            merge=True,
                        )

                transaction.set(lock_ref, {"prefix": prefix, "key": display})
                return display

            # All reads must happen before writes in a Firestore transaction.
            counter_snap = counter_ref.get(transaction=transaction)
            current = (
                int((counter_snap.to_dict() or {}).get("seq") or 0)
                if counter_snap.exists
                else 0
            )
            seq = current + 1
            auto_display = f"{prefix}-{seq}"
            lock_ref = self._key_locks.document(auto_display)
            # Firestore transactions cap at 500 document reads (~2 reads/iteration here).
            for _ in range(200):
                lock_snap = lock_ref.get(transaction=transaction)
                if not lock_snap.exists:
                    existing = list(
                        self._tickets.where("key", "==", auto_display)
                        .limit(1)
                        .stream(transaction=transaction)
                    )
                    if not existing:
                        break
                seq += 1
                auto_display = f"{prefix}-{seq}"
                lock_ref = self._key_locks.document(auto_display)
            else:
                raise ValueError(f"could not allocate a free key for {prefix}")

            transaction.set(counter_ref, {"seq": seq, "prefix": prefix}, merge=True)
            transaction.set(lock_ref, {"prefix": prefix, "key": auto_display})
            return auto_display

        transaction = self._db.transaction()
        return _allocate(transaction)

    def list_boards(self, user_id: str) -> List[Dict[str, Any]]:
        def _load() -> List[Dict[str, Any]]:
            docs = self._boards.where("user_id", "==", user_id).stream()
            boards = [doc.to_dict() for doc in docs if doc.exists]
            return sorted(boards, key=lambda b: (b.get("project_key") or "ZZZ", b.get("name", "")))

        return fc.cached_firestore_read(
            "ticket_boards_list",
            user_id,
            _load,
            ttl=fc.TTL_TICKET_BOARDS_LIST,
        )

    def get_board(self, board_id: str) -> Optional[Dict[str, Any]]:
        return fc.cached_firestore_read(
            "ticket_board",
            board_id,
            lambda: self._load_board(board_id),
            ttl=fc.TTL_TICKET_BOARD,
        )

    def _load_board(self, board_id: str) -> Optional[Dict[str, Any]]:
        snap = self._boards.document(board_id).get()
        return snap.to_dict() if snap.exists else None

    def create_board(
        self,
        user_id: str,
        *,
        name: str,
        project_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        title = (name or "").strip()
        if not title:
            raise ValueError("name is required")
        proj = (project_key or "").strip().upper() or None
        board_id = str(uuid.uuid4())
        now = _utcnow_iso()
        board = {
            "board_id": board_id,
            "user_id": user_id,
            "name": title,
            "project_key": proj,
            "created_at": now,
            "updated_at": now,
        }
        self._boards.document(board_id).set(board)
        self._invalidate_board_reads(board_id, user_id=user_id)
        return board

    def delete_board(self, board_id: str, *, user_id: str) -> bool:
        board = self._load_board(board_id)
        if not board or board.get("user_id") != user_id:
            return False
        for doc in self._tickets.where("board_id", "==", board_id).stream():
            doc.reference.delete()
            self._invalidate_ticket_reads(
                doc.id, key=(doc.to_dict() or {}).get("key")
            )
        self._boards.document(board_id).delete()
        self._invalidate_board_reads(board_id, user_id=user_id)
        return True

    def update_board(
        self,
        board_id: str,
        *,
        user_id: str,
        name: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        ref = self._boards.document(board_id)
        snap = ref.get()
        if not snap.exists:
            return None
        board = snap.to_dict() or {}
        if board.get("user_id") != user_id:
            return None
        if name is not None:
            title = (name or "").strip()
            if title:
                board["name"] = title
        board["updated_at"] = _utcnow_iso()
        ref.set(board)
        self._invalidate_board_reads(board_id, user_id=user_id)
        return board

    def ensure_default_boards(self, user_id: str) -> List[Dict[str, Any]]:
        from bigas.portfolio import board_name_for_project, known_project_keys

        existing = self.list_boards(user_id)
        by_project = {
            (b.get("project_key") or "").strip().upper(): b
            for b in existing
            if (b.get("project_key") or "").strip()
        }
        has_personal = any(not (b.get("project_key") or "").strip() for b in existing)

        if not existing:
            self.create_board(user_id, name="Personal tasks", project_key=None)
            for key in known_project_keys():
                norm_key = (key or "").strip().upper()
                if norm_key:
                    self.create_board(
                        user_id,
                        name=board_name_for_project(norm_key),
                        project_key=norm_key,
                    )
            return self.list_boards(user_id)

        if not has_personal:
            self.create_board(user_id, name="Personal tasks", project_key=None)

        for key in known_project_keys():
            norm_key = (key or "").strip().upper()
            if norm_key and norm_key not in by_project:
                board = self.create_board(
                    user_id,
                    name=board_name_for_project(norm_key),
                    project_key=norm_key,
                )
                by_project[norm_key] = board

        _apply_legacy_board_name_migrations(
            user_id=user_id,
            by_project=by_project,
            update_board=self.update_board,
        )

        return self.list_boards(user_id)

    def list_tickets(
        self,
        board_id: str,
        *,
        user_id: Optional[str] = None,
        updated_since: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        board = self.get_board(board_id)
        if not board:
            return []
        if user_id and board.get("user_id") != user_id:
            return []
        cache_key = f"{board_id}:{updated_since or ''}"

        def _load() -> List[Dict[str, Any]]:
            if updated_since:
                # board_id + updated_at is a composite index. An idle board matches
                # no documents (one minimum read) instead of every recent ticket.
                # The range is on updated_at, so Firestore requires that field as
                # the first order_by. This query cannot stream pages ordered by
                # created_at. The result is the change set since the cursor, not
                # the whole board; created_at order is applied in memory below.
                docs = (
                    self._tickets.where("board_id", "==", board_id)
                    .where("updated_at", ">", updated_since)
                    .stream()
                )
                tickets = [doc.to_dict() for doc in docs if doc.exists]
            else:
                docs = self._tickets.where("board_id", "==", board_id).stream()
                tickets = [doc.to_dict() for doc in docs if doc.exists]
            return sorted(tickets, key=lambda t: t.get("created_at", ""))

        return fc.cached_firestore_read(
            "ticket_list",
            cache_key,
            _load,
            ttl=fc.TTL_TICKET_LIST,
        )

    def list_tickets_for_user(self, user_id: str) -> List[Dict[str, Any]]:
        board_ids = [
            board["board_id"]
            for board in self.list_boards(user_id)
            if board.get("board_id")
        ]
        if not board_ids:
            return []
        tickets: List[Dict[str, Any]] = []
        for start in range(0, len(board_ids), 10):
            chunk = board_ids[start : start + 10]
            docs = self._tickets.where("board_id", "in", chunk).stream()
            tickets.extend(doc.to_dict() for doc in docs if doc.exists)
        return sorted(tickets, key=lambda t: t.get("created_at", ""))

    def get_ticket(self, ticket_id: str) -> Optional[Dict[str, Any]]:
        return fc.cached_firestore_read(
            "ticket_doc",
            ticket_id,
            lambda: self._load_ticket(ticket_id),
            ttl=fc.TTL_TICKET_DOC,
        )

    def _load_ticket(self, ticket_id: str) -> Optional[Dict[str, Any]]:
        snap = self._tickets.document(ticket_id).get()
        if not snap.exists:
            return None
        return _public_ticket(snap.to_dict())

    def get_ticket_by_key(self, key: str) -> Optional[Dict[str, Any]]:
        display = (key or "").strip().upper()
        if not display:
            return None

        def _load() -> Optional[Dict[str, Any]]:
            docs = list(self._tickets.where("key", "==", display).limit(1).stream())
            if not docs:
                return None
            ticket = docs[0].to_dict()
            return _public_ticket(ticket)

        return fc.cached_firestore_read(
            "ticket_by_key",
            display,
            _load,
            ttl=fc.TTL_TICKET_BY_KEY,
        )

    def create_ticket(
        self,
        board_id: str,
        *,
        title: str,
        description: str = "",
        status: str = "To Do",
        issue_type: str = "Task",
        assignee: Any = None,
        reporter: Any = None,
        fix_version: Optional[str] = None,
        marketing: bool = False,
        labels: Optional[List[Any]] = None,
        parent_key: Optional[str] = None,
        parent_kr_id: Optional[str] = None,
        thread_id: Optional[str] = None,
        user_id: Optional[str] = None,
        key: Optional[str] = None,
        key_results: Optional[List[Any]] = None,
        okr_cycle: Optional[str] = None,
        okr_owner: Optional[str] = None,
        okr_briefing: Optional[str] = None,
        okr_phase: Optional[str] = None,
    ) -> Dict[str, Any]:
        board = self.get_board(board_id)
        if not board:
            raise ValueError("board not found")
        if user_id and board.get("user_id") != user_id:
            raise ValueError("forbidden")
        values = _prepare_ticket_values(
            board,
            title=title,
            description=description,
            status=status,
            issue_type=issue_type,
            assignee=assignee,
            reporter=reporter,
            fix_version=fix_version,
            marketing=marketing,
            labels=labels,
            parent_key=parent_key,
            parent_kr_id=parent_kr_id,
            thread_id=thread_id,
            key_results=key_results,
            okr_cycle=okr_cycle,
            okr_owner=okr_owner,
            okr_briefing=okr_briefing,
            okr_phase=okr_phase,
        )

        ticket_id = str(uuid.uuid4())
        display_key = self._allocate_key(board, key)
        now = _utcnow_iso()
        ticket = _compose_ticket(
            ticket_id=ticket_id,
            board_id=board_id,
            key=display_key,
            now=now,
            **values,
        )
        self._tickets.document(ticket_id).set(ticket)
        if display_key:
            self._key_locks.document(display_key).set(
                {"prefix": _board_prefix(board.get("project_key")), "key": display_key, "ticket_id": ticket_id},
                merge=True,
            )
        self._invalidate_ticket_reads(
            ticket_id, key=display_key, board_id=board_id
        )
        return _public_ticket(ticket) or ticket

    def update_ticket(
        self,
        ticket_id: str,
        *,
        user_id: Optional[str] = None,
        **fields: Any,
    ) -> Optional[Dict[str, Any]]:
        ref = self._tickets.document(ticket_id)
        snap = ref.get()
        if not snap.exists:
            return None
        ticket = snap.to_dict() or {}
        board = self.get_board(ticket.get("board_id") or "")
        if user_id and board and board.get("user_id") != user_id:
            return None
        proj = board.get("project_key") if board else ticket.get("project_key")
        updates = _apply_ticket_field_updates(ticket, fields, project_key=proj)
        if not updates:
            return _public_ticket(ticket)
        updates["updated_at"] = _utcnow_iso()
        ref.update(updates)
        merged = dict(ticket)
        merged.update(updates)
        old_key = ticket.get("key")
        old_board_id = ticket.get("board_id") or ""
        self._invalidate_ticket_reads(
            ticket_id,
            key=old_key,
            board_id=old_board_id,
        )
        new_key = merged.get("key")
        new_board_id = merged.get("board_id") or ""
        if new_key != old_key or new_board_id != old_board_id:
            self._invalidate_ticket_reads(
                ticket_id,
                key=new_key if new_key != old_key else None,
                board_id=(
                    new_board_id if new_board_id != old_board_id else None
                ),
            )
        return _public_ticket(merged)

    def delete_ticket(self, ticket_id: str, *, user_id: Optional[str] = None) -> bool:
        ref = self._tickets.document(ticket_id)
        snap = ref.get()
        if not snap.exists:
            return False
        ticket = snap.to_dict() or {}
        board = self.get_board(ticket.get("board_id") or "")
        if user_id and board and board.get("user_id") != user_id:
            return False
        key = (ticket.get("key") or "").strip().upper()
        board_id = ticket.get("board_id") or ""
        batch = self._db.batch()
        batch.delete(ref)
        if key:
            batch.delete(self._key_locks.document(key))
        batch.commit()
        self._invalidate_ticket_reads(ticket_id, key=key or None, board_id=board_id)
        return True

    def add_comment(
        self,
        ticket_id: str,
        body: str,
        *,
        author_name: Optional[str] = None,
        author_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        from google.cloud.firestore import ArrayUnion

        comment = _make_comment(body, author_name=author_name, author_id=author_id)
        if not comment:
            return None
        ref = self._tickets.document(ticket_id)
        snap = ref.get()
        if not snap.exists:
            return None
        ticket = snap.to_dict() or {}
        ref.update({"comments": ArrayUnion([comment]), "updated_at": comment["created_at"]})
        self._invalidate_ticket_reads(
            ticket_id,
            key=ticket.get("key"),
            board_id=ticket.get("board_id"),
        )
        return comment

    def list_comments(self, ticket_id: str) -> List[Dict[str, Any]]:
        ticket = self.get_ticket(ticket_id)
        if not ticket:
            return []
        return list(ticket.get("comments") or [])

    def add_attachment(
        self,
        ticket_id: str,
        attachment: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        from google.cloud.firestore import ArrayUnion

        if not attachment or not attachment.get("id"):
            return None
        ref = self._tickets.document(ticket_id)
        snap = ref.get()
        if not snap.exists:
            return None
        ticket = snap.to_dict() or {}
        now = _utcnow_iso()
        ref.update({"attachments": ArrayUnion([attachment]), "updated_at": now})
        self._invalidate_ticket_reads(
            ticket_id,
            key=ticket.get("key"),
            board_id=ticket.get("board_id"),
        )
        return dict(attachment)

    def remove_attachment(
        self,
        ticket_id: str,
        attachment_id: str,
    ) -> Optional[Dict[str, Any]]:
        from google.cloud.firestore import ArrayRemove

        aid = (attachment_id or "").strip()
        if not aid:
            return None
        ref = self._tickets.document(ticket_id)
        snap = ref.get()
        if not snap.exists:
            return None
        ticket = snap.to_dict() or {}
        removed = next(
            (item for item in (ticket.get("attachments") or []) if (item.get("id") or "") == aid),
            None,
        )
        if removed is None:
            return None
        ref.update(
            {
                "attachments": ArrayRemove([removed]),
                "updated_at": _utcnow_iso(),
            }
        )
        self._invalidate_ticket_reads(
            ticket_id,
            key=ticket.get("key"),
            board_id=ticket.get("board_id"),
        )
        return dict(removed)

    def update_attachment(
        self,
        ticket_id: str,
        attachment_id: str,
        **fields: Any,
    ) -> Optional[Dict[str, Any]]:
        from google.cloud import firestore

        aid = (attachment_id or "").strip()
        if not aid or not fields:
            return None
        ref = self._tickets.document(ticket_id)

        @firestore.transactional
        def _update(transaction):
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                return None
            ticket = snap.to_dict() or {}
            items = list(ticket.get("attachments") or [])
            updated_item = None
            for index, item in enumerate(items):
                if (item.get("id") or "") != aid:
                    continue
                items[index] = {**item, **fields}
                updated_item = items[index]
                break
            if updated_item is None:
                return None
            transaction.update(
                ref,
                {"attachments": items, "updated_at": _utcnow_iso()},
            )
            return (
                dict(updated_item),
                ticket.get("key"),
                ticket.get("board_id"),
            )

        transaction = self._db.transaction()
        result = _update(transaction)
        if result is None:
            return None
        updated_item, key, board_id = result
        self._invalidate_ticket_reads(
            ticket_id,
            key=key,
            board_id=board_id,
        )
        return updated_item

    def list_attachments(self, ticket_id: str) -> List[Dict[str, Any]]:
        ticket = self.get_ticket(ticket_id)
        if not ticket:
            return []
        return list(ticket.get("attachments") or [])

    def list_tickets_by_project(
        self,
        project_key: str,
        *,
        status: Optional[str] = None,
        issue_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        proj = (project_key or "").strip().upper()
        docs = self._tickets.where("project_key", "==", proj).stream()
        tickets = []
        for doc in docs:
            if not doc.exists:
                continue
            ticket = doc.to_dict()
            if status and ticket.get("status") != status:
                continue
            if issue_type and ticket.get("issue_type") != issue_type:
                continue
            tickets.append(_public_ticket(ticket) or ticket)
        return sorted(tickets, key=lambda t: t.get("key", ""))

    def list_tickets_by_status(
        self,
        status: str,
        *,
        project_keys: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        wanted = [str(k).strip().upper() for k in (project_keys or []) if str(k).strip()]
        st = (status or "").strip()
        tickets: List[Dict[str, Any]] = []

        def _collect(query) -> None:
            for doc in query.stream():
                if not doc.exists:
                    continue
                ticket = doc.to_dict() or {}
                proj = str(ticket.get("project_key") or "").strip().upper()
                if not proj:
                    continue
                tickets.append(ticket)

        if wanted:
            # Firestore `in` queries accept at most 10 values.
            for start in range(0, len(wanted), 10):
                chunk = wanted[start : start + 10]
                _collect(
                    self._tickets.where("status", "==", st).where(
                        "project_key", "in", chunk
                    )
                )
        else:
            _collect(self._tickets.where("status", "==", st))

        return sorted(tickets, key=lambda t: t.get("key", ""))

    def list_project_keys(self) -> List[str]:
        keys: set[str] = set()
        for doc in self._boards.stream():
            if not doc.exists:
                continue
            pk = (doc.to_dict().get("project_key") or "").strip().upper()
            if pk:
                keys.add(pk)
        for doc in self._tickets.stream():
            if not doc.exists:
                continue
            ticket = doc.to_dict() or {}
            proj = (ticket.get("project_key") or "").strip().upper()
            if proj:
                keys.add(proj)
                continue
            key = (ticket.get("key") or "").strip().upper()
            if "-" in key:
                keys.add(project_key_from_issue_key(key))
        return sorted(keys)

    def list_epics(self, project_key: str) -> List[Dict[str, Any]]:
        proj = (project_key or "").strip().upper()
        docs = (
            self._tickets.where("project_key", "==", proj)
            .where("issue_type", "==", "Epic")
            .stream()
        )
        return sorted(
            [
                doc.to_dict()
                for doc in docs
                if doc.exists and doc.to_dict().get("status") != "Done"
            ],
            key=lambda t: t.get("key", ""),
        )

    def list_all_epics(self) -> List[Dict[str, Any]]:
        tickets = []
        board_cache: Dict[str, Optional[Dict[str, Any]]] = {}
        for doc in self._tickets.where("issue_type", "==", "Epic").stream():
            if not doc.exists:
                continue
            ticket = doc.to_dict() or {}
            if ticket.get("status") == "Done":
                continue
            board_id = ticket.get("board_id") or ""
            if board_id not in board_cache:
                board_cache[board_id] = self.get_board(board_id) if board_id else None
            board = board_cache[board_id]
            proj = ticket.get("project_key") or (board or {}).get("project_key")
            if proj:
                tickets.append(ticket)
        return sorted(tickets, key=lambda t: t.get("key", ""))

    def list_tickets_for_parent(self, parent_key: str) -> List[Dict[str, Any]]:
        key = (parent_key or "").strip().upper()
        if not key:
            return []
        docs = self._tickets.where("parent_key", "==", key).stream()
        tickets = [doc.to_dict() for doc in docs if doc.exists]
        return sorted(tickets, key=lambda t: t.get("key", ""))

    def find_board_for_project(self, project_key: str, user_id: str) -> Optional[Dict[str, Any]]:
        proj = (project_key or "").strip().upper()
        for board in self.list_boards(user_id):
            if board.get("project_key") == proj:
                return board
        return None

    def get_jira_sync(self, board_id: str) -> Optional[Dict[str, Any]]:
        board = self.get_board(board_id)
        if not board:
            return None
        return board.get("jira_sync") or {"status": "idle"}

    def try_begin_jira_sync(self, board_id: str, *, user_id: str) -> bool:
        from google.cloud import firestore

        ref = self._boards.document(board_id)

        @firestore.transactional
        def _begin(transaction):
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                return False
            board = snap.to_dict() or {}
            if board.get("user_id") != user_id:
                return False
            sync = board.get("jira_sync") or {}
            if sync.get("status") == "running":
                return False
            transaction.update(
                ref,
                {
                    "jira_sync": {
                        "status": "running",
                        "started_at": _utcnow_iso(),
                        "finished_at": None,
                        "result": None,
                        "error": None,
                    },
                    "updated_at": _utcnow_iso(),
                },
            )
            return True

        transaction = self._db.transaction()
        if _begin(transaction):
            self._invalidate_board_reads(board_id, user_id=user_id)
            return True
        return False

    def finish_jira_sync(
        self,
        board_id: str,
        *,
        user_id: str,
        status: str,
        result: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
    ) -> None:
        ref = self._boards.document(board_id)
        snap = ref.get()
        if not snap.exists:
            return
        board = snap.to_dict() or {}
        if board.get("user_id") != user_id:
            return
        sync = board.get("jira_sync") or {}
        ref.update(
            {
                "jira_sync": {
                    **sync,
                    "status": status,
                    "finished_at": _utcnow_iso(),
                    "result": result,
                    "error": error,
                },
                "updated_at": _utcnow_iso(),
            }
        )
        self._invalidate_board_reads(board_id, user_id=user_id)

    def claim_ticket(
        self,
        issue_key: str,
        *,
        claimer_id: str,
        assignee: Optional[Dict[str, Any]],
        ttl_seconds: int,
        overtake_non_privileged: bool = False,
    ) -> Optional[Dict[str, Any]]:
        from google.cloud import firestore

        from bigas.tickets.claims import TicketClaimConflict, compute_claim_updates

        key = (issue_key or "").strip().upper()
        existing = self.get_ticket_by_key(key)
        if not existing:
            return None
        ticket_id = existing.get("ticket_id") or ""
        ref = self._tickets.document(ticket_id)

        @firestore.transactional
        def _claim(transaction):
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                return None
            ticket = snap.to_dict() or {}
            updates, _event = compute_claim_updates(
                ticket,
                claimer_id=claimer_id,
                assignee=assignee,
                ttl_seconds=ttl_seconds,
                overtake_non_privileged=overtake_non_privileged,
            )
            transaction.update(ref, updates)
            merged = dict(ticket)
            merged.update(updates)
            return merged

        transaction = self._db.transaction()
        try:
            merged = _claim(transaction)
        except TicketClaimConflict:
            raise
        if merged is None:
            return None
        self._invalidate_ticket_reads(
            ticket_id,
            key=key,
            board_id=merged.get("board_id"),
        )
        return _public_ticket(merged)

    def release_ticket(
        self,
        issue_key: str,
        *,
        caller_id: str,
        force: bool = False,
    ) -> Optional[Dict[str, Any]]:
        from google.cloud import firestore

        from bigas.tickets.claims import TicketClaimError, compute_release_updates

        key = (issue_key or "").strip().upper()
        existing = self.get_ticket_by_key(key)
        if not existing:
            return None
        ticket_id = existing.get("ticket_id") or ""
        ref = self._tickets.document(ticket_id)

        @firestore.transactional
        def _release(transaction):
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                return None
            ticket = snap.to_dict() or {}
            updates = compute_release_updates(ticket, caller_id=caller_id, force=force)
            transaction.update(ref, updates)
            merged = dict(ticket)
            merged.update(updates)
            return merged

        transaction = self._db.transaction()
        try:
            merged = _release(transaction)
        except TicketClaimError:
            raise
        if merged is None:
            return None
        self._invalidate_ticket_reads(
            ticket_id,
            key=key,
            board_id=merged.get("board_id"),
        )
        return _public_ticket(merged)

    def heartbeat_ticket(
        self,
        issue_key: str,
        *,
        caller_id: str,
        extend_by_seconds: int,
    ) -> Optional[Dict[str, Any]]:
        from google.cloud import firestore

        from bigas.tickets.claims import TicketClaimError, compute_heartbeat_updates

        key = (issue_key or "").strip().upper()
        existing = self.get_ticket_by_key(key)
        if not existing:
            return None
        ticket_id = existing.get("ticket_id") or ""
        ref = self._tickets.document(ticket_id)

        @firestore.transactional
        def _heartbeat(transaction):
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                return None
            ticket = snap.to_dict() or {}
            updates = compute_heartbeat_updates(
                ticket,
                caller_id=caller_id,
                extend_by_seconds=extend_by_seconds,
            )
            transaction.update(ref, updates)
            merged = dict(ticket)
            merged.update(updates)
            return merged

        transaction = self._db.transaction()
        try:
            merged = _heartbeat(transaction)
        except TicketClaimError:
            raise
        if merged is None:
            return None
        self._invalidate_ticket_reads(
            ticket_id,
            key=key,
            board_id=merged.get("board_id"),
        )
        return _public_ticket(merged)

    def apply_outside_agent_card_write(
        self,
        issue_key: str,
        *,
        agent_id: str,
        assignee: Optional[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """Claim-check and empty-Owner assignment in one ticket transaction."""
        from google.cloud import firestore

        from bigas.tickets.claims import TicketClaimConflict, outside_agent_card_write_updates

        key = (issue_key or "").strip().upper()
        existing = self.get_ticket_by_key(key)
        if not existing:
            return None
        ticket_id = existing.get("ticket_id") or ""
        ref = self._tickets.document(ticket_id)

        @firestore.transactional
        def _write(transaction):
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                return None
            ticket = snap.to_dict() or {}
            updates = outside_agent_card_write_updates(
                ticket,
                agent_id=agent_id,
                assignee=assignee,
            )
            merged = dict(ticket)
            if updates:
                transaction.update(ref, updates)
                merged.update(updates)
            return merged

        transaction = self._db.transaction()
        try:
            merged = _write(transaction)
        except TicketClaimConflict:
            raise
        if merged is None:
            return None
        if merged.get("updated_at") != existing.get("updated_at"):
            self._invalidate_ticket_reads(
                ticket_id,
                key=key,
                board_id=merged.get("board_id"),
            )
        return _public_ticket(merged)


_store: Optional[Any] = None
_store_lock = threading.Lock()


def get_ticket_store():
    """Return singleton ticket store (SQLite, memory, or Firestore)."""
    global _store
    with _store_lock:
        if _store is not None:
            return _store

        from bigas.storage import get_storage
        from bigas.storage_mode import firestore_project_id, open_firestore_store, use_firestore_store

        if use_firestore_store():
            project_id = firestore_project_id()
            _store = open_firestore_store("tickets", project_id, FirestoreTicketStore)
        else:
            _store = MemoryTicketStore(get_storage().documents)

        return _store
