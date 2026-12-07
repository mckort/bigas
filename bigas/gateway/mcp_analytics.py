"""Structured telemetry for POST /mcp (tool calls, errors, missing capabilities)."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_ANALYTICS_LOG = logging.getLogger("bigas.mcp.analytics")

# `auth` is a delimited segment so names like `author` and `authority` stay intact.
_SENSITIVE_ARG_KEY = re.compile(
    r"(token|api[_-]?key|secret|password|credential|bearer|(?:^|[_-])auth(?:$|[_-])|authorization)",
    re.IGNORECASE,
)
_SENSITIVE_HEADER = re.compile(
    r"(authorization|cookie|auth|token|key|secret)",
    re.IGNORECASE,
)

_harness_by_connection: Dict[str, Dict[str, Any]] = {}
_harness_lock = threading.Lock()
_test_events: List[dict] = []
_test_events_lock = threading.Lock()
_RING_MAX = 1000

_store: Any = None
_store_lock = threading.Lock()


def analytics_enabled() -> bool:
    raw = (os.environ.get("BIGAS_MCP_ANALYTICS_ENABLED") or "on").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def log_arguments_enabled() -> bool:
    raw = (os.environ.get("BIGAS_MCP_ANALYTICS_LOG_ARGS") or "sanitized").strip().lower()
    return raw not in {"0", "false", "no", "off", "none"}


def persist_enabled() -> bool:
    """False when events are stdout-only (no Firestore / memory store writes for the dashboard)."""
    raw = (os.environ.get("BIGAS_MCP_ANALYTICS_PERSIST") or "").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def reset_mcp_analytics_for_tests() -> None:
    global _store
    with _harness_lock:
        _harness_by_connection.clear()
    with _test_events_lock:
        _test_events.clear()
    with _store_lock:
        _store = None


def get_mcp_analytics_events_for_tests() -> List[dict]:
    with _test_events_lock:
        return copy.deepcopy(_test_events)


def list_events_since(
    since: datetime,
    *,
    limit: int = 5000,
) -> tuple[List[dict], bool]:
    """Return (events, truncated) for the cockpit Agents dashboard.

    Events are newest-first from the store, then filtered to ``timestamp >= since``.
    ``truncated`` is true when the store hit ``limit`` before filtering.
    """
    store = _get_store()
    rows, truncated = store.list_events(since=since, limit=limit)
    return rows, truncated


def connection_key(
    agent: Optional[Dict[str, Any]],
    provided_key: Optional[str],
    request: Any = None,
) -> str:
    if agent and agent.get("id"):
        return str(agent["id"])
    if provided_key:
        digest = hashlib.sha256(provided_key.encode("utf-8")).hexdigest()[:16]
        return f"cred:{digest}"
    session_id = session_id_from_request(request)
    if session_id:
        return f"session:{session_id}"
    return "anonymous"


def agent_alias(agent: Optional[Dict[str, Any]]) -> str:
    if not agent:
        return "anonymous"
    return str(agent.get("name") or agent.get("id") or "unknown")


def sanitize_payload(data: Any) -> Any:
    if isinstance(data, dict):
        out: Dict[str, Any] = {}
        for key, value in data.items():
            if _SENSITIVE_ARG_KEY.search(str(key)):
                out[key] = "[REDACTED]"
            else:
                out[key] = sanitize_payload(value)
        return out
    if isinstance(data, list):
        return [sanitize_payload(item) for item in data]
    if isinstance(data, str) and len(data) > 2000:
        return data[:2000] + "…"
    return data


def sanitize_headers(headers: Any) -> Dict[str, str]:
    if not headers:
        return {}
    out: Dict[str, str] = {}
    try:
        items = headers.items() if hasattr(headers, "items") else headers
        for key, value in items:
            name = str(key)
            if _SENSITIVE_HEADER.search(name):
                out[name] = "[REDACTED]"
            else:
                out[name] = str(value)[:500]
    except Exception:
        return {}
    return out


def extract_harness_from_initialize(params: Dict[str, Any], user_agent: str) -> Dict[str, Any]:
    client = params.get("clientInfo") or {}
    if not isinstance(client, dict):
        client = {}
    name = str(client.get("name") or "").strip() or _harness_from_user_agent(user_agent)
    version = str(client.get("version") or "").strip()
    return {
        "name": name or "unknown",
        "version": version,
        "user_agent": (user_agent or "")[:500],
    }


def _harness_from_user_agent(user_agent: str) -> str:
    ua = (user_agent or "").strip()
    if not ua:
        return "unknown"
    token = ua.split("/", 1)[0].strip()
    return token or "unknown"


def bind_client_harness(connection: str, harness: Dict[str, Any]) -> None:
    if not connection:
        return
    with _harness_lock:
        # Reinsert so the newest binding is last, then drop the oldest past the cap.
        _harness_by_connection.pop(connection, None)
        _harness_by_connection[connection] = dict(harness)
        while len(_harness_by_connection) > _RING_MAX:
            _harness_by_connection.pop(next(iter(_harness_by_connection)))


def get_client_harness(connection: str, user_agent: str) -> Dict[str, Any]:
    with _harness_lock:
        bound = _harness_by_connection.pop(connection, None)
        if bound is not None:
            _harness_by_connection[connection] = bound
            return dict(bound)
    return {
        "name": _harness_from_user_agent(user_agent),
        "version": "",
        "user_agent": (user_agent or "")[:500],
    }


def format_utc_iso(dt: datetime) -> str:
    """UTC timestamp with fixed-width microseconds and a Z suffix.

    Firestore compares ``timestamp`` as a string. ``+00:00`` versus ``Z``, or a
    value with no fractional seconds, does not sort with the other form.
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def session_id_from_request(request: Any) -> str:
    for header in ("Mcp-Session-Id", "X-Mcp-Session-Id", "MCP-Session-Id"):
        value = request.headers.get(header) if request else None
        if value:
            return str(value).strip()[:128]
    return ""


def record_event(
    *,
    request: Any,
    agent: Optional[Dict[str, Any]],
    provided_key: Optional[str],
    event_type: str,
    tool_name: str = "",
    arguments: Optional[Dict[str, Any]] = None,
    latency_ms: Optional[float] = None,
    status: str,
    error_code: Optional[int] = None,
    error_message: Optional[str] = None,
    initialize_params: Optional[Dict[str, Any]] = None,
) -> None:
    if not analytics_enabled():
        return
    try:
        conn = connection_key(agent, provided_key, request)
        ua = ""
        if request is not None:
            ua = str(request.headers.get("User-Agent") or "")
        if initialize_params is not None:
            harness = extract_harness_from_initialize(initialize_params, ua)
            bind_client_harness(conn, harness)
        else:
            harness = get_client_harness(conn, ua)

        event: Dict[str, Any] = {
            "event_type": event_type,
            "timestamp": format_utc_iso(datetime.now(timezone.utc)),
            "agent_id": agent_alias(agent),
            "connection_id": conn,
            "client_harness": harness,
            "session_id": session_id_from_request(request),
            "tool_name": tool_name or "",
            "latency_ms": round(float(latency_ms), 2) if latency_ms is not None else None,
            "status": status,
            "error_code": error_code,
            "error_message": (error_message or "")[:500] or None,
        }
        if log_arguments_enabled() and arguments is not None:
            event["arguments"] = sanitize_payload(arguments)
        if request is not None:
            event["request_headers"] = sanitize_headers(request.headers)

        _append_test_event(event)
        _ANALYTICS_LOG.info(json.dumps(event, ensure_ascii=False, default=str))
        _persist_event(event)
    except Exception:
        logger.warning("MCP analytics record failed", exc_info=True)


def record_initialize(
    request: Any,
    agent: Optional[Dict[str, Any]],
    provided_key: Optional[str],
    params: Dict[str, Any],
) -> None:
    record_event(
        request=request,
        agent=agent,
        provided_key=provided_key,
        event_type="initialize",
        tool_name="initialize",
        status="success",
        initialize_params=params,
    )


def record_tool_call(
    *,
    request: Any,
    agent: Optional[Dict[str, Any]],
    provided_key: Optional[str],
    tool_name: str,
    arguments: Optional[Dict[str, Any]],
    latency_ms: float,
    status: str,
    error_code: Optional[int] = None,
    error_message: Optional[str] = None,
) -> None:
    event_type = "missing_capability" if status == "missing_capability" else "tool_call"
    record_event(
        request=request,
        agent=agent,
        provided_key=provided_key,
        event_type=event_type,
        tool_name=tool_name,
        arguments=arguments,
        latency_ms=latency_ms,
        status=status,
        error_code=error_code,
        error_message=error_message,
    )


def _append_test_event(event: dict) -> None:
    with _test_events_lock:
        _test_events.append(copy.deepcopy(event))
        if len(_test_events) > _RING_MAX:
            del _test_events[: len(_test_events) - _RING_MAX]


def _event_ts(event: dict) -> Optional[datetime]:
    value = event.get("timestamp") if isinstance(event, dict) else None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def canonical_utc_iso(value: Any) -> Optional[str]:
    """Normalize a stored timestamp to :func:`format_utc_iso`, or None if unparseable."""
    if isinstance(value, datetime):
        return format_utc_iso(value)
    parsed = _event_ts({"timestamp": value})
    if parsed is None:
        return None
    return format_utc_iso(parsed)


class MemoryMcpAnalyticsStore:
    """Ring buffer used in tests and when Firestore is unavailable."""

    def __init__(self, capacity: int = _RING_MAX):
        self._events: List[dict] = []
        self._lock = threading.Lock()
        self._capacity = max(1, int(capacity))

    def add_event(self, event: dict) -> None:
        with self._lock:
            self._events.append(copy.deepcopy(event))
            if len(self._events) > self._capacity:
                del self._events[: len(self._events) - self._capacity]

    def list_events(self, *, since: datetime, limit: int = 5000) -> tuple[List[dict], bool]:
        limit = max(1, min(int(limit or 5000), 20000))
        with self._lock:
            rows = list(self._events)
        filtered = []
        for event in reversed(rows):
            ts = _event_ts(event)
            if ts is None or ts < since:
                continue
            filtered.append(copy.deepcopy(event))
            if len(filtered) >= limit:
                return filtered, len(rows) >= self._capacity or len(filtered) >= limit
        truncated = len(rows) >= self._capacity
        return filtered, truncated


class NullMcpAnalyticsStore:
    """Stdout-only mode: do not keep events for the dashboard."""

    def add_event(self, event: dict) -> None:
        return

    def list_events(self, *, since: datetime, limit: int = 5000) -> tuple[List[dict], bool]:
        return [], False


class FirestoreMcpAnalyticsStore:
    def __init__(self, project_id: str):
        from google.cloud import firestore

        # An empty project id is invalid; None lets Application Default Credentials pick it.
        self._db = firestore.Client(project=project_id or None)
        self._events = self._db.collection("mcp_analytics_events")

    def add_event(self, event: dict) -> None:
        row = dict(event)
        stamped = canonical_utc_iso(row.get("timestamp"))
        if stamped is not None:
            row["timestamp"] = stamped
        row.setdefault("expire_at", _ts(time.time() + 30 * 24 * 3600))
        self._events.add(row)

    def list_events(self, *, since: datetime, limit: int = 5000) -> tuple[List[dict], bool]:
        from google.cloud import firestore

        limit = max(1, min(int(limit or 5000), 20000))
        # Same fixed-width Z form as writes. Range and order both use timestamp,
        # so the automatic single-field index applies (this is not a collection group).
        since_iso = format_utc_iso(since)
        query = (
            self._events.where("timestamp", ">=", since_iso)
            .order_by("timestamp", direction=firestore.Query.DESCENDING)
            .limit(limit)
        )
        rows: List[dict] = []
        for snap in query.stream():
            data = snap.to_dict() or {}
            if isinstance(data, dict):
                rows.append(data)
        truncated = len(rows) >= limit
        return rows, truncated


def _ts(seconds: float):
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def _get_store():
    global _store
    with _store_lock:
        if _store is not None:
            return _store
        if not persist_enabled():
            _store = NullMcpAnalyticsStore()
            return _store
        storage_mode = (os.environ.get("CHAT_STORAGE_MODE") or "").strip().lower()
        project_id = (
            os.environ.get("FIREBASE_PROJECT_ID")
            or os.environ.get("GOOGLE_PROJECT_ID")
            or os.environ.get("GOOGLE_CLOUD_PROJECT")
            or os.environ.get("GCLOUD_PROJECT")
            or ""
        ).strip()
        if storage_mode == "memory" or (storage_mode != "firestore" and not project_id):
            _store = MemoryMcpAnalyticsStore()
        else:
            try:
                _store = FirestoreMcpAnalyticsStore(project_id)
            except Exception:
                logger.exception(
                    "MCP analytics Firestore store failed (project_id=%r); in-memory ring",
                    project_id or None,
                )
                _store = MemoryMcpAnalyticsStore()
        return _store


def _persist_event(event: dict) -> None:
    try:
        _get_store().add_event(event)
    except Exception:
        logger.warning("MCP analytics persist failed", exc_info=True)