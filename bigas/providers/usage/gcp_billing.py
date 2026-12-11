"""GCP invoice costs from Cloud Billing export to BigQuery.

One event per project, service, and SKU in the window. Gemini on the invoice is
``gcp.gemini_invoice`` so it is not mixed with ``llm_logs`` list-price.

Export ``cost`` is the billing-account currency. ``currency_conversion_rate``
is USD to that currency, so amounts are divided by the rate before they are
reported as USD.
"""
from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import requests

from bigas.providers.usage.base import UsageEvent, UsageProvider, usage_provider_enabled
from bigas.providers.usage.llm_logs import _project_id, _usage_project_ids

logger = logging.getLogger(__name__)

_BQ_QUERIES_URL = "https://bigquery.googleapis.com/bigquery/v2/projects/{project}/queries"
_BQ_DATASETS_URL = (
    "https://bigquery.googleapis.com/bigquery/v2/projects/{project}/datasets"
)
_BQ_TABLES_URL = (
    "https://bigquery.googleapis.com/bigquery/v2/projects/{project}"
    "/datasets/{dataset}/tables"
)
_EXPORT_TABLE_PREFIXES = (
    "gcp_billing_export_v1_",
    "gcp_billing_export_resource_v1_",
)

_SERVICE_FEATURES: Tuple[Tuple[str, str], ...] = (
    ("cloud firestore", "gcp.firestore"),
    ("firebase firestore", "gcp.firestore"),
    ("cloud datastore", "gcp.firestore"),
    ("cloud run", "gcp.cloud_run"),
    ("cloud logging", "gcp.logging"),
    ("stackdriver logging", "gcp.logging"),
    ("artifact registry", "gcp.artifact_registry"),
    ("cloud storage", "gcp.storage"),
    ("secret manager", "gcp.secret_manager"),
    ("cloud scheduler", "gcp.cloud_scheduler"),
    ("cloud build", "gcp.cloud_build"),
    ("cloud pub/sub", "gcp.pubsub"),
    ("vertex ai", "gcp.gemini_invoice"),
    ("generative language", "gcp.gemini_invoice"),
    ("gemini api", "gcp.gemini_invoice"),
    ("app engine", "gcp.app_engine"),
    ("cloud functions", "gcp.functions"),
    ("compute engine", "gcp.compute"),
    ("cloud monitoring", "gcp.monitoring"),
    ("bigquery", "gcp.bigquery"),
    ("networking", "gcp.networking"),
)


# Shared VM / AuraLearn bill here; export lands in this project's BigQuery.
_SHARED_VM_BILLING_EXPORT_PROJECT = "multiple-websites-491407"


def _dataset_id() -> str:
    from bigas.modules.finance.settings import get_finance_config

    return get_finance_config().bigas_gcp_billing_dataset.strip()


def _billing_export_projects(home_project: str) -> List[str]:
    """GCP projects whose ``gcp_billing`` datasets may hold export tables.

    Default: home project (Firebase Payment export) + ``multiple-websites-491407``
    (My Billing Account / Shared VM export). Override with
    ``BIGAS_GCP_BILLING_PROJECTS`` (CSV).
    """
    from bigas.modules.finance.settings import get_finance_config

    raw = (get_finance_config().bigas_gcp_billing_projects or "").strip()
    if raw:
        out: List[str] = []
        for part in raw.split(","):
            pid = part.strip()
            if pid and pid not in out:
                out.append(pid)
        return out
    out = []
    for pid in (home_project, _SHARED_VM_BILLING_EXPORT_PROJECT):
        p = (pid or "").strip()
        if p and p not in out:
            out.append(p)
    return out


def _export_account_suffix(table_name: str) -> Optional[str]:
    """Billing-account suffix on a standard or resource export table name."""
    for prefix in _EXPORT_TABLE_PREFIXES:
        if table_name.startswith(prefix):
            suffix = table_name[len(prefix):]
            return suffix or None
    return None


def _preferred_export_name(names: Sequence[str], suffix: str) -> Optional[str]:
    """One table for this account: standard export, else resource-level.

    Both exports contain the same usage costs. Querying both and summing
    ``net_cost`` double-counts the account.
    """
    present = set(names)
    for prefix in _EXPORT_TABLE_PREFIXES:
        name = f"{prefix}{suffix}"
        if name in present:
            return name
    return None


def _billing_account_table_suffixes() -> List[str]:
    """Optional ``BIGAS_BILLING_ACCOUNT`` ids, as BigQuery table suffixes.

    Unset: one export table per billing account in each scanned dataset
    (standard ``gcp_billing_export_v1_*`` preferred).

    One account filters only the home project's export (see
    ``_suffixes_for_export_project``). Shared VM and AuraLearn still bill
    on ``015106-B9A502-8317B4`` in ``multiple-websites-491407.gcp_billing``.

    Two or more distinct accounts filter every scanned project. Include
    ``015106-B9A502-8317B4`` in that CSV or the Shared VM export is skipped.
    """
    from bigas.modules.finance.settings import get_finance_config

    raw = (get_finance_config().bigas_billing_account or "").strip()
    if not raw:
        return []
    out: List[str] = []
    for part in raw.split(","):
        account = part.strip()
        if not account:
            continue
        suffix = account.replace("-", "_")
        if suffix not in out:
            out.append(suffix)
    return out


def _suffixes_for_export_project(
    project: str,
    home_project: str,
    suffixes: Sequence[str],
) -> List[str]:
    """Account suffixes required when listing tables in ``project``.

    A single ``BIGAS_BILLING_ACCOUNT`` is the historical home-export filter
    (Firebase Payment). Applying that one suffix to every scanned project
    drops Shared VM (``015106-B9A502-8317B4``) and raises no error, because
    the home project still resolves. Two or more accounts are an explicit
    filter for every project. Unset means one table per account found.
    """
    if len(suffixes) != 1:
        return list(suffixes)
    if (project or "").strip() == (home_project or "").strip():
        return list(suffixes)
    return []


def shared_vm_billing_monitored(home_project: str = "") -> bool:
    """True when this install reads the multi-site VM billing export.

    The default host list includes ``multiple-websites-491407``. An explicit
    ``BIGAS_GCP_BILLING_PROJECTS`` value that omits it means this deployment
    does not run that infrastructure.
    """
    home = (home_project or _project_id()).strip()
    return _SHARED_VM_BILLING_EXPORT_PROJECT in _billing_export_projects(home)


def _billing_account_table_suffix() -> Optional[str]:
    """Backward-compatible single-suffix helper for older callers/tests."""
    suffixes = _billing_account_table_suffixes()
    return suffixes[0] if suffixes else None


def matched_service_feature(description: str) -> Optional[str]:
    """Return a known feature when the text hits a service needle, else None."""
    low = (description or "").strip().lower()
    if not low:
        return None
    for needle, feature in _SERVICE_FEATURES:
        if needle in low:
            return feature
    return None


def service_feature(description: str) -> str:
    """Map a Cloud Billing service description to a stable feature id."""
    matched = matched_service_feature(description)
    if matched:
        return matched
    low = (description or "").strip().lower()
    slug = re.sub(r"[^a-z0-9]+", "_", low).strip("_")[:48] or "other"
    return f"gcp.{slug}"


def invoice_feature(service: str, sku: str = "") -> str:
    """Prefer the SKU so Firestore reads billed as App Engine stay Firestore."""
    return matched_service_feature(sku) or service_feature(service)


def _usd_amount_sql(amount_expr: str) -> str:
    """SQL that converts one billing-currency amount to USD.

    A missing or zero ``currency_conversion_rate`` leaves the amount unchanged.
    A USD export uses rate 1, so the division is a no-op there.
    """
    return (
        "IF(currency_conversion_rate IS NULL OR currency_conversion_rate = 0, "
        f"{amount_expr}, {amount_expr} / currency_conversion_rate)"
    )


def _net_cost_usd_sql() -> str:
    """Net invoice cost in USD, after credits, for one grouped row."""
    cost = _usd_amount_sql("cost")
    credit = _usd_amount_sql("c.amount")
    return (
        f"SUM({cost}) + SUM((SELECT IFNULL(SUM({credit}), 0) "
        "FROM UNNEST(credits) AS c))"
    )


def _feature_matches(feature: str, prefix: Optional[str]) -> bool:
    if not prefix:
        return True
    p = prefix.strip()
    if not p:
        return True
    return feature.startswith(p) or feature == p.rstrip("_")


def _rows_to_events(
    rows: Sequence[Dict[str, Any]],
    *,
    started_at: str,
) -> List[UsageEvent]:
    events: List[UsageEvent] = []
    for row in rows:
        project = str(row.get("project_id") or "").strip() or "unknown"
        service = str(row.get("service") or "").strip() or "Unknown"
        sku = str(row.get("sku") or "").strip()
        try:
            cost = float(row.get("net_cost") if row.get("net_cost") is not None else 0)
        except (TypeError, ValueError):
            continue
        if abs(cost) < 1e-9:
            continue
        feature = invoice_feature(service, sku)
        # Keep the full slug. A fixed cut collapses SKUs that share a prefix
        # (regions, machine families) onto one source_id and drops rows.
        sku_slug = re.sub(r"[^a-z0-9]+", "-", sku.lower()).strip("-")
        source_id = f"gcp:{project}:{feature}"
        if sku_slug:
            source_id = f"{source_id}:{sku_slug}"
        events.append(
            UsageEvent(
                provider="gcp_billing",
                source_id=source_id,
                started_at=started_at,
                feature=feature,
                est_cost_usd=round(cost, 6),
                cost_estimate=False,
                meta={
                    "app": "vcfieldassistant" if project == "vcfieldassistant" else "bigas",
                    "gcp_project": project,
                    "gcp_service": service,
                    "gcp_sku": sku,
                    "cost_kind": "invoice",
                },
            )
        )
    return events


class GcpBillingUsageProvider(UsageProvider):
    name = "gcp_billing"
    display_name = "GCP Cloud Billing"

    @classmethod
    def is_configured(cls) -> bool:
        return usage_provider_enabled("gcp_billing") and bool(_project_id())

    def __init__(self) -> None:
        self._project = _project_id()
        if not self._project:
            raise ValueError("GOOGLE_CLOUD_PROJECT is required for GcpBillingUsageProvider")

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

        tables = self._resolve_tables()
        projects = _usage_project_ids(self._project)
        selects = [
            (
                "SELECT project.id AS project_id, service.description AS service, "
                f"IFNULL(sku.description, '') AS sku, {_net_cost_usd_sql()} AS net_cost "
                f"FROM `{table}` "
                "WHERE DATE(usage_start_time) >= @start_date "
                "AND DATE(usage_start_time) <= @end_date "
                "AND project.id IN UNNEST(@projects) "
                "GROUP BY 1, 2, 3"
            )
            for table in tables
        ]
        sql = " UNION ALL ".join(f"({part})" for part in selects)
        if len(selects) > 1:
            # Re-aggregate after union so the same project/service/SKU across
            # billing accounts (rare) collapses to one event.
            sql = (
                "SELECT project_id, service, sku, SUM(net_cost) AS net_cost FROM ("
                f"{sql}"
                ") GROUP BY 1, 2, 3"
            )
        params = [
            {
                "name": "start_date",
                "parameterType": {"type": "DATE"},
                "parameterValue": {"value": start.date().isoformat()},
            },
            {
                "name": "end_date",
                "parameterType": {"type": "DATE"},
                "parameterValue": {"value": end.date().isoformat()},
            },
            {
                "name": "projects",
                "parameterType": {
                    "type": "ARRAY",
                    "arrayType": {"type": "STRING"},
                },
                "parameterValue": {
                    "arrayValues": [{"value": p} for p in projects]
                },
            },
        ]
        payload = self._run_query(sql, params)
        rows = list(_parse_query_rows(payload))
        events = _rows_to_events(rows, started_at=start.isoformat())
        return [e for e in events if _feature_matches(e.feature, feature_prefix)]

    def _resolve_table(self) -> str:
        """Return the first export table (tests / single-table callers)."""
        return self._resolve_tables()[0]

    def _resolve_tables(self) -> List[str]:
        """Cloud Billing export tables to query (UNION ALL across accounts).

        ``BIGAS_GCP_BILLING_TABLE`` forces a single table. Otherwise one table
        per billing account is collected from each project in
        ``BIGAS_GCP_BILLING_PROJECTS`` (default: home + Shared VM project).
        The standard export wins over ``gcp_billing_export_resource_v1_*`` for
        the same account so invoice totals are not doubled. A single
        ``BIGAS_BILLING_ACCOUNT`` filters the home project only. A CSV of
        two or more accounts filters every scanned project.
        """
        from bigas.modules.finance.settings import get_finance_config

        explicit = (get_finance_config().bigas_gcp_billing_table or "").strip()
        if explicit:
            return [explicit.replace(":", ".")]
        dataset = _dataset_id()
        suffixes = _billing_account_table_suffixes()
        matched: List[str] = []
        seen: set[str] = set()
        for project in _billing_export_projects(self._project):
            project_suffixes = _suffixes_for_export_project(
                project, self._project, suffixes
            )
            found = self._find_export_tables(
                dataset, suffixes=project_suffixes, project=project
            )
            if not found:
                # Export may have been pointed at another dataset in that project.
                for other in self._list_dataset_ids(project=project):
                    if other == dataset:
                        continue
                    found = self._find_export_tables(
                        other, suffixes=project_suffixes, project=project
                    )
                    if found:
                        logger.info(
                            "Using Cloud Billing export tables %s "
                            "(preferred dataset %s.%s empty)",
                            found,
                            project,
                            dataset,
                        )
                        break
            for table in found:
                if table not in seen:
                    seen.add(table)
                    matched.append(table)
        if matched:
            return matched
        raise RuntimeError(
            f"Cloud Billing export table not found in "
            f"{', '.join(_billing_export_projects(self._project))} "
            f"(dataset {dataset}). Enable Standard usage cost export in Cloud "
            "Console (Billing → Billing export). Shared VM / AuraLearn use "
            "billing account 015106-B9A502-8317B4 → "
            f"{_SHARED_VM_BILLING_EXPORT_PROJECT}.{dataset}. First rows can take "
            "a few hours; EU datasets backfill the current and previous month."
        )

    def _find_export_table(
        self, dataset: str, *, suffix: Optional[str]
    ) -> Optional[str]:
        suffixes = [suffix] if suffix else []
        tables = self._find_export_tables(dataset, suffixes=suffixes)
        return tables[0] if tables else None

    def _find_export_tables(
        self,
        dataset: str,
        *,
        suffixes: Sequence[str],
        project: Optional[str] = None,
    ) -> List[str]:
        project_id = (project or self._project).strip()
        try:
            names = self._list_table_ids(dataset, project=project_id)
        except Exception as e:
            logger.info(
                "Could not list BigQuery dataset %s.%s: %s",
                project_id,
                dataset,
                e,
            )
            return []
        # One table per billing account. ``_EXPORT_TABLE_PREFIXES`` is priority
        # order (standard, then resource). Unioning both for one account
        # double-counts usage because ``fetch_usage`` sums ``net_cost``.
        account_suffixes: List[str] = []
        if suffixes:
            account_suffixes = [suffix for suffix in suffixes if suffix]
        else:
            seen_accounts = set()
            for name in names:
                suffix = _export_account_suffix(name)
                if suffix and suffix not in seen_accounts:
                    seen_accounts.add(suffix)
                    account_suffixes.append(suffix)
        matched: List[str] = []
        for suffix in account_suffixes:
            chosen = _preferred_export_name(names, suffix)
            if chosen:
                matched.append(f"{project_id}.{dataset}.{chosen}")
        return matched

    def _list_dataset_ids(self, *, project: Optional[str] = None) -> List[str]:
        project_id = (project or self._project).strip()
        url = _BQ_DATASETS_URL.format(project=project_id)
        try:
            payload = self._get_json(url)
        except Exception as e:
            logger.info("Could not list BigQuery datasets in %s: %s", project_id, e)
            return []
        ids: List[str] = []
        for ds in payload.get("datasets") or []:
            ref = (ds.get("datasetReference") or {}).get("datasetId")
            if ref:
                ids.append(str(ref))
        return ids

    def _list_table_ids(
        self, dataset: str, *, project: Optional[str] = None
    ) -> List[str]:
        project_id = (project or self._project).strip()
        url = _BQ_TABLES_URL.format(project=project_id, dataset=dataset)
        try:
            payload = self._get_json(url)
        except Exception as e:
            raise RuntimeError(
                f"Could not list BigQuery dataset {project_id}.{dataset}: {e}"
            ) from e
        ids: List[str] = []
        for table in payload.get("tables") or []:
            ref = (table.get("tableReference") or {}).get("tableId")
            if ref:
                ids.append(str(ref))
        return ids

    def _run_query(self, sql: str, params: List[Dict[str, Any]]) -> Dict[str, Any]:
        url = _BQ_QUERIES_URL.format(project=self._project)
        body = {
            "query": sql,
            "useLegacySql": False,
            "timeoutMs": 60000,
            "parameterMode": "NAMED",
            "queryParameters": params,
        }
        token = self._access_token()
        resp = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json=body,
            timeout=90,
        )
        if resp.status_code >= 400:
            raise RuntimeError(
                f"BigQuery jobs.query error {resp.status_code}: {resp.text[:400]}"
            )
        data = resp.json() if resp.text else {}
        if not isinstance(data, dict):
            raise RuntimeError("BigQuery returned unexpected payload")
        if data.get("jobComplete") is False:
            raise RuntimeError("BigQuery jobs.query timed out")
        return data

    def _get_json(self, url: str) -> Dict[str, Any]:
        token = self._access_token()
        resp = requests.get(
            url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"BigQuery API error {resp.status_code}: {resp.text[:400]}")
        data = resp.json() if resp.text else {}
        if not isinstance(data, dict):
            raise RuntimeError("BigQuery API returned unexpected payload")
        return data

    def _access_token(self) -> str:
        try:
            import google.auth
            import google.auth.transport.requests
        except ImportError as e:
            raise RuntimeError("google-auth is required to query BigQuery") from e
        creds, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/bigquery"]
        )
        creds.refresh(google.auth.transport.requests.Request())
        if not creds.token:
            raise RuntimeError("Failed to obtain Google access token for BigQuery")
        return creds.token


def _parse_query_rows(payload: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    schema = ((payload.get("schema") or {}).get("fields")) or []
    names = [str(f.get("name") or "") for f in schema if isinstance(f, dict)]
    for row in payload.get("rows") or []:
        if not isinstance(row, dict):
            continue
        cells = row.get("f") or []
        out: Dict[str, Any] = {}
        for i, name in enumerate(names):
            cell = cells[i] if i < len(cells) and isinstance(cells[i], dict) else {}
            out[name] = cell.get("v")
        yield out
