"""Owner credential storage."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from bigas.storage import get_storage

COLLECTION = "auth_credentials"


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def get_credential(email: str) -> Optional[Dict[str, Any]]:
    doc_id = normalize_email(email)
    if not doc_id:
        return None
    data = get_storage().documents.get(COLLECTION, doc_id)
    return data if isinstance(data, dict) else None


def set_password_hash(email: str, password_hash: str) -> Dict[str, Any]:
    doc_id = normalize_email(email)
    existing = get_credential(email) or {}
    version = int(existing.get("password_version") or 0) + 1
    record = {
        "email": doc_id,
        "password_hash": password_hash,
        "password_version": version,
        "updated_at": _now_iso(),
    }
    get_storage().documents.put(COLLECTION, doc_id, record)
    return record


def any_admin_has_password(admin_emails: set[str]) -> bool:
    for email in admin_emails:
        cred = get_credential(email)
        if cred and cred.get("password_hash"):
            return True
    return False