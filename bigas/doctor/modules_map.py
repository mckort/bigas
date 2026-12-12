"""Map doctor check ids to Fas 2 module names."""
from __future__ import annotations

INSTANCE_MODULE = {
    "llm_key": "core",
    "storage_backend": "core",
    "chat_mode": "core",
    "chat_admin_emails": "core",
    "access_keys": "core",
    "public_url": "core",
    "access_mode": "core",
    "github_token": "development",
    "cursor_api_key": "development",
    "webhook_secret": "development",
    "agent_gateway": "gateway",
    "features": "core",
    "github": "development",
    "cloud_run_secrets": "devops",
}

PROJECT_MODULE = {
    "projects": "product",
    "repo_mapped": "product",
    "ai_allowed": "product",
    "deploy_mapped": "product",
}

GITHUB_MODULE = {
    "gh_repo": "development",
    "gh_branch": "development",
    "gh_pr_review": "development",
    "gh_deploy": "development",
    "gh_versioned": "development",
    "gh_staging": "development",
    "gh_var": "development",
    "gh_secret": "development",
    "gh_webhook": "development",
}


def module_for_check(check_id: str, project: str = "") -> str:
    if check_id in INSTANCE_MODULE:
        return INSTANCE_MODULE[check_id]
    if check_id in PROJECT_MODULE:
        return PROJECT_MODULE[check_id]
    if check_id in GITHUB_MODULE:
        return GITHUB_MODULE[check_id]
    if project:
        return "product"
    return "core"