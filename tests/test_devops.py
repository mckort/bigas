"""Tests for DevOps deployment tools (BIG-7)."""
from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")
os.environ.setdefault("GITHUB_TOKEN", "test-github-token")
os.environ.setdefault(
    "BIGAS_JIRA_PROJECT_REPO_MAP",
    "VFA:mckort/vcfieldassistant",
)
os.environ.setdefault(
    "BIGAS_DEPLOY_WORKFLOW_MAP",
    "VFA:deploy-backend.yml,deploy-web.yml",
)

from app import create_app
from bigas.resources.devops.config import resolve_deploy_target
from bigas.resources.devops.service import (
    _classify_file,
    _finding_flag_reason,
    _other_risky_token,
    _truncate_patch,
    build_change_review_prompt,
    build_risk_rationale_prompt,
    check_deployment_risk,
    check_website_health,
    filter_unchanged_workflows,
    get_deployment_status,
    path_deploy_components,
    review_flagged_risk_changes,
    stamp_cross_repo_deploy_marker,
    trigger_deployment,
)


def _confirm_all_risk_candidates(candidates):
    """Test default: skip LLM, keep path-flagged files elevated."""
    out = []
    for item in candidates:
        row = dict(item)
        path = (row.get("path") or "").strip()
        row["risky"] = True
        row["reviewed"] = False
        row["change_summary"] = (
            f"{(row.get('change') or 'modified').strip() or 'modified'} `{path}`"
        )
        row["assessment"] = (row.get("reason") or "").strip() or "path flagged"
        out.append(row)
    return out


@pytest.fixture(autouse=True)
def _skip_deploy_risk_llm(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.service.explain_deployment_risk",
        lambda risk: None,
    )
    monkeypatch.setattr(
        "bigas.resources.devops.service.review_flagged_risk_changes",
        _confirm_all_risk_candidates,
    )


@pytest.fixture
def client():
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


class _FakeGitHubClient:
    def __init__(self, *args, **kwargs):
        self._latest_run_ids: dict[str, int] = {}
        self._pending_new_runs: set[str] = set()
        self.compared: list[tuple[str, str]] = []
        self.dispatches: list[tuple] = []
        self.prereleases: list[dict] = []

    def get_default_branch(self, owner, repo):
        if repo == "greenpromowear-website":
            return "master"
        return "main"

    def get_latest_release_tag(self, owner, repo):
        return None

    def list_releases(self, owner, repo, *, limit=50):
        return [
            {
                "tag_name": "deploy-backend-20260819-120000-abc1234",
                "created_at": "2026-08-19T12:00:00Z",
                "draft": False,
            },
            {
                "tag_name": "deploy-web-20260819-120100-def5678",
                "created_at": "2026-08-19T12:01:00Z",
                "draft": False,
            },
        ]

    def latest_release_with_prefix(self, owner, repo, prefix):
        for rel in self.list_releases(owner, repo):
            tag = rel.get("tag_name") or ""
            if tag.startswith(prefix):
                return rel
        return None

    def compare_refs(self, owner, repo, base, head):
        self.compared.append((base, head))
        return {
            "files": [
                {"filename": "db/migrations/001_add_users.sql"},
                {"filename": "README.md"},
                {"filename": "requirements.txt"},
            ]
        }

    def get_commit_sha(self, owner, repo, ref):
        if str(ref).startswith("deploy-"):
            return "old-prod-commit"
        return "new-deploy-commit"

    def create_prerelease(self, owner, repo, *, tag_name, target_sha, name, body):
        created = {
            "tag_name": tag_name,
            "target_sha": target_sha,
            "name": name,
            "body": body,
            "html_url": f"https://github.com/{owner}/{repo}/releases/tag/{tag_name}",
        }
        self.prereleases.append(created)
        return created

    def trigger_workflow(self, owner, repo, workflow_id, ref, inputs=None):
        self.dispatches.append((owner, repo, workflow_id, ref, inputs))
        self._pending_new_runs.add(workflow_id)

    def list_workflow_runs(self, owner, repo, workflow_id, *, branch=None, limit=5):
        if workflow_id in self._pending_new_runs:
            run_id = self._latest_run_ids.get(workflow_id, 999) + 1
            self._latest_run_ids[workflow_id] = run_id
            self._pending_new_runs.discard(workflow_id)
            return [
                {
                    "id": run_id,
                    "status": "queued",
                    "conclusion": None,
                    "html_url": f"https://github.com/{owner}/{repo}/actions/runs/{run_id}",
                }
            ]
        run_id = self._latest_run_ids.get(workflow_id, 999)
        return [
            {
                "id": run_id,
                "status": "completed",
                "conclusion": "success",
                "html_url": f"https://github.com/{owner}/{repo}/actions/runs/{run_id}",
            }
        ]

    def get_workflow_run(self, owner, repo, run_id):
        return {
            "id": run_id,
            "status": "completed",
            "conclusion": "success",
            "name": "deploy-backend",
            "html_url": f"https://github.com/{owner}/{repo}/actions/runs/{run_id}",
        }

    def list_workflow_jobs(self, owner, repo, run_id):
        return [
            {
                "id": 42,
                "name": "deploy",
                "conclusion": "failure",
            }
        ]

    def get_job_logs(self, owner, repo, job_id):
        return "error during build:\n    Tsconfig not found expo/tsconfig.base\n"

    def download_run_logs_zip(self, owner, repo, run_id, *, max_bytes, dest_path):
        raise NotImplementedError("zip download not used in legacy fake client")


def test_resolve_deploy_target_from_site():
    target = resolve_deploy_target(site_or_text="deploy vcfieldassistant.com")
    assert target is not None
    assert target.project_key == "VFA"
    assert "deploy-backend.yml" in target.workflows
    assert any("vcfieldassistant.com" in u for u in target.site_urls)


def test_resolve_deploy_target_bigas(monkeypatch):
    monkeypatch.setenv(
        "BIGAS_JIRA_PROJECT_REPO_MAP",
        "VFA:mckort/vcfieldassistant,BIG:mckort/bigas",
    )
    monkeypatch.setenv(
        "BIGAS_DEPLOY_WORKFLOW_MAP",
        "VFA:deploy-backend.yml,deploy-web.yml|BIG:deploy.yml",
    )
    target = resolve_deploy_target(project_key="BIG")
    assert target is not None
    assert target.repo == "mckort/bigas"
    assert target.dispatch_repo == "mckort/bigas"
    assert target.workflows == ["deploy.yml"]
    assert any("bigas.me" in u for u in target.site_urls)

    from_text = resolve_deploy_target(site_or_text="deploya bigas")
    assert from_text is not None
    assert from_text.project_key == "BIG"


def test_resolve_deploy_target_fri_default_workflow(monkeypatch):
    monkeypatch.delenv("BIGAS_DEPLOY_WORKFLOW_MAP", raising=False)
    monkeypatch.delenv("BIGAS_JIRA_PROJECT_REPO_MAP", raising=False)
    monkeypatch.delenv("BIGAS_DEPLOY_REPO_MAP", raising=False)
    target = resolve_deploy_target(project_key="FRI")
    assert target is not None
    assert target.repo == "mckort/frimaninvestments"
    assert target.dispatch_repo == "mckort/gcp-single-vm-webstack"
    assert target.workflow_inputs == {"site": "frimaninvestments"}
    assert target.workflows == ["deploy.yml"]
    assert any("frimaninvestments.com" in u for u in target.site_urls)

    from_text = resolve_deploy_target(site_or_text="deploy friman investments")
    assert from_text is not None
    assert from_text.project_key == "FRI"

    from_site = resolve_deploy_target(site_or_text="deploy frimaninvestments.com")
    assert from_site is not None
    assert from_site.project_key == "FRI"


def test_resolve_deploy_target_aura_cloud_run(monkeypatch):
    monkeypatch.delenv("BIGAS_DEPLOY_WORKFLOW_MAP", raising=False)
    monkeypatch.delenv("BIGAS_JIRA_PROJECT_REPO_MAP", raising=False)
    monkeypatch.delenv("BIGAS_DEPLOY_REPO_MAP", raising=False)
    target = resolve_deploy_target(project_key="AURA")
    assert target is not None
    assert target.repo == "mckort/auralearn"
    assert target.dispatch_repo == "mckort/auralearn"
    assert target.workflows == ["deploy.yml", "eas-preview-ios.yml"]
    assert target.workflow_inputs is None

    from_text = resolve_deploy_target(site_or_text="deploy auralearn")
    assert from_text is not None
    assert from_text.project_key == "AURA"


def test_resolve_deploy_target_pof_default_workflow(monkeypatch):
    monkeypatch.delenv("BIGAS_DEPLOY_WORKFLOW_MAP", raising=False)
    monkeypatch.delenv("BIGAS_JIRA_PROJECT_REPO_MAP", raising=False)
    monkeypatch.delenv("BIGAS_DEPLOY_REPO_MAP", raising=False)
    target = resolve_deploy_target(project_key="POF")
    assert target is not None
    assert target.repo == "mckort/pass-or-fund"
    assert target.dispatch_repo == "mckort/gcp-single-vm-webstack"
    assert target.workflow_inputs == {"site": "pass-or-fund"}
    assert target.workflows == ["deploy.yml"]
    assert any("passorfund.com" in u for u in target.site_urls)

    from_text = resolve_deploy_target(site_or_text="deploy POF")
    assert from_text is not None
    assert from_text.project_key == "POF"

    from_name = resolve_deploy_target(site_or_text="deploy pass or fund")
    assert from_name is not None
    assert from_name.project_key == "POF"

    from_site = resolve_deploy_target(site_or_text="deploy passorfund.com")
    assert from_site is not None
    assert from_site.project_key == "POF"


def test_resolve_deploy_target_bigas_keeps_default_when_map_omits_it(monkeypatch):
    monkeypatch.setenv(
        "BIGAS_JIRA_PROJECT_REPO_MAP",
        "VFA:mckort/vcfieldassistant,BIG:mckort/bigas",
    )
    monkeypatch.setenv(
        "BIGAS_DEPLOY_WORKFLOW_MAP",
        "VFA:deploy-backend.yml,deploy-web.yml|GPWW:deploy.yml",
    )
    target = resolve_deploy_target(project_key="BIG")
    assert target is not None
    assert target.repo == "mckort/bigas"
    assert target.workflows == ["deploy.yml"]


def test_check_deployment_risk_flags_migrations(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: _FakeGitHubClient(),
    )
    result = check_deployment_risk(project_key="VFA")
    assert result["risk_level"] in ("high", "medium")
    assert result["findings"]["database_migration"]
    assert "migration" in result["summary"].lower()
    assert "deploy-backend-" in result["summary"]
    assert "main → main" not in result["summary"]
    details = {row["path"]: row for row in result["finding_details"]}
    assert details["db/migrations/001_add_users.sql"]["category"] == "database_migration"
    assert "migrations/" in details["db/migrations/001_add_users.sql"]["reason"]
    assert details["requirements.txt"]["category"] == "dependency_change"


def test_check_deployment_risk_attaches_ai_rationale(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: _FakeGitHubClient(),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.service.explain_deployment_risk",
        lambda risk: (
            "This ships a SQL migration and a lockfile change, so schema and "
            "dependency drift are the concrete elevators."
        ),
    )
    result = check_deployment_risk(project_key="VFA")
    assert result["risk_level"] == "high"
    assert "SQL migration" in result["risk_rationale"]


def test_build_risk_rationale_prompt_names_match_reasons():
    prompt = build_risk_rationale_prompt(
        {
            "risk_level": "medium",
            "repo": "mckort/vcfieldassistant",
            "head_ref": "main",
            "base_ref": "deploy-web-1",
            "finding_details": [
                {
                    "path": "web/src/pages/ProductionMetrics.tsx",
                    "category": "other_risky",
                    "reason": "path segment matches 'production'",
                    "change": "modified",
                    "change_summary": "Renames a chart title on the metrics page",
                    "assessment": "UI copy only; not a deploy config change",
                }
            ],
            "warnings": ["1 other potentially risky file(s)"],
            "summary": "Compared deploy-web-1 → main.",
        }
    )
    assert "Risk level: medium" in prompt
    assert "ProductionMetrics.tsx" in prompt
    assert "path segment matches 'production'" in prompt
    assert "secrets-or-production path heuristic" in prompt
    assert "Change: Renames a chart title on the metrics page" in prompt
    assert "Why risky: UI copy only; not a deploy config change" in prompt


@pytest.mark.parametrize(
    ("path", "token"),
    [
        ("config/prod.env", "prod"),
        ("secrets/api.key", "secret"),
        ("credentials/service-account.json", "credential"),
        ("web/src/pages/ProductionMetrics.tsx", "production"),
        ("deploy/production/values.yaml", "production"),
        ("src/PRODMetrics.tsx", "prod"),
    ],
)
def test_other_risky_token_matches_path_segments(path, token):
    assert _other_risky_token(path) == token


@pytest.mark.parametrize(
    "path",
    [
        "bigas/resources/product/endpoints.py",
        "bigas/resources/product/create_jira_issue/service.py",
        "frontend/src/components/ProductCard.tsx",
        "docs/productivity.md",
    ],
)
def test_other_risky_token_ignores_product_substring(path):
    assert _other_risky_token(path) is None


class _OtherRiskyGitHubClient(_FakeGitHubClient):
    def compare_refs(self, owner, repo, base, head):
        self.compared.append((base, head))
        return {
            "files": [
                {
                    "filename": "web/src/pages/ProductionMetrics.tsx",
                    "status": "modified",
                    "patch": "@@ -1 +1 @@\n-title\n+Title",
                }
            ]
        }


class _ProductPathGitHubClient(_FakeGitHubClient):
    def compare_refs(self, owner, repo, base, head):
        self.compared.append((base, head))
        return {
            "files": [
                {
                    "filename": "bigas/resources/product/endpoints.py",
                    "status": "modified",
                    "patch": "@@ -1 +1 @@\n-old\n+new",
                },
                {
                    "filename": "bigas/resources/product/update_ticket.py",
                    "status": "modified",
                },
            ]
        }


def test_check_deployment_risk_other_risky_includes_match_reason(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: _OtherRiskyGitHubClient(),
    )
    result = check_deployment_risk(project_key="VFA")
    assert result["risk_level"] == "medium"
    assert result["findings"]["other_risky"] == [
        "web/src/pages/ProductionMetrics.tsx"
    ]
    detail = result["finding_details"][0]
    assert detail["reason"] == "path segment matches 'production'"
    assert detail["change"] == "modified"
    assert detail["change_summary"]
    assert detail["assessment"]


def test_check_deployment_risk_product_path_is_not_other_risky(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: _ProductPathGitHubClient(),
    )
    result = check_deployment_risk(project_key="VFA")
    assert result["risk_level"] == "low"
    assert result["findings"]["other_risky"] == []
    assert result["finding_details"] == []


def test_check_deployment_risk_change_review_can_clear_false_positive(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: _OtherRiskyGitHubClient(),
    )

    def _clear_ui(candidates):
        out = []
        for item in candidates:
            row = dict(item)
            row["risky"] = False
            row["reviewed"] = True
            row["change_summary"] = "Renames a chart title"
            row["assessment"] = "UI page named Production*; not secrets or deploy config"
            out.append(row)
        return out

    monkeypatch.setattr(
        "bigas.resources.devops.service.review_flagged_risk_changes",
        _clear_ui,
    )
    result = check_deployment_risk(project_key="VFA")
    assert result["risk_level"] == "low"
    assert result["finding_details"] == []
    assert result["findings"]["other_risky"] == []
    assert len(result["dismissed_findings"]) == 1
    assert "cleared after change review" in " ".join(result["warnings"])


def test_check_deployment_risk_change_review_keeps_confirmed_risky(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: _OtherRiskyGitHubClient(),
    )

    def _confirm(candidates):
        out = []
        for item in candidates:
            row = dict(item)
            row["risky"] = True
            row["reviewed"] = True
            row["change_summary"] = "Adds a hardcoded API token in the page"
            row["assessment"] = "Introduces a credential into client code"
            out.append(row)
        return out

    monkeypatch.setattr(
        "bigas.resources.devops.service.review_flagged_risk_changes",
        _confirm,
    )
    result = check_deployment_risk(project_key="VFA")
    assert result["risk_level"] == "medium"
    detail = result["finding_details"][0]
    assert detail["change_summary"] == "Adds a hardcoded API token in the page"
    assert detail["assessment"] == "Introduces a credential into client code"
    assert "patch" not in detail


def test_truncate_patch_refuses_budget_that_would_slice_negative():
    text = "BEGIN" + ("y" * 8000)
    assert _truncate_patch(text, max_chars=10) == ""
    assert _truncate_patch(text, max_chars=20) == ""
    snippet = _truncate_patch(text, max_chars=21)
    assert snippet.startswith("B")
    assert snippet.endswith("…(truncated)")
    assert len(snippet) < len(text)
    assert "y" * 100 not in snippet
    assert _truncate_patch("short diff", max_chars=10) == "short diff"


def test_build_change_review_prompt_skips_diff_when_budget_is_too_small():
    candidates = []
    for i in range(6):
        candidates.append(
            {
                "path": f"db/migrations/{i:03d}.sql",
                "category": "database_migration",
                "reason": "migration",
                "change": "modified",
                "patch": f"MARKER_{i}_" + ("z" * 20000),
            }
        )
    prompt, inspected = build_change_review_prompt(candidates)
    assert "db/migrations/000.sql" in inspected
    assert "MARKER_0_" in prompt
    omitted = [row["path"] for row in candidates if row["path"] not in inspected]
    assert omitted, "expected the char budget to leave at least one diff out"
    for path in omitted:
        index = int(path.split("/")[-1].split(".")[0])
        assert f"MARKER_{index}_" not in prompt
        assert "not available" in prompt


def _review_with_llm(monkeypatch, payload, candidates):
    class _FakeLlm:
        def complete(self, messages, max_tokens=0, temperature=0.0):
            return json.dumps(payload)

    monkeypatch.setattr(
        "bigas.resources.devops.service.review_flagged_risk_changes",
        review_flagged_risk_changes,
    )
    monkeypatch.setattr(
        "bigas.llm.factory.get_llm_client",
        lambda feature="chat": (_FakeLlm(), "test-model"),
    )
    return review_flagged_risk_changes(candidates)


def test_review_flagged_risk_changes_missing_risky_stays_elevated(monkeypatch):
    reviewed = _review_with_llm(
        monkeypatch,
        [
            {
                "path": "db/migrations/001.sql",
                "change_summary": "Adds a users table",
                "why": "Schema change",
            }
        ],
        [
            {
                "path": "db/migrations/001.sql",
                "category": "database_migration",
                "reason": "database migration",
                "change": "modified",
                "patch": "@@ -0,0 +1 @@\n+create table users;",
            }
        ],
    )
    assert reviewed[0]["risky"] is True
    assert reviewed[0]["reviewed"] is True
    assert "users table" in reviewed[0]["change_summary"]


def test_review_flagged_risk_changes_null_risky_stays_elevated(monkeypatch):
    reviewed = _review_with_llm(
        monkeypatch,
        [
            {
                "path": "config/prod.env",
                "risky": None,
                "change_summary": "Touches prod env",
                "why": "Unclear",
            }
        ],
        [
            {
                "path": "config/prod.env",
                "category": "other_risky",
                "reason": "path segment matches 'prod'",
                "change": "modified",
                "patch": "@@ -1 +1 @@\n-OLD\n+NEW",
            }
        ],
    )
    assert reviewed[0]["risky"] is True
    assert reviewed[0]["reviewed"] is True


def test_review_flagged_risk_changes_explicit_false_clears_inspected_diff(monkeypatch):
    reviewed = _review_with_llm(
        monkeypatch,
        [
            {
                "path": "web/src/pages/ProductionMetrics.tsx",
                "risky": False,
                "change_summary": "Renames a chart title",
                "why": "UI copy only",
            }
        ],
        [
            {
                "path": "web/src/pages/ProductionMetrics.tsx",
                "category": "other_risky",
                "reason": "path segment matches 'production'",
                "change": "modified",
                "patch": "@@ -1 +1 @@\n-title\n+Title",
            }
        ],
    )
    assert reviewed[0]["risky"] is False
    assert reviewed[0]["reviewed"] is True


def test_review_flagged_risk_changes_uninspected_diff_cannot_be_dismissed(monkeypatch):
    reviewed = _review_with_llm(
        monkeypatch,
        [
            {
                "path": "secrets/keystore.jks",
                "risky": False,
                "change_summary": "Binary keystore",
                "why": "No textual diff",
            },
            {
                "path": "db/migrations/001.sql",
                "risky": False,
                "change_summary": "Migration",
                "why": "Schema",
            },
        ],
        [
            {
                "path": "secrets/keystore.jks",
                "category": "other_risky",
                "reason": "path segment matches 'secret'",
                "change": "modified",
                "patch": "",
            },
            {
                "path": "db/migrations/001.sql",
                "category": "database_migration",
                "reason": "database migration",
                "change": "modified",
                "patch": "@@ -0,0 +1 @@\n+create table users;",
            },
        ],
    )
    by_path = {row["path"]: row for row in reviewed}
    assert by_path["secrets/keystore.jks"]["risky"] is True
    assert by_path["secrets/keystore.jks"]["reviewed"] is False
    assert by_path["db/migrations/001.sql"]["risky"] is False
    assert by_path["db/migrations/001.sql"]["reviewed"] is True


def test_review_flagged_risk_changes_over_budget_diff_cannot_be_dismissed(monkeypatch):
    candidates = []
    payload = []
    for i in range(6):
        path = f"db/migrations/{i:03d}.sql"
        candidates.append(
            {
                "path": path,
                "category": "database_migration",
                "reason": "database migration",
                "change": "modified",
                "patch": f"MARKER_{i}_" + ("z" * 20000),
            }
        )
        payload.append(
            {
                "path": path,
                "risky": False,
                "change_summary": "migration",
                "why": "claimed safe",
            }
        )
    _prompt, inspected = build_change_review_prompt(candidates)
    assert any(row["path"] not in inspected for row in candidates)
    reviewed = _review_with_llm(monkeypatch, payload, candidates)
    for row in reviewed:
        if row["path"] in inspected:
            assert row["risky"] is False
            assert row["reviewed"] is True
        else:
            assert row["risky"] is True
            assert row["reviewed"] is False


def test_review_flagged_risk_changes_scales_max_tokens(monkeypatch):
    seen: dict = {}

    class _FakeLlm:
        def complete(self, messages, max_tokens=0, temperature=0.0):
            seen["max_tokens"] = max_tokens
            return "[]"

    monkeypatch.setattr(
        "bigas.resources.devops.service.review_flagged_risk_changes",
        review_flagged_risk_changes,
    )
    monkeypatch.setattr(
        "bigas.llm.factory.get_llm_client",
        lambda feature="chat": (_FakeLlm(), "test-model"),
    )

    def _row(path):
        return {
            "path": path,
            "category": "database_migration",
            "reason": "database migration",
            "change": "modified",
            "patch": "@@ -1 +1 @@\n-old\n+new",
        }

    review_flagged_risk_changes([_row("db/migrations/001.sql")])
    assert seen["max_tokens"] == 900

    review_flagged_risk_changes(
        [_row(f"db/migrations/{i:03d}.sql") for i in range(20)]
    )
    assert seen["max_tokens"] == 3600


def test_review_flagged_risk_changes_parses_llm_json(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.service.review_flagged_risk_changes",
        review_flagged_risk_changes,
    )

    class _FakeLlm:
        def complete(self, messages, max_tokens=0, temperature=0.0):
            return json.dumps(
                [
                    {
                        "path": "config/prod.env",
                        "risky": True,
                        "change_summary": "Rotates DATABASE_URL",
                        "why": "Changes production database credentials",
                    }
                ]
            )

    monkeypatch.setattr(
        "bigas.llm.factory.get_llm_client",
        lambda feature="chat": (_FakeLlm(), "test-model"),
    )
    reviewed = review_flagged_risk_changes(
        [
            {
                "path": "config/prod.env",
                "category": "other_risky",
                "reason": "path segment matches 'prod'",
                "change": "modified",
                "patch": "@@ -1 +1 @@\n-old\n+new",
            }
        ]
    )
    assert reviewed[0]["risky"] is True
    assert reviewed[0]["reviewed"] is True
    assert "DATABASE_URL" in reviewed[0]["change_summary"]
    assert "credentials" in reviewed[0]["assessment"]


def test_trigger_deployment(monkeypatch):
    monkeypatch.setattr("bigas.resources.devops.service.time.sleep", lambda _: None)
    fake = _FakeGitHubClient()
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: fake,
    )
    result = trigger_deployment(project_key="VFA")
    assert result["status"] == "ok"
    assert result["repo"] == "mckort/vcfieldassistant"
    assert result["deploy_repo"] == "mckort/vcfieldassistant"
    assert len(result["triggered"]) == 2
    assert "deploy-backend.yml" in result["summary"]
    assert all(item["run_id"] == 1000 for item in result["triggered"])
    assert all(dispatch[1] == "vcfieldassistant" for dispatch in fake.dispatches)
    assert all(dispatch[4] is None for dispatch in fake.dispatches)


def test_resolve_deploy_target_vm_site_uses_infra_repo(monkeypatch):
    monkeypatch.setenv(
        "BIGAS_JIRA_PROJECT_REPO_MAP",
        "VFA:mckort/vcfieldassistant,GPWW:Green-Promo-Wear-Global/greenpromowear-website",
    )
    monkeypatch.setenv(
        "BIGAS_DEPLOY_WORKFLOW_MAP",
        "VFA:deploy-backend.yml,deploy-web.yml|GPWW:deploy.yml",
    )
    monkeypatch.setenv("BIGAS_DEPLOY_REPO_MAP", "GPWW:mckort/gcp-single-vm-webstack")
    target = resolve_deploy_target(project_key="GPWW")
    assert target is not None
    assert target.repo == "Green-Promo-Wear-Global/greenpromowear-website"
    assert target.dispatch_repo == "mckort/gcp-single-vm-webstack"
    assert target.workflows == ["deploy.yml"]
    assert target.workflow_inputs == {"site": "greenpromowear-website"}


def test_trigger_deployment_vm_site_dispatches_infra_repo(monkeypatch):
    monkeypatch.setenv(
        "BIGAS_JIRA_PROJECT_REPO_MAP",
        "VFA:mckort/vcfieldassistant,GPWW:Green-Promo-Wear-Global/greenpromowear-website",
    )
    monkeypatch.setenv(
        "BIGAS_DEPLOY_WORKFLOW_MAP",
        "VFA:deploy-backend.yml,deploy-web.yml|GPWW:deploy.yml",
    )
    monkeypatch.setenv("BIGAS_DEPLOY_REPO_MAP", "GPWW:mckort/gcp-single-vm-webstack")
    monkeypatch.setattr("bigas.resources.devops.service.time.sleep", lambda _: None)
    fake = _FakeGitHubClient()
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: fake,
    )
    result = trigger_deployment(project_key="GPWW")
    assert result["status"] == "ok"
    assert result["repo"] == "Green-Promo-Wear-Global/greenpromowear-website"
    assert result["deploy_repo"] == "mckort/gcp-single-vm-webstack"
    assert result["ref"] == "master"
    assert result["dispatch_ref"] == "main"
    assert result["workflow_inputs"] == {"site": "greenpromowear-website", "ref": "master"}
    assert len(fake.dispatches) == 1
    owner, repo, workflow, dispatch_ref, inputs = fake.dispatches[0]
    assert owner == "mckort"
    assert repo == "gcp-single-vm-webstack"
    assert workflow == "deploy.yml"
    assert dispatch_ref == "main"
    assert inputs == {"site": "greenpromowear-website", "ref": "master"}
    assert "greenpromowear-website" in result["summary"]
    assert "ref=master" in result["summary"]


def test_trigger_deployment_vm_site_feature_branch_uses_infra_default(monkeypatch):
    monkeypatch.setenv(
        "BIGAS_JIRA_PROJECT_REPO_MAP",
        "VFA:mckort/vcfieldassistant,GPWW:Green-Promo-Wear-Global/greenpromowear-website",
    )
    monkeypatch.setenv(
        "BIGAS_DEPLOY_WORKFLOW_MAP",
        "VFA:deploy-backend.yml,deploy-web.yml|GPWW:deploy.yml",
    )
    monkeypatch.setenv("BIGAS_DEPLOY_REPO_MAP", "GPWW:mckort/gcp-single-vm-webstack")
    monkeypatch.setattr("bigas.resources.devops.service.time.sleep", lambda _: None)
    fake = _FakeGitHubClient()
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: fake,
    )
    result = trigger_deployment(project_key="GPWW", ref="feature/new-page")
    assert result["status"] == "ok"
    assert result["ref"] == "feature/new-page"
    assert result["dispatch_ref"] == "main"
    owner, repo, workflow, dispatch_ref, inputs = fake.dispatches[0]
    assert dispatch_ref == "main"
    assert inputs == {"site": "greenpromowear-website", "ref": "feature/new-page"}


def test_get_deployment_status(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: _FakeGitHubClient(),
    )
    result = get_deployment_status(repo="mckort/vcfieldassistant", run_id=999)
    assert result["workflow_status"] == "completed"
    assert result["conclusion"] == "success"


def test_get_failed_run_excerpt(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: _FakeGitHubClient(),
    )
    from bigas.resources.devops.service import get_failed_run_excerpt

    result = get_failed_run_excerpt(repo="mckort/vcfieldassistant", run_id=12)
    assert "expo/tsconfig.base" in result["excerpt"]
    assert result["failed_job_names"] == ["deploy"]


def test_check_website_health(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.service._check_http_status",
        lambda url: (200, None, False),
    )
    result = check_website_health("https://example.com")
    assert result["is_healthy"] is True
    assert result["http_status"] == 200


def test_check_website_health_endpoint(client, monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.endpoints.check_website_health",
        lambda url: {
            "status": "ok",
            "summary": "ok",
            "url": url,
            "http_status": 200,
            "is_healthy": True,
        },
    )
    resp = client.post(
        "/mcp/tools/check_website_health",
        data=json.dumps({"url": "https://vcfieldassistant.com"}),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert resp.get_json()["is_healthy"] is True


def test_manifest_includes_devops_tools(client):
    resp = client.get("/mcp/manifest")
    assert resp.status_code == 200
    names = {t["name"] for t in resp.get_json()["tools"]}
    assert "check_deployment_risk" in names
    assert "trigger_deployment" in names
    assert "get_deployment_status" in names
    assert "check_website_health" in names
    assert "fix_failed_deployment" in names
    assert "fetch_github_action_logs" in names
    assert "create_github_pr" in names


def test_list_agents_includes_devops(client):
    resp = client.get(
        "/api/agents",
        headers={"Authorization": "Bearer test-dev-token"},
    )
    assert resp.status_code == 200
    ids = {a["agent_id"] for a in resp.get_json()["agents"]}
    assert "devops" in ids


@pytest.mark.parametrize(
    ("path", "category", "pattern"),
    [
        ("db/schema.sql", "database_migration", "schema.sql"),
        ("package-lock.json", "dependency_change", "package-lock.json"),
        ("pnpm-lock.yaml", "dependency_change", "pnpm-lock.yaml"),
    ],
)
def test_classify_file_matches_risky_patterns(path, category, pattern):
    assert _classify_file(path) == (category, pattern)


def test_classify_file_skips_unclassified_pattern(monkeypatch):
    """An earlier risky token that has no category must not hide a later match."""
    monkeypatch.setattr(
        "bigas.resources.devops.service.RISKY_PATH_PATTERNS",
        ("notes/", "migrations/", "deploy.sh"),
    )
    path = "notes/db/migrations/001.sql"
    category, pattern = _classify_file(path)
    assert category == "database_migration"
    assert pattern == "migrations/"
    assert _finding_flag_reason(path, category, pattern) == "path matches 'migrations/'"
    assert _classify_file("notes/readme.md") == (None, None)


def test_get_deployment_status_invalid_run_id(client):
    resp = client.post(
        "/mcp/tools/get_deployment_status",
        data=json.dumps({"repo": "mckort/vcfieldassistant", "run_id": "not-a-number"}),
        content_type="application/json",
    )
    assert resp.status_code == 400
    assert "integer" in resp.get_json()["error"].lower()


class _NoProdGitHubClient(_FakeGitHubClient):
    def list_releases(self, owner, repo, *, limit=50):
        return []

    def latest_release_with_prefix(self, owner, repo, prefix):
        return None

    def get_latest_release_tag(self, owner, repo):
        return None


def test_check_deployment_risk_without_prod_version_does_not_compare_main_to_main(monkeypatch):
    fake = _NoProdGitHubClient()
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: fake,
    )
    result = check_deployment_risk(project_key="VFA")
    assert result["no_prod_version"] is True
    assert result["total_files_changed"] == 0
    assert "main → main" not in result["summary"]
    assert "no production deploy version" in result["summary"].lower()
    assert fake.compared == []


def test_latest_release_with_prefix_paginates(monkeypatch):
    from bigas.resources.devops.github_actions import GitHubActionsClient

    pages = [
        [{"tag_name": f"other-{i}", "draft": False} for i in range(100)],
        [{"tag_name": "deploy-web-20260819-120100-def5678", "draft": False}],
    ]
    calls = {"n": 0}

    class _Resp:
        status_code = 200
        text = ""

        def raise_for_status(self):
            return None

        def json(self):
            idx = calls["n"]
            calls["n"] += 1
            return pages[idx]

    def _fake_get(url, headers=None, params=None, timeout=None):
        assert params.get("page") in (1, 2)
        return _Resp()

    monkeypatch.setattr("bigas.resources.devops.github_actions.requests.get", _fake_get)
    client = GitHubActionsClient("test-token")
    rel = client.latest_release_with_prefix("mckort", "vcfieldassistant", "deploy-web-")
    assert rel is not None
    assert rel["tag_name"].startswith("deploy-web-")
    assert calls["n"] == 2


def test_list_commits_empty_body_is_no_commits(monkeypatch):
    import json

    from bigas.resources.devops.github_actions import GitHubActionsClient

    class _Resp:
        status_code = 204
        text = ""

        def raise_for_status(self):
            return None

        def json(self):
            raise json.JSONDecodeError("Expecting value", "", 0)

    monkeypatch.setattr(
        "bigas.resources.devops.github_actions.requests.get",
        lambda *args, **kwargs: _Resp(),
    )
    client = GitHubActionsClient("test-token")
    assert client.list_commits("acme", "mobile", sha="main") == []


def test_close_pull_request_posts_issue_comment(monkeypatch):
    from bigas.resources.devops.github_actions import GitHubActionsClient

    calls = []

    class _Resp:
        status_code = 200
        text = "{}"

        def raise_for_status(self):
            return None

        def json(self):
            return {"state": "closed", "number": 9}

    def _patch(url, headers=None, json=None, timeout=None):
        calls.append(("patch", url, json))
        return _Resp()

    def _post(url, headers=None, json=None, timeout=None):
        calls.append(("post", url, json))
        return _Resp()

    monkeypatch.setattr("bigas.resources.devops.github_actions.requests.patch", _patch)
    monkeypatch.setattr("bigas.resources.devops.github_actions.requests.post", _post)
    GitHubActionsClient("test-token").close_pull_request("acme", "web", 9, comment="bye")
    assert calls[0][0] == "patch"
    assert calls[0][1].endswith("/pulls/9")
    assert calls[1] == (
        "post",
        "https://api.github.com/repos/acme/web/issues/9/comments",
        {"body": "bye"},
    )


def test_path_deploy_components():
    assert path_deploy_components("web/src/App.tsx") == frozenset({"web"})
    assert path_deploy_components("backend/src/index.ts") == frozenset({"backend"})
    assert path_deploy_components("db/migrations/001.sql") == frozenset({"backend"})
    assert "backend" in path_deploy_components("README.md")
    assert "web" in path_deploy_components("README.md")


def test_filter_unchanged_workflows_skips_empty_surfaces():
    workflows = ["deploy-backend.yml", "deploy-web.yml"]
    to_run, skipped = filter_unchanged_workflows(
        workflows,
        {
            "no_prod_version": False,
            "component_changes": {"backend": [], "web": ["web/src/App.tsx"]},
            "total_files_changed": 1,
        },
    )
    assert to_run == ["deploy-web.yml"]
    assert skipped == [
        {"workflow": "deploy-backend.yml", "reason": "no backend changes vs prod"}
    ]


def test_filter_unchanged_workflows_skips_app_when_empty():
    to_run, skipped = filter_unchanged_workflows(
        ["deploy.yml"],
        {"no_prod_version": False, "component_changes": {}, "total_files_changed": 0},
    )
    assert to_run == []
    assert skipped[0]["workflow"] == "deploy.yml"


def test_filter_unchanged_workflows_keeps_first_deploy():
    to_run, skipped = filter_unchanged_workflows(
        ["deploy-backend.yml", "deploy-web.yml"],
        {"no_prod_version": True, "total_files_changed": 0},
    )
    assert to_run == ["deploy-backend.yml", "deploy-web.yml"]
    assert skipped == []


def test_filter_unchanged_workflows_keeps_all_when_compare_failed():
    to_run, skipped = filter_unchanged_workflows(
        ["deploy.yml", "eas-preview-ios.yml"],
        {
            "no_prod_version": False,
            "compare_failed": True,
            "component_changes": {"backend": [], "web": [], "app": []},
            "total_files_changed": 0,
        },
    )
    assert to_run == ["deploy.yml", "eas-preview-ios.yml"]
    assert skipped == []


def test_filter_unchanged_workflows_legacy_risk_without_component_changes():
    workflows = ["deploy-backend.yml", "deploy-web.yml"]
    to_run, skipped = filter_unchanged_workflows(
        workflows,
        {"no_prod_version": False, "total_files_changed": 5},
    )
    assert to_run == workflows
    assert skipped == []


class _WebOnlyGitHubClient(_FakeGitHubClient):
    def compare_refs(self, owner, repo, base, head):
        self.compared.append((base, head))
        return {"files": [{"filename": "web/src/pages/AdminOrganizationsPage.tsx"}]}


class _NoChangeGitHubClient(_FakeGitHubClient):
    def compare_refs(self, owner, repo, base, head):
        self.compared.append((base, head))
        return {"files": []}


class _CompareFailGitHubClient(_FakeGitHubClient):
    def list_releases(self, owner, repo, *, limit=50):
        return []

    def latest_release_with_prefix(self, owner, repo, prefix):
        return None

    def get_latest_release_tag(self, owner, repo):
        return "v0.2.0"

    def get_default_branch(self, owner, repo):
        return "master"

    def compare_refs(self, owner, repo, base, head):
        from bigas.resources.devops.github_actions import GitHubActionsError

        self.compared.append((base, head))
        raise GitHubActionsError(f"Compare failed: {owner}/{repo} {base}...{head}")


class _PartialCompareFailGitHubClient(_FakeGitHubClient):
    def compare_refs(self, owner, repo, base, head):
        self.compared.append((base, head))
        if str(base).startswith("deploy-web-"):
            from bigas.resources.devops.github_actions import GitHubActionsError

            raise GitHubActionsError(f"Compare failed: {base}")
        return {"files": [{"filename": "backend/src/index.ts"}]}


def test_check_deployment_risk_partial_compare_does_not_skip_failed_component(
    monkeypatch,
):
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: _PartialCompareFailGitHubClient(),
    )
    result = check_deployment_risk(project_key="VFA", head_ref="main")
    assert result["compare_failed"] is True
    assert result["risk_level"] == "medium"
    assert result["workflows_to_run"] == ["deploy-backend.yml", "deploy-web.yml"]
    assert result["skipped_workflows"] == []
    summary = result["summary"].lower()
    assert "could not diff against production" in summary
    assert "file(s) changed" not in summary
    assert "no web changes" not in summary
    assert any("deploy-web-" in warning for warning in result["warnings"])


def test_check_deployment_risk_compare_failed_does_not_skip_workflows(monkeypatch):
    monkeypatch.delenv("BIGAS_DEPLOY_WORKFLOW_MAP", raising=False)
    monkeypatch.delenv("BIGAS_JIRA_PROJECT_REPO_MAP", raising=False)
    monkeypatch.delenv("BIGAS_DEPLOY_REPO_MAP", raising=False)
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: _CompareFailGitHubClient(),
    )
    result = check_deployment_risk(project_key="AURA", head_ref="master")
    assert result["compare_failed"] is True
    assert result["total_files_changed"] == 0
    assert result["workflows_to_run"] == ["deploy.yml", "eas-preview-ios.yml"]
    assert result["skipped_workflows"] == []
    assert "compare failed" in result["summary"].lower()
    assert "could not diff against production" in result["summary"].lower()


def test_check_deployment_risk_web_only_skips_backend(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: _WebOnlyGitHubClient(),
    )
    result = check_deployment_risk(project_key="VFA")
    assert result["component_changes"]["web"]
    assert result["component_changes"]["backend"] == []
    assert result["workflows_to_run"] == ["deploy-web.yml"]
    assert any("deploy-backend.yml" in s["workflow"] for s in result["skipped_workflows"])
    assert "skipping" in result["summary"].lower()


def test_trigger_deployment_skips_backend_when_web_only(monkeypatch):
    monkeypatch.setattr("bigas.resources.devops.service.time.sleep", lambda _: None)
    fake = _WebOnlyGitHubClient()
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: fake,
    )
    result = trigger_deployment(project_key="VFA")
    assert [item["workflow"] for item in result["triggered"]] == ["deploy-web.yml"]
    assert result["skipped_workflows"][0]["workflow"] == "deploy-backend.yml"
    assert [dispatch[2] for dispatch in fake.dispatches] == ["deploy-web.yml"]
    assert [item["component"] for item in result["prod_markers"]] == ["backend"]
    assert result["prod_markers"][0]["tag_name"].startswith("deploy-backend-")
    assert result["prod_markers"][0]["sha"] == "new-deploy-commit"
    assert "recorded prod marker" in result["summary"].lower()


def test_trigger_deployment_skips_all_when_no_changes(monkeypatch):
    monkeypatch.setattr("bigas.resources.devops.service.time.sleep", lambda _: None)
    fake = _NoChangeGitHubClient()
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: fake,
    )
    result = trigger_deployment(project_key="VFA")
    assert result["status"] == "ok"
    assert result["triggered"] == []
    assert fake.dispatches == []
    assert len(result["skipped_workflows"]) == 2
    assert "nothing to deploy" in result["summary"].lower()
    assert {item["component"] for item in result["prod_markers"]} == {"backend", "web"}
    assert "recorded prod marker" in result["summary"].lower()


class _AlreadyMarkedGitHubClient(_NoChangeGitHubClient):
    def get_commit_sha(self, owner, repo, ref):
        return "same-deploy-commit"


def test_trigger_deployment_does_not_restamp_current_prod_sha(monkeypatch):
    monkeypatch.setattr("bigas.resources.devops.service.time.sleep", lambda _: None)
    fake = _AlreadyMarkedGitHubClient()
    monkeypatch.setattr(
        "bigas.resources.devops.service._github_client",
        lambda token=None: fake,
    )
    result = trigger_deployment(project_key="VFA")
    assert result["triggered"] == []
    assert result["prod_markers"] == []
    assert fake.prereleases == []


class _CrossRepoMarkerClient:
    def __init__(self):
        self.prereleases = []
        self._marker = None

    def get_commit_sha(self, owner, repo, ref):
        if str(ref).startswith("deploy-app-"):
            return "live-sha"
        return "live-sha"

    def latest_release_with_prefix(self, owner, repo, prefix):
        return self._marker

    def create_prerelease(self, owner, repo, *, tag_name, target_sha, name, body):
        created = {
            "tag_name": tag_name,
            "target_sha": target_sha,
            "name": name,
            "body": body,
            "html_url": f"https://github.com/{owner}/{repo}/releases/tag/{tag_name}",
        }
        self.prereleases.append(created)
        self._marker = {"tag_name": tag_name}
        return created


def test_stamp_cross_repo_deploy_marker_creates_deploy_app_prerelease():
    client = _CrossRepoMarkerClient()
    marker = stamp_cross_repo_deploy_marker(client, "mckort", "mylifesdeed", "main")
    assert marker is not None
    assert marker["tag_name"].startswith("deploy-app-")
    assert marker["sha"] == "live-sha"
    assert len(client.prereleases) == 1


def test_stamp_cross_repo_deploy_marker_skips_when_already_at_sha():
    client = _CrossRepoMarkerClient()
    client._marker = {"tag_name": "deploy-app-20261204-090000-live"}
    assert stamp_cross_repo_deploy_marker(client, "mckort", "mylifesdeed", "main") is None
    assert client.prereleases == []


def test_stamp_cross_repo_deploy_marker_tolerates_empty_prerelease():
    client = _CrossRepoMarkerClient()
    client.create_prerelease = lambda *args, **kwargs: None
    marker = stamp_cross_repo_deploy_marker(client, "mckort", "mylifesdeed", "main")
    assert marker is not None
    assert marker["tag_name"].startswith("deploy-app-")
    assert marker["sha"] == "live-sha"
    assert marker["html_url"] == ""
