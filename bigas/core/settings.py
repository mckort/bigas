"""Typed configuration for the core module."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, Mapping, Optional

from bigas.core.config_utils import env_text, parse_bool_env, parse_mapping_env

_MODULE = "core"


@dataclass(frozen=True)
class CoreConfig:
    jira_project_repo_map: Dict[str, str]
    project_local_path_map: Dict[str, str]
    ga4_property_map: Dict[str, str]
    project_name_map: Dict[str, str]
    jira_project_keys: str
    jira_project_key: str
    jira_automation_allowed_projects: str
    ga4_property_id: str
    monitor_urls: str
    project_branch_mapping: str
    bigas_project_branch_mapping: str
    bigas_features: str
    bigas_workflow_source: str
    bigas_access_mode: str
    bigas_access_keys: str
    bigas_access_header: str
    bigas_env: str
    bigas_storage_mode: str
    chat_storage_mode: str
    deployment_mode: str
    trust_proxy_headers: str
    chat_enabled: str
    enable_outbound_email: str
    firebase_project_id: str
    google_project_id: str
    google_cloud_project: str
    gcloud_project: str
    gcp_project: str
    gemini_api_key: Optional[str] = field(default=None, repr=False)
    openai_api_key: Optional[str] = field(default=None, repr=False)
    anthropic_api_key: Optional[str] = field(default=None, repr=False)
    cron_secret: Optional[str] = field(default=None, repr=False)

    @classmethod
    def from_environ(
        cls, env: Mapping[str, str] | None = None
    ) -> CoreConfig:
        source = env if env is not None else os.environ
        return cls(
            jira_project_repo_map=parse_mapping_env(
                env_text(source, "BIGAS_JIRA_PROJECT_REPO_MAP"),
                module=_MODULE,
                var_name="BIGAS_JIRA_PROJECT_REPO_MAP",
                strict=bool(
                    str(source.get("BIGAS_JIRA_PROJECT_REPO_MAP") or "").strip()
                ),
            ),
            project_local_path_map=parse_mapping_env(
                env_text(source, "BIGAS_PROJECT_LOCAL_PATH_MAP"),
                module=_MODULE,
                var_name="BIGAS_PROJECT_LOCAL_PATH_MAP",
                strict=bool(
                    str(source.get("BIGAS_PROJECT_LOCAL_PATH_MAP") or "").strip()
                ),
            ),
            ga4_property_map=parse_mapping_env(
                env_text(source, "BIGAS_GA4_PROPERTY_MAP"),
                module=_MODULE,
                var_name="BIGAS_GA4_PROPERTY_MAP",
                strict=bool(
                    str(source.get("BIGAS_GA4_PROPERTY_MAP") or "").strip()
                ),
            ),
            project_name_map=parse_mapping_env(
                env_text(source, "BIGAS_PROJECT_NAME_MAP"),
                module=_MODULE,
                var_name="BIGAS_PROJECT_NAME_MAP",
                strict=bool(
                    str(source.get("BIGAS_PROJECT_NAME_MAP") or "").strip()
                ),
            ),
            jira_project_keys=env_text(source, "JIRA_PROJECT_KEYS"),
            jira_project_key=env_text(source, "JIRA_PROJECT_KEY"),
            jira_automation_allowed_projects=env_text(
                source, "BIGAS_JIRA_AUTOMATION_ALLOWED_PROJECTS"
            ),
            ga4_property_id=env_text(source, "GA4_PROPERTY_ID"),
            monitor_urls=env_text(source, "MONITOR_URLS"),
            project_branch_mapping=env_text(source, "PROJECT_BRANCH_MAPPING"),
            bigas_project_branch_mapping=env_text(
                source, "BIGAS_PROJECT_BRANCH_MAPPING"
            ),
            bigas_features=env_text(source, "BIGAS_FEATURES"),
            bigas_workflow_source=env_text(
                source, "BIGAS_WORKFLOW_SOURCE", "mckort/bigas@main"
            ),
            bigas_access_mode=env_text(source, "BIGAS_ACCESS_MODE"),
            bigas_access_keys=env_text(source, "BIGAS_ACCESS_KEYS"),
            bigas_access_header=env_text(
                source, "BIGAS_ACCESS_HEADER", "X-Bigas-Access-Key"
            ),
            bigas_env=env_text(source, "BIGAS_ENV"),
            bigas_storage_mode=env_text(source, "BIGAS_STORAGE_MODE"),
            chat_storage_mode=env_text(source, "CHAT_STORAGE_MODE"),
            deployment_mode=env_text(source, "DEPLOYMENT_MODE", "standalone"),
            trust_proxy_headers=env_text(source, "TRUST_PROXY_HEADERS", "true"),
            gemini_api_key=_optional_secret(source, "GEMINI_API_KEY"),
            openai_api_key=_optional_secret(source, "OPENAI_API_KEY"),
            anthropic_api_key=_optional_secret(source, "ANTHROPIC_API_KEY"),
            cron_secret=_optional_secret(source, "CRON_SECRET"),
            chat_enabled=env_text(source, "CHAT_ENABLED", "true"),
            enable_outbound_email=env_text(source, "ENABLE_OUTBOUND_EMAIL"),
            firebase_project_id=env_text(source, "FIREBASE_PROJECT_ID"),
            google_project_id=env_text(source, "GOOGLE_PROJECT_ID"),
            google_cloud_project=env_text(source, "GOOGLE_CLOUD_PROJECT"),
            gcloud_project=env_text(source, "GCLOUD_PROJECT"),
            gcp_project=env_text(source, "GCP_PROJECT"),
        )

    def project_branch_mapping_raw(self) -> Optional[str]:
        raw = self.project_branch_mapping
        if raw and str(raw).strip():
            return raw
        alt = self.bigas_project_branch_mapping
        if alt and str(alt).strip():
            return alt
        return None

    def has_llm_api_key(self) -> bool:
        return bool(
            self.gemini_api_key or self.openai_api_key or self.anthropic_api_key
        )

    def trust_proxy(self) -> bool:
        return parse_bool_env(self.trust_proxy_headers, default=True)

    def firestore_project_id(self) -> str:
        for value in (
            self.firebase_project_id,
            self.google_project_id,
            self.google_cloud_project,
            self.gcloud_project,
            self.gcp_project,
        ):
            text = (value or "").strip()
            if text:
                return text
        return ""

    def chat_is_enabled(self) -> bool:
        return parse_bool_env(self.chat_enabled, default=True)

    def outbound_email_enabled(self) -> bool:
        return parse_bool_env(self.enable_outbound_email, default=False)


def _optional_secret(env: Mapping[str, str], name: str) -> Optional[str]:
    value = str(env.get(name) or "").strip()
    return value or None


def get_core_config() -> CoreConfig:
    return CoreConfig.from_environ()


def reset_core_config_for_tests() -> None:
    """No-op retained for tests that reset config between env changes."""