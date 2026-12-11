"""
LLM usage from Cloud Run / Cloud Logging ``llm_usage`` JSON lines.

Covers Gemini, OpenAI, and future Claude calls that go through ``get_llm_client``
(``LoggingLLMClient``) and emit ``event: llm_usage`` structured logs.
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

from bigas.llm.usage import TokenUsage, billed_output_tokens, estimate_cost_usd
from bigas.providers.usage.base import UsageEvent, UsageProvider, usage_provider_enabled

logger = logging.getLogger(__name__)

_LOGGING_ENTRIES_URL = "https://logging.googleapis.com/v2/entries:list"


def _project_id() -> str:
    return (
        (os.environ.get("GOOGLE_CLOUD_PROJECT") or "").strip()
        or (os.environ.get("GOOGLE_PROJECT_ID") or "").strip()
        or (os.environ.get("GCP_PROJECT") or "").strip()
    )


# Extra GCP projects scanned when ``BIGAS_LLM_USAGE_PROJECTS`` is unset.
# Runtime SA needs logging.viewer (and BigQuery read for billing) on each.
SHARED_VM_GCP_PROJECT = "multiple-websites-491407"
_DEFAULT_EXTRA_USAGE_PROJECTS = (
    "vcfieldassistant",
    "auralearn-491309",
    SHARED_VM_GCP_PROJECT,
)

# Always scanned for Cloud Billing / logs even when BIGAS_LLM_USAGE_PROJECTS
# overrides the default list (VFA, AURA, SHARED_VM).
_ALWAYS_USAGE_PROJECTS = _DEFAULT_EXTRA_USAGE_PROJECTS


def _usage_project_ids(home_project: str) -> List[str]:
    """Projects whose Cloud Logging llm_usage / GCP billing rows we scan.

    ``BIGAS_LLM_USAGE_PROJECTS`` is a comma-separated override for the base
    list. Default is the home GCP project plus VFA, AURA, and the shared
    multi-site VM. Portfolio extras (``vcfieldassistant``, ``auralearn-491309``,
    ``multiple-websites-491407``) are always appended so invoice/list-price
    lines are not dropped by an incomplete override.
    """
    from bigas.modules.finance.settings import get_finance_config

    raw = (get_finance_config().bigas_llm_usage_projects or "").strip()
    if raw:
        ids = [p.strip() for p in raw.split(",") if p.strip()]
    else:
        ids = [home_project] if home_project else []
        for extra in _DEFAULT_EXTRA_USAGE_PROJECTS:
            if extra and extra != home_project:
                ids.append(extra)
    for required in _ALWAYS_USAGE_PROJECTS:
        if required and required not in ids:
            ids.append(required)
    seen = set()
    out: List[str] = []
    for pid in ids:
        if pid and pid not in seen:
            seen.add(pid)
            out.append(pid)
    return out


def _parse_log_payload(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    jp = entry.get("jsonPayload")
    if isinstance(jp, dict) and jp.get("event") == "llm_usage":
        return jp

    # logger.info(json.dumps(...)) often lands in textPayload as a JSON string.
    tp = entry.get("textPayload")
    if isinstance(tp, str) and tp.strip():
        text = tp.strip()
        # Prefer a full-line JSON object.
        if text.startswith("{") and '"llm_usage"' in text:
            try:
                data = json.loads(text)
                if isinstance(data, dict) and data.get("event") == "llm_usage":
                    return data
            except json.JSONDecodeError:
                pass
        # Sometimes the JSON is embedded after a log prefix.
        # Use re.DOTALL so .* matches newlines in multi-line JSON payloads.
        m = re.search(r"\{.*\"event\"\s*:\s*\"llm_usage\".*\}", text, re.DOTALL)
        if m:
            try:
                data = json.loads(m.group(0))
                if isinstance(data, dict) and data.get("event") == "llm_usage":
                    return data
            except json.JSONDecodeError:
                pass
    return None


def _optional_int(data: Dict[str, Any], key: str) -> Optional[int]:
    val = data.get(key)
    if val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _reestimated_cost_usd(
    *,
    model: Optional[str],
    prompt: Optional[int],
    candidates: Optional[int],
    thoughts: Optional[int],
    total: Optional[int],
    cached: Optional[int],
    logged: Optional[float],
) -> Optional[float]:
    """Prefer a live list-price from token counts so old logs that omitted thinking get corrected."""
    if model:
        recomputed = estimate_cost_usd(
            model,
            TokenUsage(
                prompt_tokens=prompt,
                candidates_tokens=candidates,
                thoughts_tokens=thoughts,
                total_tokens=total,
                cached_content_tokens=cached,
            ),
        )
        if recomputed is not None:
            return recomputed
    return logged


def _feature_matches(feature: str, prefix: Optional[str]) -> bool:
    if not prefix:
        return True
    p = prefix.strip()
    if not p:
        return True
    return feature.startswith(p) or feature == p.rstrip("_")


class CloudRunLlmUsageProvider(UsageProvider):
    name = "llm_logs"
    display_name = "LLM Cloud Logging"

    @classmethod
    def is_configured(cls) -> bool:
        return usage_provider_enabled("llm_logs") and bool(_project_id())

    def __init__(self) -> None:
        self._project = _project_id()
        if not self._project:
            raise ValueError(
                "GOOGLE_CLOUD_PROJECT (or GOOGLE_PROJECT_ID) is required "
                "for CloudRunLlmUsageProvider"
            )

    def fetch_usage(
        self,
        *,
        start: datetime,
        end: datetime,
        feature_prefix: Optional[str] = None,
    ) -> List[UsageEvent]:
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        start = start.astimezone(timezone.utc)
        end = end.astimezone(timezone.utc)

        extra = (os.environ.get("BIGAS_CTO_USAGE_LOG_FILTER") or "").strip()
        # Match both structured jsonPayload and textPayload JSON lines.
        filter_parts = [
            f'timestamp>="{start.isoformat().replace("+00:00", "Z")}"',
            f'timestamp<="{end.isoformat().replace("+00:00", "Z")}"',
            '(jsonPayload.event="llm_usage" OR textPayload:"llm_usage")',
        ]
        if extra:
            filter_parts.append(f"({extra})")
        filter_str = " AND ".join(filter_parts)

        events: List[UsageEvent] = []
        failures: List[str] = []
        projects = _usage_project_ids(self._project)
        for project in projects:
            try:
                events.extend(
                    self._fetch_project_events(
                        project=project,
                        filter_str=filter_str,
                        feature_prefix=feature_prefix,
                        start=start,
                    )
                )
            except Exception as e:
                logger.warning(
                    "Cloud Logging llm_usage failed for project %s: %s",
                    project,
                    e,
                )
                failures.append(f"{project}: {e}")
        # Zero events from a project that answered is success. Raise only when
        # every scanned project failed, so one error cannot drop the others.
        if projects and len(failures) >= len(projects):
            raise RuntimeError(
                "Cloud Logging llm_usage failed: " + "; ".join(failures)
            )
        if failures:
            logger.warning(
                "Cloud Logging llm_usage partial failure (kept %s events): %s",
                len(events),
                "; ".join(failures),
            )
        return events

    def _fetch_project_events(
        self,
        *,
        project: str,
        filter_str: str,
        feature_prefix: Optional[str],
        start: datetime,
    ) -> List[UsageEvent]:
        events: List[UsageEvent] = []
        page_token: Optional[str] = None
        pages = 0
        max_pages = 20

        while pages < max_pages:
            pages += 1
            body: Dict[str, Any] = {
                "resourceNames": [f"projects/{project}"],
                "filter": filter_str,
                "orderBy": "timestamp desc",
                "pageSize": 1000,
            }
            if page_token:
                body["pageToken"] = page_token

            try:
                payload = self._list_entries(body)
            except Exception as e:
                # Fail the whole project fetch; do not return partial pages.
                raise RuntimeError(
                    f"Cloud Logging entries:list failed for project {project}: {e}"
                ) from e

            for entry in payload.get("entries") or []:
                if not isinstance(entry, dict):
                    continue
                data = _parse_log_payload(entry)
                if not data:
                    continue
                feature = str(data.get("feature") or "").strip() or "llm"
                if not _feature_matches(feature, feature_prefix):
                    continue
                attempt = data.get("attempt")
                if attempt not in (None, "total") and str(attempt).isdigit():
                    continue

                ts = (entry.get("timestamp") or start.isoformat()).strip()
                source_id = (
                    (entry.get("insertId") or "").strip()
                    or f"{project}:{feature}:{ts}:{data.get('model')}"
                )
                prompt = _optional_int(data, "prompt_tokens")
                candidates = _optional_int(data, "candidates_tokens")
                thoughts = _optional_int(data, "thoughts_tokens")
                total = _optional_int(data, "total_tokens")
                cached = _optional_int(data, "cached_content_tokens")
                logged_est: Optional[float] = None
                raw_est = data.get("est_cost_usd")
                if raw_est is not None:
                    try:
                        logged_est = float(raw_est)
                    except (TypeError, ValueError):
                        logged_est = None
                model = str(data.get("model")).strip() if data.get("model") else None
                usage = TokenUsage(
                    prompt_tokens=prompt,
                    candidates_tokens=candidates,
                    thoughts_tokens=thoughts,
                    total_tokens=total,
                    cached_content_tokens=cached,
                )
                est_f = _reestimated_cost_usd(
                    model=model,
                    prompt=prompt,
                    candidates=candidates,
                    thoughts=thoughts,
                    total=total,
                    cached=cached,
                    logged=logged_est,
                )
                billed_out = billed_output_tokens(usage)

                duration_ms = None
                raw_duration = data.get("duration_ms")
                if raw_duration is not None:
                    try:
                        duration_ms = int(raw_duration)
                    except (TypeError, ValueError):
                        duration_ms = None
                    if duration_ms is not None and duration_ms <= 0:
                        duration_ms = None
                events.append(
                    UsageEvent(
                        provider=self.name,
                        source_id=source_id,
                        started_at=ts,
                        feature=feature,
                        model=model,
                        input_tokens=prompt,
                        output_tokens=billed_out,
                        total_tokens=total,
                        est_cost_usd=est_f,
                        cost_estimate=bool(data.get("cost_estimate")) or est_f is not None,
                        duration_ms=duration_ms,
                        meta={
                            "phase": data.get("phase"),
                            "attempts": data.get("attempts"),
                            "attempt": data.get("attempt"),
                            "app": data.get("app"),
                            "gcp_project": data.get("gcp_project") or project,
                            "model_tier": data.get("model_tier"),
                            "analysis_pass": data.get("analysis_pass"),
                            "empty_fallback": data.get("empty_fallback"),
                            "empty_response": data.get("empty_response"),
                            "thinking_budget": data.get("thinking_budget"),
                            "thoughts_tokens": thoughts,
                        },
                    )
                )

            page_token = payload.get("nextPageToken")
            if not page_token:
                break

        return events

    def _list_entries(self, body: Dict[str, Any]) -> Dict[str, Any]:
        token = self._access_token()
        resp = requests.post(
            _LOGGING_ENTRIES_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json=body,
            timeout=60,
        )
        if resp.status_code >= 400:
            raise RuntimeError(
                f"Cloud Logging API error {resp.status_code}: {resp.text[:400]}"
            )
        data = resp.json() if resp.text else {}
        if not isinstance(data, dict):
            raise RuntimeError("Cloud Logging API returned unexpected payload")
        return data

    def _access_token(self) -> str:
        try:
            import google.auth
            import google.auth.transport.requests
        except ImportError as e:
            raise RuntimeError(
                "google-auth is required to query Cloud Logging"
            ) from e

        creds, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/logging.read"]
        )
        creds.refresh(google.auth.transport.requests.Request())
        if not creds.token:
            raise RuntimeError("Failed to obtain Google access token for Logging")
        return creds.token
