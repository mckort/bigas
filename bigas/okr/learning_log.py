"""Persistent OKR impact learnings (cross-project, survives activity retention)."""

from __future__ import annotations

import os
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

_VERDICTS = frozenset({"keep", "kill", "unclear"})


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_learning_entry(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    entry_id = str(raw.get("id") or "").strip() or str(uuid.uuid4())
    verdict = str(raw.get("verdict") or "").strip().lower()
    if verdict not in _VERDICTS:
        verdict = "unclear"
    override_verdict = str(raw.get("override_verdict") or "").strip().lower()
    if override_verdict and override_verdict not in _VERDICTS:
        override_verdict = ""
    effective = override_verdict or verdict
    return {
        "id": entry_id,
        "card_id": str(raw.get("card_id") or "").strip(),
        "card_key": str(raw.get("card_key") or "").strip().upper(),
        "card_title": str(raw.get("card_title") or "").strip()[:240],
        "objective_id": str(raw.get("objective_id") or "").strip(),
        "objective_key": str(raw.get("objective_key") or "").strip().upper(),
        "project_key": str(raw.get("project_key") or "").strip().upper(),
        "target_kr": str(raw.get("target_kr") or raw.get("parent_kr_id") or "").strip(),
        "metric": str(raw.get("metric") or "").strip()[:240],
        "predicted_effect": str(raw.get("predicted_effect") or "").strip()[:240],
        "verdict": verdict,
        "reason": str(raw.get("reason") or "").strip()[:500],
        "reviewed_at": str(raw.get("reviewed_at") or "").strip() or _utcnow(),
        "baseline_value": raw.get("baseline_value"),
        "measured_value": raw.get("measured_value"),
        "days_window": int(raw.get("days_window") or 0) or None,
        "override_verdict": override_verdict or None,
        "override_reason": str(raw.get("override_reason") or "").strip()[:500] or None,
        "override_at": str(raw.get("override_at") or "").strip() or None,
        "override_by": str(raw.get("override_by") or "").strip() or None,
        "effective_verdict": effective,
        "suggest_cross_project": bool(raw.get("suggest_cross_project", effective == "keep")),
    }


def normalize_learning_log(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        entry = normalize_learning_entry(item)
        if not entry:
            continue
        if entry["id"] in seen:
            entry["id"] = str(uuid.uuid4())
        seen.add(entry["id"])
        out.append(entry)
    return out


def format_learning_log_for_prompt(
    entries: Sequence[Dict[str, Any]],
    *,
    project_key: str = "",
    include_other_projects: bool = True,
    limit: int = 24,
) -> str:
    """Markdown block for research / plan prompts."""
    if not entries:
        return ""
    proj = (project_key or "").strip().upper()
    local: List[Dict[str, Any]] = []
    other: List[Dict[str, Any]] = []
    for item in entries:
        pk = str(item.get("project_key") or "").upper()
        if proj and pk == proj:
            local.append(item)
        elif include_other_projects and pk and pk != proj:
            other.append(item)
        elif not proj:
            local.append(item)
    lines = ["### Objective learnings (keep / kill history)", ""]
    lines.append(
        "Do not repeat tactics marked KILL. Expand or adapt tactics marked KEEP. "
        "UNCLEAR means the metric could not be measured — do not invent numbers."
    )
    if include_other_projects and other:
        lines.append("")
        lines.append("#### Other projects (similar OKRs)")
        for item in other[:limit]:
            lines.append(_prompt_line(item, cross_project=True))
    if local:
        lines.append("")
        lines.append("#### This objective / project")
        for item in local[:limit]:
            lines.append(_prompt_line(item, cross_project=False))
    return "\n".join(lines).strip()


def _prompt_line(item: Dict[str, Any], *, cross_project: bool) -> str:
    tag = (item.get("effective_verdict") or item.get("verdict") or "unclear").upper()
    reason = (item.get("override_reason") or item.get("reason") or "").strip()
    metric = item.get("metric") or "?"
    title = item.get("card_title") or item.get("card_key") or "card"
    proj = item.get("project_key") or ""
    prefix = f"[{tag}]"
    if cross_project and proj:
        prefix = f"[{tag}] ({proj})"
    hint = ""
    if tag == "KEEP" and cross_project and item.get("suggest_cross_project"):
        hint = " — consider similar work on comparable OKRs"
    elif tag == "KILL":
        hint = " — DO NOT repeat this tactic"
    return f"- {prefix} {title} | metric: {metric} | {reason}{hint}"


def format_learning_log_evidence(entries: Sequence[Dict[str, Any]]) -> str:
    if not entries:
        return "(No impact learnings recorded yet.)"
    lines = ["OKR impact learnings (automated + manual overrides):"]
    for item in entries[-20:]:
        lines.append(
            f"- [{item.get('effective_verdict')}] {item.get('card_key')}: "
            f"{item.get('card_title')} — {item.get('override_reason') or item.get('reason')}"
        )
    return "\n".join(lines)


class MemoryOkrLearningStore:
    def __init__(self) -> None:
        self._entries: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def list_all(self) -> List[Dict[str, Any]]:
        with self._lock:
            items = [dict(v) for v in self._entries.values()]
        return sorted(items, key=lambda e: e.get("reviewed_at") or "", reverse=True)

    def get(self, entry_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            item = self._entries.get(entry_id)
            return dict(item) if item else None

    def put(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        norm = normalize_learning_entry(entry)
        if not norm:
            raise ValueError("invalid learning entry")
        with self._lock:
            self._entries[norm["id"]] = norm
            return dict(norm)

    def patch(self, entry_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        with self._lock:
            current = self._entries.get(entry_id)
            if not current:
                return None
            merged = {**current, **fields}
            norm = normalize_learning_entry(merged)
            if not norm:
                return None
            self._entries[entry_id] = norm
            return dict(norm)


class FirestoreOkrLearningStore:
    """Collection ``bigas_okr_learnings`` — not touched by chat activity cleanup."""

    def __init__(self, project_id: str) -> None:
        from google.cloud import firestore

        self._col = firestore.Client(project=project_id or None).collection("bigas_okr_learnings")

    def list_all(self) -> List[Dict[str, Any]]:
        docs = self._col.stream()
        items = [normalize_learning_entry(doc.to_dict()) for doc in docs if doc.exists]
        return sorted(
            [i for i in items if i],
            key=lambda e: e.get("reviewed_at") or "",
            reverse=True,
        )

    def get(self, entry_id: str) -> Optional[Dict[str, Any]]:
        snap = self._col.document(entry_id).get()
        if not snap.exists:
            return None
        return normalize_learning_entry(snap.to_dict())

    def put(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        norm = normalize_learning_entry(entry)
        if not norm:
            raise ValueError("invalid learning entry")
        self._col.document(norm["id"]).set(norm, merge=True)
        snap = self._col.document(norm["id"]).get()
        return normalize_learning_entry(snap.to_dict()) or norm

    def patch(self, entry_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        current = self.get(entry_id)
        if not current:
            return None
        merged = {**current, **fields}
        return self.put(merged)


_store = None
_store_lock = threading.Lock()


def get_learning_store():
    global _store
    with _store_lock:
        if _store is not None:
            return _store
        mode = (os.environ.get("CHAT_STORAGE_MODE") or "").strip().lower()
        project_id = (os.environ.get("FIREBASE_PROJECT_ID") or os.environ.get("GOOGLE_PROJECT_ID") or "").strip()
        if mode == "memory" or (mode != "firestore" and not project_id):
            _store = MemoryOkrLearningStore()
        else:
            try:
                _store = FirestoreOkrLearningStore(project_id)
            except Exception:
                _store = MemoryOkrLearningStore()
        return _store


def reset_learning_store_for_tests() -> None:
    global _store
    with _store_lock:
        _store = MemoryOkrLearningStore()


def ticket_keys_for_user(tickets: Sequence[Dict[str, Any]]) -> set[str]:
    """Uppercase issue keys owned by the caller. Empty keys are omitted."""
    keys: set[str] = set()
    for ticket in tickets:
        key = str((ticket or {}).get("key") or "").strip().upper()
        if key:
            keys.add(key)
    return keys


def learning_matches_ticket_keys(entry: Dict[str, Any], keys: set[str]) -> bool:
    """True when the learning's objective or card key is one of `keys`."""
    if not keys or not isinstance(entry, dict):
        return False
    for field in ("objective_key", "card_key"):
        key = str(entry.get(field) or "").strip().upper()
        if key and key in keys:
            return True
    return False


def learning_id_for_card(card_id: str) -> str:
    cid = (card_id or "").strip()
    if not cid:
        return ""
    return f"learning-{cid}"


def existing_learning_for_card(
    card_id: str,
    *,
    objective: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Return the learning already stored for this card, if one exists."""
    cid = (card_id or "").strip()
    if not cid:
        return None
    store = get_learning_store()
    direct_id = learning_id_for_card(cid)
    if direct_id:
        direct = store.get(direct_id)
        if direct and str(direct.get("card_id") or "").strip() == cid:
            return direct
    if objective:
        for item in objective.get("okr_learning_log") or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("card_id") or "").strip() != cid:
                continue
            found_id = str(item.get("id") or "").strip()
            if not found_id:
                continue
            stored = store.get(found_id)
            if stored:
                return stored
            norm = normalize_learning_entry(item)
            if norm:
                return norm
    for item in store.list_all():
        if str(item.get("card_id") or "").strip() == cid:
            return item
    return None


def append_objective_learning(
    store: Any,
    *,
    objective: Dict[str, Any],
    entry: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Merge entry into the Objective ticket and global learnings store."""
    log = normalize_learning_log(objective.get("okr_learning_log"))
    replaced = False
    for idx, item in enumerate(log):
        if item.get("card_id") == entry.get("card_id") or item.get("card_key") == entry.get("card_key"):
            log[idx] = entry
            replaced = True
            break
    if not replaced:
        log.append(entry)
    log = normalize_learning_log(log)
    ticket_id = objective.get("ticket_id") or ""
    if ticket_id:
        store.update_ticket(ticket_id, okr_learning_log=log)
    get_learning_store().put(entry)
    return log