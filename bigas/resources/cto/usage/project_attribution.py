"""Map usage events to Bigas board project keys."""
from __future__ import annotations

import re
from typing import Dict, Mapping, Optional
from urllib.parse import urlparse

from bigas.portfolio import (
    repo_map,
    usage_app_to_project,
    usage_feature_prefixes,
    usage_gcp_project_to_board,
    usage_infra_repo_to_board,
)
from bigas.providers.usage.base import UsageEvent

_REPO_FROM_AGENT_RE = re.compile(
    r"(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#\d+"
)


def gcp_project_to_board_map() -> Dict[str, str]:
    """``BIGAS_USAGE_GCP_PROJECT_MAP=projectId:KEY,…`` overlays portfolio config."""
    out = dict(usage_gcp_project_to_board())
    from bigas.modules.finance.settings import get_finance_config

    parsed = get_finance_config().bigas_usage_gcp_project_map
    for gcp_id, key in parsed.items():
        pid = (gcp_id or "").strip()
        board = (key or "").strip().upper()
        if pid and board:
            out[pid] = board
    return out


def repo_to_board_map() -> Dict[str, str]:
    """owner/repo (lower) → board key, including infra → SHARED_VM."""
    out: Dict[str, str] = dict(usage_infra_repo_to_board())
    for key, repo in repo_map().items():
        r = (repo or "").strip()
        if r:
            out[r.lower()] = (key or "").strip().upper()
    return out


def _repo_from_pr_url(pr_url: str) -> str:
    try:
        path = urlparse(pr_url).path.strip("/")
        parts = path.split("/")
        if len(parts) >= 2:
            return f"{parts[0]}/{parts[1]}"
    except Exception:
        pass
    return ""


def _repo_from_meta(meta: Mapping[str, object]) -> str:
    repo = str(meta.get("repo") or "").strip()
    if repo:
        return repo
    pr_url = str(meta.get("pr_url") or "").strip()
    if pr_url:
        found = _repo_from_pr_url(pr_url)
        if found:
            return found
    agent_name = str(meta.get("agent_name") or "").strip()
    if agent_name:
        m = _REPO_FROM_AGENT_RE.search(agent_name)
        if m:
            return m.group("repo")
    return ""


def _feature_board(feature: str) -> Optional[str]:
    f = (feature or "").strip().lower()
    if not f:
        return None
    for prefix, project_key in usage_feature_prefixes():
        if f.startswith(prefix):
            return project_key
    return None


def board_project_for_event(
    ev: UsageEvent,
    *,
    repos: Optional[Mapping[str, str]] = None,
    gcp_projects: Optional[Mapping[str, str]] = None,
) -> str:
    """Best-effort board key for one usage event."""
    meta = ev.meta if isinstance(ev.meta, dict) else {}
    if repos is None:
        repos = repo_to_board_map()

    repo = _repo_from_meta(meta)
    if repo:
        key = repos.get(repo.lower())
        if key:
            return key

    feature_key = _feature_board(str(ev.feature or ""))
    if feature_key:
        return feature_key

    gcp = str(meta.get("gcp_project") or "").strip()
    if gcp:
        if gcp_projects is None:
            gcp_projects = gcp_project_to_board_map()
        mapped = gcp_projects.get(gcp)
        if mapped:
            return mapped

    app = str(meta.get("app") or "").strip().lower()
    app_board = usage_app_to_project().get(app)
    if app_board:
        return app_board

    return "BIG"