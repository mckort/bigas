"""Typed configuration for the finance module."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, Mapping, Optional

from bigas.core.config_utils import (
    EnvReadTracker,
    env_stamp_matches,
    env_text,
    parse_mapping_env,
)

_MODULE = "finance"
_DEFAULT_API_BASE = "https://app.gnubok.se/api/v1"
_DEFAULT_MCP_URL = (
    "https://app.accounted.se/api/extensions/ext/mcp-server/mcp"
    "?tool_namespace=accounted&client=bigas"
)
_DEFAULT_BILLING_ACCOUNT = "011097-9C6611-22F8ED"
_DEFAULT_GCP_BILLING_DATASET = "gcp_billing"


@dataclass(frozen=True)
class FinanceConfig:
    accounted_api_base: str
    accounted_cfo_companies: str
    accounted_company: str
    accounted_mcp_url: str
    bigas_billing_account: str
    bigas_budget_usd_sek: str
    bigas_gcp_billing_dataset: str
    bigas_gcp_billing_projects: str
    bigas_gcp_billing_table: str
    bigas_llm_usage_projects: str
    bigas_tavily_usage_project: str
    bigas_usage_gcp_project_map: Dict[str, str]
    bigas_usage_providers: str
    discord_webhook_url_cfo: str
    accounted_api_key: Optional[str] = field(default=None, repr=False)
    stripe_api_key: Optional[str] = field(default=None, repr=False)

    @classmethod
    def from_environ(
        cls, env: Mapping[str, str] | None = None
    ) -> FinanceConfig:
        source = env if env is not None else os.environ
        return cls(
            accounted_api_base=env_text(
                source, "ACCOUNTED_API_BASE", _DEFAULT_API_BASE
            ).strip()
            or _DEFAULT_API_BASE,
            accounted_api_key=_optional_secret(source, "ACCOUNTED_API_KEY"),
            accounted_cfo_companies=env_text(source, "ACCOUNTED_CFO_COMPANIES"),
            accounted_company=env_text(source, "ACCOUNTED_COMPANY"),
            accounted_mcp_url=env_text(
                source, "ACCOUNTED_MCP_URL", _DEFAULT_MCP_URL
            ).strip()
            or _DEFAULT_MCP_URL,
            bigas_billing_account=env_text(source, "BIGAS_BILLING_ACCOUNT"),
            bigas_budget_usd_sek=env_text(source, "BIGAS_BUDGET_USD_SEK"),
            bigas_gcp_billing_dataset=env_text(
                source, "BIGAS_GCP_BILLING_DATASET", _DEFAULT_GCP_BILLING_DATASET
            ).strip()
            or _DEFAULT_GCP_BILLING_DATASET,
            bigas_gcp_billing_projects=env_text(
                source, "BIGAS_GCP_BILLING_PROJECTS"
            ),
            bigas_gcp_billing_table=env_text(source, "BIGAS_GCP_BILLING_TABLE"),
            bigas_llm_usage_projects=env_text(source, "BIGAS_LLM_USAGE_PROJECTS"),
            bigas_tavily_usage_project=env_text(
                source, "BIGAS_TAVILY_USAGE_PROJECT"
            ),
            bigas_usage_gcp_project_map=parse_mapping_env(
                env_text(source, "BIGAS_USAGE_GCP_PROJECT_MAP"),
                module=_MODULE,
                var_name="BIGAS_USAGE_GCP_PROJECT_MAP",
                strict=bool(
                    str(source.get("BIGAS_USAGE_GCP_PROJECT_MAP") or "").strip()
                ),
            ),
            bigas_usage_providers=env_text(source, "BIGAS_USAGE_PROVIDERS"),
            discord_webhook_url_cfo=env_text(source, "DISCORD_WEBHOOK_URL_CFO"),
            stripe_api_key=_optional_secret(source, "STRIPE_API_KEY"),
        )

    def usage_providers_enabled(self) -> bool:
        return bool(self.bigas_usage_providers.strip())

    def billing_account_with_default(self) -> str:
        value = (self.bigas_billing_account or "").strip()
        return value or _DEFAULT_BILLING_ACCOUNT


def _optional_secret(env: Mapping[str, str], name: str) -> Optional[str]:
    value = str(env.get(name) or "").strip()
    return value or None


_finance_config: Optional[FinanceConfig] = None
_finance_stamp: Optional[tuple] = None


def get_finance_config() -> FinanceConfig:
    """Return finance config, parsed once until a value it reads changes."""
    global _finance_config, _finance_stamp
    cached = _finance_config
    stamp = _finance_stamp
    if (
        cached is not None
        and stamp is not None
        and env_stamp_matches(os.environ, stamp)
    ):
        return cached
    tracker = EnvReadTracker(os.environ)
    cached = FinanceConfig.from_environ(tracker)
    _finance_config = cached
    _finance_stamp = tracker.stamp()
    return cached


def refresh_finance_config() -> None:
    """Drop the cached finance config so the next read reloads the environment."""
    global _finance_config, _finance_stamp
    _finance_config = None
    _finance_stamp = None


def reset_finance_config_for_tests() -> None:
    """Clear the cached finance config. Tests use this between environment changes."""
    refresh_finance_config()