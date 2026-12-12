"""Portfolio staging environment catalog (no customer workflow dispatch)."""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_WORKFLOW_PHASES = (
    "prepare_staging",
    "update_staging",
    "teardown",
    "backup",
    "deploy_production",
)
_PROJECT_KEY_RE = re.compile(r"[A-Z0-9]+(?:[-_][A-Z0-9]+)*")


@dataclass(frozen=True)
class StagingEnv:
    project_key: str
    repo: str
    candidate_branch: str
    production_branch: str
    staging_url: str
    production_url: str
    workflows: Dict[str, str]


def _default_workflows() -> Dict[str, str]:
    return {
        "prepare_staging": "prepare-staging.yml",
        "update_staging": "update-staging.yml",
        "teardown": "teardown-staging.yml",
        "backup": "backup-production.yml",
        "deploy_production": "deploy-production.yml",
    }


def _staging_env_from_spec(key: str, spec: Dict[str, Any]) -> Optional[StagingEnv]:
    repo = str(spec.get("repo") or "").strip()
    if not repo:
        return None
    workflows = spec.get("workflows")
    if isinstance(workflows, dict) and workflows:
        wf = {str(k): str(v) for k, v in workflows.items() if v}
    else:
        wf = _default_workflows()
    return StagingEnv(
        project_key=key,
        repo=repo,
        candidate_branch=str(spec.get("candidate_branch") or "develop").strip() or "develop",
        production_branch=str(spec.get("production_branch") or "production").strip()
        or "production",
        staging_url=str(spec.get("staging_url") or "").strip(),
        production_url=str(spec.get("production_url") or "").strip(),
        workflows=wf,
    )


def default_staging_envs() -> Dict[str, StagingEnv]:
    from bigas.portfolio import staging_environment_specs

    configured: Dict[str, StagingEnv] = {}
    for key, spec in staging_environment_specs().items():
        env = _staging_env_from_spec(key, spec)
        if env:
            configured[key] = env
    return configured


def _normalize_key(value: str) -> str:
    return (value or "").strip().upper()


def _env_from_mapping(key: str, item: Any) -> Optional[StagingEnv]:
    project_key = _normalize_key(key)
    if not isinstance(item, dict) or not project_key:
        return None
    if not _PROJECT_KEY_RE.fullmatch(project_key):
        logger.warning("Staging env %s has an invalid project key", project_key)
        return None
    workflows_raw = item.get("workflows") if isinstance(item.get("workflows"), dict) else {}
    workflows: Dict[str, str] = {}
    for phase in _WORKFLOW_PHASES:
        raw_val = workflows_raw.get(phase)
        if not isinstance(raw_val, str):
            logger.warning(
                "Staging env %s has invalid workflow mapping for %s", project_key, phase
            )
            return None
        name = raw_val.strip()
        if not name:
            logger.warning("Staging env %s is missing workflow filename for %s", project_key, phase)
            return None
        workflows[phase] = name
    repo = str(item.get("repo") or "").strip()
    if "/" not in repo:
        logger.warning("Staging env %s needs repo owner/name", project_key)
        return None
    return StagingEnv(
        project_key=project_key,
        repo=repo,
        candidate_branch=str(item.get("candidate_branch") or "develop").strip(),
        production_branch=str(item.get("production_branch") or "main").strip(),
        staging_url=str(item.get("staging_url") or "").strip(),
        production_url=str(item.get("production_url") or "").strip(),
        workflows=workflows,
    )


def staging_envs() -> Dict[str, StagingEnv]:
    """Portfolio staging environments, plus JSON overrides from BIGAS_STAGING_ENV_MAP."""
    out = dict(default_staging_envs())
    raw = (os.environ.get("BIGAS_STAGING_ENV_MAP") or "").strip()
    if not raw:
        return out
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("BIGAS_STAGING_ENV_MAP is not valid JSON")
        return out
    if not isinstance(parsed, dict):
        logger.warning("BIGAS_STAGING_ENV_MAP must be a JSON object")
        return out
    for key, item in parsed.items():
        env = _env_from_mapping(str(key), item)
        if env:
            out[env.project_key] = env
    return out