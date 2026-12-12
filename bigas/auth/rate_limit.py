"""Login rate limiting backed by storage."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from bigas.storage import get_storage

COLLECTION = "auth_rate_limits"
WINDOW = timedelta(minutes=5)
MAX_FAILURES = 5


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(text: str) -> Optional[datetime]:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _key_ip(ip: str) -> str:
    return f"ip:{(ip or 'unknown').strip()}"


def _key_email(email: str) -> str:
    return f"email:{(email or '').strip().lower()}"


def _check_one(doc_id: str, now: datetime) -> Tuple[bool, Optional[int]]:
    doc = get_storage().documents.get(COLLECTION, doc_id) or {}
    locked_until = _parse_iso(str(doc.get("locked_until") or ""))
    if locked_until and locked_until > now:
        retry = int((locked_until - now).total_seconds())
        return False, max(retry, 1)
    window_start = _parse_iso(str(doc.get("window_start") or ""))
    attempts = int(doc.get("failed_attempts") or 0)
    if not window_start or now - window_start > WINDOW:
        return True, None
    if attempts >= MAX_FAILURES:
        locked = now + WINDOW
        doc["locked_until"] = locked.replace(microsecond=0).isoformat()
        get_storage().documents.put(COLLECTION, doc_id, doc)
        return False, int(WINDOW.total_seconds())
    return True, None


def check_allowed(*, ip: str, email: str) -> Tuple[bool, Optional[int]]:
    """Return (allowed, retry_after_seconds)."""
    now = _now()
    for doc_id in (_key_ip(ip), _key_email(email)):
        ok, retry = _check_one(doc_id, now)
        if not ok:
            return False, retry
    return True, None


def record_failure(*, ip: str, email: str) -> None:
    now = _now()
    for doc_id in (_key_ip(ip), _key_email(email)):
        doc = get_storage().documents.get(COLLECTION, doc_id) or {}
        window_start = _parse_iso(str(doc.get("window_start") or ""))
        attempts = int(doc.get("failed_attempts") or 0)
        if not window_start or now - window_start > WINDOW:
            window_start = now
            attempts = 0
        attempts += 1
        doc["window_start"] = window_start.replace(microsecond=0).isoformat()
        doc["failed_attempts"] = attempts
        if attempts >= MAX_FAILURES:
            doc["locked_until"] = (now + WINDOW).replace(microsecond=0).isoformat()
        get_storage().documents.put(COLLECTION, doc_id, doc)


def reset_failures(*, ip: str, email: str) -> None:
    store = get_storage().documents
    for doc_id in (_key_ip(ip), _key_email(email)):
        store.delete(COLLECTION, doc_id)


def prune_expired_rate_limits(*, now: Optional[datetime] = None) -> int:
    """Delete rate-limit rows that are no longer inside a window or lock."""
    now = now or _now()
    store = get_storage().documents
    stale: list[str] = []
    for doc_id, doc in store.iter_collection(COLLECTION):
        data = doc or {}
        locked_until = _parse_iso(str(data.get("locked_until") or ""))
        if locked_until and locked_until > now:
            continue
        window_start = _parse_iso(str(data.get("window_start") or ""))
        if window_start and now - window_start <= WINDOW:
            continue
        stale.append(doc_id)
    deleted = 0
    for doc_id in stale:
        if store.delete(COLLECTION, doc_id):
            deleted += 1
    return deleted