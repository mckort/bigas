"""Unit tests for Jira AI automation helpers (no network)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from bigas.resources.product.create_release_notes.jira_client import (
    adf_to_plain_text,
    markdown_to_adf,
)
from bigas.resources.product.jira_automation.comments import (
    format_human_comments,
    issue_discord_label,
)
from bigas.resources.product.jira_automation.config import (
    BIGAS_COMMENT_MARKER,
    HANDLER_DESIGN,
    HANDLER_IMPLEMENT,
    HANDLER_RESEARCH,
    JiraAutomationConfig,
)
from bigas.resources.product.jira_automation.description import (
    BRIEF_HEADING,
    DELIVERABLE_HEADING,
    PLAN_HEADING,
    RESEARCH_HEADING,
    extract_brief,
    extract_section,
    upsert_deliverable_section,
    upsert_plan_section,
    upsert_research_section,
)
from bigas.resources.product.jira_automation.idempotency import IdempotencyCache
from bigas.resources.product.jira_automation.quota import DailyQuota
from bigas.resources.product.jira_automation.research import ResearchHandlerError
from bigas.resources.product.jira_automation import service as jira_automation_service
from bigas.resources.product.jira_automation.service import (
    JiraAutomationService,
    parse_automation_payload,
    verify_webhook_secret,
)


def test_markdown_to_adf_roundtrip_plain():
    md = "## Brief\nHello\n\n## AI Research (Bigas)\n- one\n- two\n"
    adf = markdown_to_adf(md)
    assert adf["type"] == "doc"
    text = adf_to_plain_text(adf)
    assert "## Brief" in text
    assert "Hello" in text
    assert "- one" in text
    assert "- two" in text


def test_adf_heading_roundtrip_preserves_brief_contract():
    """Re-reading ADF must keep ## markers so Brief is not polluted by AI Research."""
    original = (
        f"{BRIEF_HEADING}\n"
        "Ship export from Attio\n\n"
        f"{RESEARCH_HEADING}\n"
        "### What we want\n"
        "old goals\n"
    )
    plain = adf_to_plain_text(markdown_to_adf(original))
    assert extract_brief(plain) == "Ship export from Attio"
    updated = upsert_research_section(plain, research_markdown="### What we want\nnew goals")
    assert extract_brief(updated) == "Ship export from Attio"
    assert "old goals" not in updated
    assert "new goals" in updated
    # Second Jira write/read cycle still preserves Brief
    plain2 = adf_to_plain_text(markdown_to_adf(updated))
    assert extract_brief(plain2) == "Ship export from Attio"


def test_extract_brief_and_upsert_preserves_plan():
    original = (
        f"{BRIEF_HEADING}\n"
        "Ship export from Attio\n\n"
        f"{RESEARCH_HEADING}\n"
        "old research\n\n"
        "## AI Plan (Bigas)\n"
        "keep this plan\n"
    )
    assert extract_brief(original) == "Ship export from Attio"
    updated = upsert_research_section(original, research_markdown="### What we want\nNew goals")
    assert "Ship export from Attio" in updated
    assert "New goals" in updated
    assert "keep this plan" in updated
    assert "old research" not in updated


def test_extract_brief_without_heading_uses_pre_ai_text():
    text = "Human wrote this briefly.\n\n## AI Research (Bigas)\nAI stuff\n"
    assert extract_brief(text) == "Human wrote this briefly."


def test_upsert_plan_preserves_brief_and_research():
    original = (
        f"{BRIEF_HEADING}\n"
        "Brand reports with logo\n\n"
        f"{RESEARCH_HEADING}\n"
        "### What we want\n"
        "Allow custom logo on PDF reports\n\n"
        f"{PLAN_HEADING}\n"
        "old plan\n"
    )
    updated = upsert_plan_section(original, plan_markdown="### How to build it\nNew plan")
    assert extract_brief(updated) == "Brand reports with logo"
    assert "Allow custom logo on PDF reports" in extract_section(updated, RESEARCH_HEADING)
    assert "New plan" in extract_section(updated, PLAN_HEADING)
    assert "old plan" not in updated


def test_description_parsing_ignores_llm_subsection_headers():
    """LLM research/plan bodies use ### headings; only ## Brief/Research/Plan are parsed."""
    research_body = (
        "### What's going on\n"
        "Context here\n\n"
        "### Done when\n"
        "- criterion one\n"
    )
    plan_body = (
        "### How to build it\n"
        "Build steps\n\n"
        "### Docs impact\n"
        "Update README\n"
    )
    description = upsert_plan_section(
        upsert_research_section(
            f"{BRIEF_HEADING}\nShip feature\n",
            research_markdown=research_body,
        ),
        plan_markdown=plan_body,
    )
    assert extract_brief(description) == "Ship feature"
    assert "Context here" in extract_section(description, RESEARCH_HEADING)
    assert "Build steps" in extract_section(description, PLAN_HEADING)
    assert "Update README" in extract_section(description, PLAN_HEADING)


def test_config_maps_design_status(monkeypatch):
    monkeypatch.setenv("JIRA_AUTOMATION_WEBHOOK_SECRET", "abc")
    cfg = JiraAutomationConfig.from_env()
    assert cfg.handler_for_status("Design and plan (AI)") == HANDLER_DESIGN
    assert cfg.status_design_approval == "Design approval (manual)"


def test_format_human_comments_skips_bigas_marker():
    comments = [
        {
            "created": "2026-07-24T10:00:00.000+0200",
            "author": {"displayName": "Marcus"},
            "body": {"type": "doc", "version": 1, "content": [
                {"type": "paragraph", "content": [{"type": "text", "text": "Use PNG logos only"}]}
            ]},
        },
        {
            "created": "2026-07-24T10:01:00.000+0200",
            "author": {"displayName": "Bigas"},
            "body": {"type": "doc", "version": 1, "content": [
                {"type": "paragraph", "content": [
                    {"type": "text", "text": f"{BIGAS_COMMENT_MARKER} Research complete."}
                ]}
            ]},
        },
    ]
    text = format_human_comments(comments)
    assert "Use PNG logos only" in text
    assert "Marcus" in text
    assert BIGAS_COMMENT_MARKER not in text


def test_issue_discord_label_includes_summary():
    assert issue_discord_label("VFA-14", "Brand reports") == "`VFA-14` — Brand reports"
    assert issue_discord_label("VFA-14", "") == "`VFA-14`"


def test_title_with_issue_key_prefixes_once():
    from bigas.resources.product.jira_automation.final_approval import (
        title_with_issue_key,
    )

    assert title_with_issue_key("Fix MCP token", "VFA-51") == "VFA-51: Fix MCP token"
    assert title_with_issue_key("VFA-51: Fix MCP token", "VFA-51") == "VFA-51: Fix MCP token"


def test_should_skip_auto_ticket_dependabot_and_release():
    from bigas.resources.product.jira_automation.final_approval import (
        should_skip_auto_ticket,
    )

    class FakeCfg:
        def automerge_branch_for_project(self, project_key, repo, labels=None):
            return "staging"

        def base_branch_for_repo(self, repo):
            return "main"

    cfg = FakeCfg()
    assert (
        should_skip_auto_ticket(
            {
                "title": "Bump lodash",
                "user": {"login": "dependabot[bot]"},
                "head": {"ref": "dependabot/npm/lodash"},
                "base": {"ref": "staging"},
            },
            repo="mckort/vcfieldassistant",
            project_key="VFA",
            cfg=cfg,
        )
        == "dependabot"
    )
    assert (
        should_skip_auto_ticket(
            {
                "title": "Release 0.1.0: merge staging into main",
                "user": {"login": "marcus"},
                "head": {"ref": "staging"},
                "base": {"ref": "main"},
            },
            repo="mckort/vcfieldassistant",
            project_key="VFA",
            cfg=cfg,
        )
        == "release_pr"
    )
    assert (
        should_skip_auto_ticket(
            {
                "title": "Release 0.2.3: merge staging-0.2.3 into main",
                "user": {"login": "marcus"},
                "head": {"ref": "staging-0.2.3"},
                "base": {"ref": "main"},
            },
            repo="mckort/vcfieldassistant",
            project_key="VFA",
            cfg=cfg,
        )
        == "release_pr"
    )
    assert (
        should_skip_auto_ticket(
            {
                "title": "Resolve conflicts: staging-0.3.0 onto main",
                "user": {"login": "github-actions[bot]"},
                "head": {"ref": "bigas-rebase/staging-0.3.0"},
                "base": {"ref": "staging-0.3.0"},
            },
            repo="mckort/vcfieldassistant",
            project_key="VFA",
            cfg=cfg,
        )
        == "release_pr"
    )
    assert (
        should_skip_auto_ticket(
            {
                "title": "Fix MCP token",
                "user": {"login": "marcus"},
                "head": {"ref": "fix/mcp"},
                "base": {"ref": "staging"},
            },
            repo="mckort/vcfieldassistant",
            project_key="VFA",
            cfg=cfg,
        )
        is None
    )


def test_ensure_board_ticket_creates_once_and_retitles(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.store import get_ticket_store

    ticket_store_module._store = None
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)
    monkeypatch.delenv("BIGAS_PROJECT_ACTIVE_FIX_VERSION", raising=False)

    from bigas.tickets.release_store import reset_release_store_for_tests
    from bigas.tickets.releases import create_release

    reset_release_store_for_tests()
    create_release("FYDA", name="0.2.3")

    patched: list[dict] = []
    posted: list[str] = []

    class FakeCfg:
        status_final_approval = "Final approval (manual)"
        project_repos = {"FYDA": "mckort/fulfillyourdreamadventure"}

        def is_project_allowed(self, project_key: str) -> bool:
            return project_key == "FYDA"

        def automerge_branch_for_project(self, project_key, repo, labels=None, fix_version=None):
            return "main"

        def base_branch_for_repo(self, repo):
            return "main"

    monkeypatch.setattr(fa.JiraAutomationConfig, "from_env", staticmethod(lambda: FakeCfg()))
    monkeypatch.setattr(
        fa,
        "_update_pr_title_and_body",
        lambda **kwargs: patched.append(kwargs) or True,
    )
    monkeypatch.setattr(fa, "_post_discord", lambda msg: posted.append(msg))

    pr = {
        "number": 9,
        "title": "Fix MCP token",
        "body": "Creating a token crashed.",
        "user": {"login": "marcus"},
        "head": {"ref": "fix/mcp", "sha": "2b45d003ea32204b73c935efa4d8cd5ad92bb1e6"},
        "base": {"ref": "main"},
    }
    first = fa.ensure_board_ticket_for_pr(
        repo="mckort/fulfillyourdreamadventure",
        pr=pr,
        pr_url="https://github.com/mckort/fulfillyourdreamadventure/pull/9",
        github_token="tok",
        pr_number=9,
        status="To Do",
        retitle=True,
    )
    assert first.get("created") is True
    key = first.get("issue_key")
    assert key and key.startswith("FYDA-")
    assert first.get("retitled") is True
    assert patched and patched[0]["title"].startswith(f"{key}:")
    store = get_ticket_store()
    ticket = store.get_ticket_by_key(key)
    assert ticket is not None
    assert ticket.get("status") == "To Do"
    assert ticket.get("fix_version") == "0.2.3"
    assert "pull/9" in (ticket.get("description") or "")
    assert "2b45d003ea32204b73c935efa4d8cd5ad92bb1e6" in (ticket.get("description") or "")

    second = fa.ensure_board_ticket_for_pr(
        repo="mckort/fulfillyourdreamadventure",
        pr={
            "number": 9,
            "title": "Fix MCP token",
            "body": "Creating a token crashed.",
            "user": {"login": "marcus"},
            "head": {"ref": "fix/mcp"},
            "base": {"ref": "main"},
        },
        pr_url="https://github.com/mckort/fulfillyourdreamadventure/pull/9",
        github_token="tok",
        pr_number=9,
        status="To Do",
        retitle=True,
    )
    assert second.get("created") is False
    assert second.get("issue_key") == key
    ticket_store_module._store = None
    reset_release_store_for_tests()


def test_ensure_board_ticket_retargets_unversioned_staging_to_board_default(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.release_store import reset_release_store_for_tests
    from bigas.tickets.releases import create_release

    ticket_store_module._store = None
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)
    monkeypatch.setenv("PROJECT_BRANCH_MAPPING", "VFA:staging,DEFAULT:main")
    reset_release_store_for_tests()
    create_release("VFA", name="0.2.4", is_default=True)

    patched: list[dict] = []

    class FakeCfg:
        status_final_approval = "Final approval (manual)"
        project_repos = {"VFA": "mckort/vcfieldassistant"}
        project_branch_map = {"VFA": "staging", "DEFAULT": "main"}
        repo_base_branches = {}
        default_base_branch = "main"

        def is_project_allowed(self, project_key: str) -> bool:
            return project_key == "VFA"

        def automerge_branch_for_project(self, project_key, repo, labels=None, fix_version=None):
            if fix_version:
                return f"staging-{fix_version}"
            return "staging"

        def base_branch_for_repo(self, repo):
            return "main"

    monkeypatch.setattr(fa.JiraAutomationConfig, "from_env", staticmethod(lambda: FakeCfg()))
    monkeypatch.setattr(
        fa,
        "_update_pr_title_and_body",
        lambda **kwargs: patched.append(kwargs) or True,
    )
    monkeypatch.setattr(fa, "_post_discord", lambda msg: None)
    monkeypatch.setattr(
        "bigas.resources.product.release_branches.ensure_versioned_release_branch",
        lambda **kwargs: {"branch": kwargs.get("branch"), "created": True, "source": "main"},
    )

    pr = {
        "number": 201,
        "title": "Keep meeting-notes colors readable in Apple Mail",
        "body": "Fix iOS Mail colors.",
        "user": {"login": "marcus"},
        "head": {"ref": "fix/ios-mail-apple-colors"},
        "base": {"ref": "staging"},
    }
    result = fa.ensure_board_ticket_for_pr(
        repo="mckort/vcfieldassistant",
        pr=pr,
        pr_url="https://github.com/mckort/vcfieldassistant/pull/201",
        github_token="tok",
        pr_number=201,
        status="To Do",
        retitle=True,
    )
    assert result.get("ok") is True
    assert result.get("retargeted_base") == "staging-0.2.4"
    assert any(item.get("base") == "staging-0.2.4" for item in patched)
    assert (((pr.get("base") or {}).get("ref")) == "staging-0.2.4")
    ticket_store_module._store = None
    reset_release_store_for_tests()


def _vfa_retarget_cfg():
    class FakeCfg:
        status_final_approval = "Final approval (manual)"
        project_repos = {"VFA": "mckort/vcfieldassistant"}
        project_branch_map = {"VFA": "staging", "DEFAULT": "main"}
        repo_base_branches = {}
        default_base_branch = "main"

        def is_project_allowed(self, project_key: str) -> bool:
            return project_key == "VFA"

        def automerge_branch_for_project(self, project_key, repo, labels=None, fix_version=None):
            if labels and any(str(label).lower() == "hotfix" for label in labels):
                return "main"
            if fix_version:
                return f"staging-{fix_version}"
            return "staging"

        def base_branch_for_repo(self, repo):
            return "main"

    return FakeCfg()


def test_ensure_board_ticket_retargets_main_to_versioned_staging(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.release_store import reset_release_store_for_tests
    from bigas.tickets.releases import create_release

    ticket_store_module._store = None
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)
    monkeypatch.setenv("PROJECT_BRANCH_MAPPING", "VFA:staging,DEFAULT:main")
    reset_release_store_for_tests()
    create_release("VFA", name="0.2.5", is_default=True)

    patched: list[dict] = []
    monkeypatch.setattr(fa.JiraAutomationConfig, "from_env", staticmethod(lambda: _vfa_retarget_cfg()))
    monkeypatch.setattr(
        fa,
        "_update_pr_title_and_body",
        lambda **kwargs: patched.append(kwargs) or True,
    )
    monkeypatch.setattr(fa, "_post_discord", lambda msg: None)
    monkeypatch.setattr(
        "bigas.resources.product.release_branches.ensure_versioned_release_branch",
        lambda **kwargs: {"branch": kwargs.get("branch"), "created": True, "source": "main"},
    )

    pr = {
        "number": 204,
        "title": "Keep meeting-notes body copy readable on Gmail iOS",
        "body": "VFA-60 locked Apple Mail colors, but Gmail iOS still inverted Summary.",
        "user": {"login": "marcus"},
        "head": {"ref": "fix/gmail-ios-email-blend"},
        "base": {"ref": "main"},
    }
    result = fa.ensure_board_ticket_for_pr(
        repo="mckort/vcfieldassistant",
        pr=pr,
        pr_url="https://github.com/mckort/vcfieldassistant/pull/204",
        github_token="tok",
        pr_number=204,
        status="To Do",
        retitle=True,
    )
    assert result.get("ok") is True
    assert result.get("created") is True
    assert result.get("issue_key") != "VFA-60"
    assert result.get("retargeted_base") == "staging-0.2.5"
    assert any(item.get("base") == "staging-0.2.5" for item in patched)
    assert (((pr.get("base") or {}).get("ref")) == "staging-0.2.5")
    ticket_store_module._store = None
    reset_release_store_for_tests()


def test_versioned_staging_merge_blocked_on_main(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa

    monkeypatch.setenv("PROJECT_BRANCH_MAPPING", "VFA:staging,DEFAULT:main")
    reason = fa.versioned_staging_merge_blocked(
        {"base": {"ref": "main"}, "labels": []},
        "mckort/vcfieldassistant",
    )
    assert reason
    assert "staging-x.y.z" in reason


def test_versioned_staging_merge_allows_versioned_base(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa

    monkeypatch.setenv("PROJECT_BRANCH_MAPPING", "VFA:staging,DEFAULT:main")
    assert (
        fa.versioned_staging_merge_blocked(
            {"base": {"ref": "staging-0.3.0"}, "labels": []},
            "mckort/vcfieldassistant",
        )
        is None
    )


def test_versioned_staging_merge_allows_release_pr_onto_main(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa

    monkeypatch.setenv("PROJECT_BRANCH_MAPPING", "VFA:staging,DEFAULT:main")
    release = {
        "title": "Release 0.71.0: merge staging-0.71.0 into main (VFA-199, VFA-200)",
        "head": {"ref": "staging-0.71.0"},
        "base": {"ref": "main"},
        "labels": [],
    }
    assert fa.versioned_staging_merge_blocked(release, "mckort/vcfieldassistant") is None
    assert (
        fa.versioned_staging_merge_blocked(
            {
                "title": "Ship the cut",
                "head": {"ref": "staging-0.71.0"},
                "base": {"ref": "main"},
                "labels": [],
            },
            "mckort/vcfieldassistant",
        )
        is None
    )
    assert (
        fa.versioned_staging_merge_blocked(
            {
                "title": "Resolve conflicts: staging-0.71.0 onto main",
                "head": {"ref": "bigas-rebase/staging-0.71.0"},
                "base": {"ref": "main"},
                "labels": [],
            },
            "mckort/vcfieldassistant",
        )
        is None
    )


def test_ensure_board_ticket_retargets_stale_versioned_base_to_default(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.release_store import reset_release_store_for_tests
    from bigas.tickets.releases import create_release

    ticket_store_module._store = None
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)
    monkeypatch.setenv("PROJECT_BRANCH_MAPPING", "VFA:staging,DEFAULT:main")
    reset_release_store_for_tests()
    create_release("VFA", name="0.3.0", is_default=False)
    create_release("VFA", name="0.4.0", is_default=True)

    patched: list[dict] = []
    monkeypatch.setattr(fa.JiraAutomationConfig, "from_env", staticmethod(lambda: _vfa_retarget_cfg()))
    monkeypatch.setattr(
        fa,
        "_update_pr_title_and_body",
        lambda **kwargs: patched.append(kwargs) or True,
    )
    monkeypatch.setattr(fa, "_post_discord", lambda msg: None)
    monkeypatch.setattr(
        "bigas.resources.product.release_branches.ensure_versioned_release_branch",
        lambda **kwargs: {"branch": kwargs.get("branch"), "created": True, "source": "main"},
    )

    pr = {
        "number": 212,
        "title": "Allow adding investment rounds before status is Invested",
        "body": "Show Add round even when status is not Invested.",
        "user": {"login": "marcus"},
        "head": {"ref": "feat/add-round-without-invested"},
        "base": {"ref": "staging-0.3.0"},
    }
    result = fa.ensure_board_ticket_for_pr(
        repo="mckort/vcfieldassistant",
        pr=pr,
        pr_url="https://github.com/mckort/vcfieldassistant/pull/212",
        github_token="tok",
        pr_number=212,
        status="To Do",
        retitle=True,
    )
    assert result.get("ok") is True
    assert result.get("retargeted_base") == "staging-0.4.0"
    assert any(item.get("base") == "staging-0.4.0" for item in patched)
    assert (((pr.get("base") or {}).get("ref")) == "staging-0.4.0")
    ticket_store_module._store = None
    reset_release_store_for_tests()


def test_ensure_board_ticket_keeps_explicit_ticket_version(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.release_store import reset_release_store_for_tests
    from bigas.tickets.releases import create_release
    from bigas.tickets.service import TicketService

    ticket_store_module._store = None
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)
    monkeypatch.setenv("PROJECT_BRANCH_MAPPING", "VFA:staging,DEFAULT:main")
    reset_release_store_for_tests()
    create_release("VFA", name="0.3.0", is_default=False)
    create_release("VFA", name="0.4.0", is_default=True)

    ticket = TicketService().create_ticket_for_project(
        "VFA",
        title="Stay on 0.3.0",
        description="Explicit older cut.",
        git_ref="staging-0.3.0",
    )
    key = ticket["key"]

    patched: list[dict] = []
    monkeypatch.setattr(fa.JiraAutomationConfig, "from_env", staticmethod(lambda: _vfa_retarget_cfg()))
    monkeypatch.setattr(
        fa,
        "_update_pr_title_and_body",
        lambda **kwargs: patched.append(kwargs) or True,
    )
    monkeypatch.setattr(fa, "_post_discord", lambda msg: None)
    monkeypatch.setattr(
        "bigas.resources.product.release_branches.ensure_versioned_release_branch",
        lambda **kwargs: {"branch": kwargs.get("branch"), "created": True, "source": "main"},
    )

    pr = {
        "number": 213,
        "title": f"{key}: Stay on 0.3.0",
        "body": key,
        "user": {"login": "marcus"},
        "head": {"ref": "feat/stay-on-030"},
        "base": {"ref": "staging-0.3.0"},
    }
    result = fa.ensure_board_ticket_for_pr(
        repo="mckort/vcfieldassistant",
        pr=pr,
        pr_url="https://github.com/mckort/vcfieldassistant/pull/213",
        github_token="tok",
        pr_number=213,
        status="To Do",
        retitle=True,
    )
    assert result.get("ok") is True
    assert result.get("retargeted_base") is None
    assert not any(item.get("base") for item in patched)
    assert (((pr.get("base") or {}).get("ref")) == "staging-0.3.0")
    ticket_store_module._store = None
    reset_release_store_for_tests()


def test_ensure_board_ticket_retargets_pr_locked_ticket_version(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.release_store import get_release_store, reset_release_store_for_tests
    from bigas.tickets.releases import create_release
    from bigas.tickets.service import TicketService

    ticket_store_module._store = None
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)
    monkeypatch.setenv("PROJECT_BRANCH_MAPPING", "VFA:staging,DEFAULT:main")
    reset_release_store_for_tests()
    create_release("VFA", name="0.7.0", is_default=False)
    create_release("VFA", name="0.8.0", is_default=True)
    item = get_release_store().get_release_by_name("VFA", "0.7.0")
    get_release_store().update_release(item["release_id"], pr_locked=True)

    ticket = TicketService().create_ticket_for_project(
        "VFA",
        title="Opened on a locked cut",
        description="Should move to 0.8.0.",
        git_ref="staging-0.7.0",
    )
    key = ticket["key"]
    assert ticket.get("fix_version") == "0.8.0"

    patched: list[dict] = []
    monkeypatch.setattr(fa.JiraAutomationConfig, "from_env", staticmethod(lambda: _vfa_retarget_cfg()))
    monkeypatch.setattr(
        fa,
        "_update_pr_title_and_body",
        lambda **kwargs: patched.append(kwargs) or True,
    )
    monkeypatch.setattr(fa, "_post_discord", lambda msg: None)
    monkeypatch.setattr(
        "bigas.resources.product.release_branches.ensure_versioned_release_branch",
        lambda **kwargs: {"branch": kwargs.get("branch"), "created": True, "source": "main"},
    )

    pr = {
        "number": 215,
        "title": f"{key}: Opened on a locked cut",
        "body": key,
        "user": {"login": "marcus"},
        "head": {"ref": "feat/locked-cut"},
        "base": {"ref": "staging-0.7.0"},
    }
    result = fa.ensure_board_ticket_for_pr(
        repo="mckort/vcfieldassistant",
        pr=pr,
        pr_url="https://github.com/mckort/vcfieldassistant/pull/215",
        github_token="tok",
        pr_number=215,
        status="To Do",
        retitle=True,
    )
    assert result.get("ok") is True
    assert result.get("retargeted_base") == "staging-0.8.0"
    assert any(item.get("base") == "staging-0.8.0" for item in patched)
    ticket_store_module._store = None
    reset_release_store_for_tests()


def test_ensure_board_ticket_retargets_released_ticket_version(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.release_store import get_release_store, reset_release_store_for_tests
    from bigas.tickets.releases import create_release
    from bigas.tickets.service import TicketService

    ticket_store_module._store = None
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)
    monkeypatch.setenv("PROJECT_BRANCH_MAPPING", "VFA:staging,DEFAULT:main")
    reset_release_store_for_tests()
    create_release("VFA", name="0.3.0", is_default=False)
    create_release("VFA", name="0.4.0", is_default=True)
    item = get_release_store().get_release_by_name("VFA", "0.3.0")
    get_release_store().update_release(item["release_id"], released=True)

    ticket = TicketService().create_ticket_for_project(
        "VFA",
        title="Opened on a released cut",
        description="Should move to 0.4.0.",
        git_ref="staging-0.3.0",
    )
    key = ticket["key"]
    assert ticket.get("fix_version") == "0.4.0"

    patched: list[dict] = []
    monkeypatch.setattr(fa.JiraAutomationConfig, "from_env", staticmethod(lambda: _vfa_retarget_cfg()))
    monkeypatch.setattr(
        fa,
        "_update_pr_title_and_body",
        lambda **kwargs: patched.append(kwargs) or True,
    )
    monkeypatch.setattr(fa, "_post_discord", lambda msg: None)
    monkeypatch.setattr(
        "bigas.resources.product.release_branches.ensure_versioned_release_branch",
        lambda **kwargs: {"branch": kwargs.get("branch"), "created": True, "source": "main"},
    )

    pr = {
        "number": 214,
        "title": f"{key}: Opened on a released cut",
        "body": key,
        "user": {"login": "marcus"},
        "head": {"ref": "feat/released-cut"},
        "base": {"ref": "staging-0.3.0"},
    }
    result = fa.ensure_board_ticket_for_pr(
        repo="mckort/vcfieldassistant",
        pr=pr,
        pr_url="https://github.com/mckort/vcfieldassistant/pull/214",
        github_token="tok",
        pr_number=214,
        status="To Do",
        retitle=True,
    )
    assert result.get("ok") is True
    assert result.get("retargeted_base") == "staging-0.4.0"
    assert any(item.get("base") == "staging-0.4.0" for item in patched)
    assert (((pr.get("base") or {}).get("ref")) == "staging-0.4.0")
    ticket_store_module._store = None
    reset_release_store_for_tests()


def test_ensure_board_ticket_skips_rebase_pr(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.release_store import reset_release_store_for_tests
    from bigas.tickets.releases import create_release

    ticket_store_module._store = None
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)
    monkeypatch.setenv("PROJECT_BRANCH_MAPPING", "VFA:staging,DEFAULT:main")
    reset_release_store_for_tests()
    create_release("VFA", name="0.4.0", is_default=True)

    patched: list[dict] = []
    monkeypatch.setattr(fa.JiraAutomationConfig, "from_env", staticmethod(lambda: _vfa_retarget_cfg()))
    monkeypatch.setattr(
        fa,
        "_update_pr_title_and_body",
        lambda **kwargs: patched.append(kwargs) or True,
    )
    monkeypatch.setattr(fa, "_post_discord", lambda msg: None)

    pr = {
        "number": 214,
        "title": "Resolve conflicts: staging-0.3.0 onto main",
        "body": "Rebase leftover work.",
        "user": {"login": "bigas"},
        "head": {"ref": "bigas-rebase/staging-0.3.0"},
        "base": {"ref": "staging-0.3.0"},
    }
    result = fa.ensure_board_ticket_for_pr(
        repo="mckort/vcfieldassistant",
        pr=pr,
        pr_url="https://github.com/mckort/vcfieldassistant/pull/214",
        github_token="tok",
        pr_number=214,
        status="To Do",
        retitle=True,
    )
    assert result.get("skipped") or result.get("retargeted_base") is None
    assert not any(item.get("base") for item in patched)
    ticket_store_module._store = None
    reset_release_store_for_tests()


def test_ensure_board_ticket_hotfix_on_main_is_not_retargeted(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.release_store import reset_release_store_for_tests
    from bigas.tickets.releases import create_release

    ticket_store_module._store = None
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)
    monkeypatch.setenv("PROJECT_BRANCH_MAPPING", "VFA:staging,DEFAULT:main")
    reset_release_store_for_tests()
    create_release("VFA", name="0.2.5", is_default=True)

    patched: list[dict] = []
    monkeypatch.setattr(fa.JiraAutomationConfig, "from_env", staticmethod(lambda: _vfa_retarget_cfg()))
    monkeypatch.setattr(
        fa,
        "_update_pr_title_and_body",
        lambda **kwargs: patched.append(kwargs) or True,
    )
    monkeypatch.setattr(fa, "_post_discord", lambda msg: None)

    pr = {
        "number": 205,
        "title": "Hotfix prod outage",
        "body": "Fix live site.",
        "user": {"login": "marcus"},
        "head": {"ref": "hotfix/outage"},
        "base": {"ref": "main"},
        "labels": [{"name": "hotfix"}],
    }
    result = fa.ensure_board_ticket_for_pr(
        repo="mckort/vcfieldassistant",
        pr=pr,
        pr_url="https://github.com/mckort/vcfieldassistant/pull/205",
        github_token="tok",
        pr_number=205,
        status="To Do",
        retitle=True,
    )
    assert result.get("ok") is True
    assert result.get("retargeted_base") is None
    assert all(item.get("base") is None for item in patched)
    ticket_store_module._store = None
    reset_release_store_for_tests()


def test_final_approval_creates_ticket_when_pr_has_no_key(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.store import get_ticket_store

    ticket_store_module._store = None
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)

    class FakeCfg:
        status_final_approval = "Final approval (manual)"
        project_repos = {"FYDA": "mckort/fulfillyourdreamadventure"}

        def is_project_allowed(self, project_key: str) -> bool:
            return project_key == "FYDA"

        def automerge_branch_for_project(self, project_key, repo, labels=None, fix_version=None):
            return "main"

        def base_branch_for_repo(self, repo):
            return "main"

    class FakeResp:
        status_code = 200
        text = "{}"

        def json(self):
            return {
                "number": 4,
                "title": "Retry worker enqueue",
                "body": "Survive deploys.",
                "user": {"login": "marcus"},
                "head": {"ref": "fix/worker"},
                "base": {"ref": "main"},
                "merged": True,
            }

    posted: list[str] = []
    monkeypatch.setattr(fa.JiraAutomationConfig, "from_env", staticmethod(lambda: FakeCfg()))
    monkeypatch.setattr(fa.requests, "get", lambda *a, **k: FakeResp())
    monkeypatch.setattr(fa, "_post_discord", lambda msg: posted.append(msg))
    monkeypatch.setenv("GITHUB_TOKEN", "tok")

    result = fa.transition_issue_to_final_approval_for_pr(
        repo="mckort/fulfillyourdreamadventure",
        pr_number=4,
        pr_url="https://github.com/mckort/fulfillyourdreamadventure/pull/4",
        github_token="tok",
    )
    key = result.get("issue_key")
    assert result.get("ok") is True
    assert result.get("created") is True
    assert result.get("reason") == "created_in_final_approval"
    assert key
    updated = get_ticket_store().get_ticket_by_key(key)
    assert updated is not None
    assert updated.get("status") == "Final approval (manual)"
    ticket_store_module._store = None


def test_extract_jira_issue_key_from_pr_texts():
    from bigas.resources.product.jira_automation.final_approval import (
        extract_jira_issue_key,
        extract_pr_ticket_key,
        squash_commit_title,
        title_with_issue_key,
    )

    assert extract_jira_issue_key("VFA-14: Brand reports", "") == "VFA-14"
    assert extract_jira_issue_key("title", "Jira: WAYW-3\nmore") == "WAYW-3"
    assert extract_jira_issue_key("no key here") is None
    assert extract_jira_issue_key("staging-0.71.0") is None
    assert (
        extract_jira_issue_key(
            "Release 0.71.0: merge staging-0.71.0 into main (VFA-199, VFA-200)"
        )
        == "VFA-199"
    )
    assert (
        extract_pr_ticket_key(
            {
                "title": "Keep meeting-notes readable",
                "body": "VFA-60 locked Apple Mail colors, but Gmail iOS still inverted text.",
                "head": {"ref": "fix/gmail-ios-email-blend"},
            }
        )
        is None
    )
    assert (
        extract_pr_ticket_key(
            {
                "title": "VFA-14: Brand reports",
                "body": "Mentions VFA-99 in passing.",
                "head": {"ref": "fix/brand"},
            }
        )
        == "VFA-14"
    )
    assert (
        extract_pr_ticket_key(
            {
                "title": "Keep colors readable",
                "body": "",
                "head": {"ref": "fix/VFA-14-ios-mail"},
            }
        )
        == "VFA-14"
    )
    assert squash_commit_title("VFA-59: fix deploy", 198) == "VFA-59: fix deploy (#198)"
    assert squash_commit_title("VFA-59: fix deploy (#198)", 198) == "VFA-59: fix deploy (#198)"
    assert squash_commit_title("", 12) == "Merge pull request (#12)"
    assert title_with_issue_key("fix deploy", "VFA-59") == "VFA-59: fix deploy"


def test_final_approval_skips_when_already_in_status(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa

    posted: list[str] = []

    class FakeJira:
        def get_issue(self, key, fields=None):
            return {
                "fields": {
                    "summary": "Optimize website",
                    "status": {"name": "Final approval (manual)"},
                }
            }

        def transition_issue(self, *args, **kwargs):
            raise AssertionError("should not transition when already in status")

    class FakeCfg:
        status_final_approval = "Final approval (manual)"

        def is_project_allowed(self, project_key: str) -> bool:
            return project_key == "FYDA"

    class FakeResp:
        status_code = 200
        text = "{}"

        def json(self):
            return {
                "title": "FYDA-1: Optimize website",
                "body": "Jira: FYDA-1",
                "head": {"ref": "feature"},
                "merged": True,
            }

    monkeypatch.setattr(fa.JiraAutomationConfig, "from_env", staticmethod(lambda: FakeCfg()))
    monkeypatch.setattr(fa, "JiraClient", lambda cfg: FakeJira())
    monkeypatch.setattr(
        fa, "JiraConfig", type("JC", (), {"from_env": staticmethod(lambda: object())})
    )
    monkeypatch.setattr(fa.requests, "get", lambda *a, **k: FakeResp())
    monkeypatch.setattr(fa, "_post_discord", lambda msg: posted.append(msg))
    monkeypatch.setenv("GITHUB_TOKEN", "tok")

    result = fa.transition_issue_to_final_approval_for_pr(
        repo="mckort/fundlyourdreamadventure",
        pr_number=2,
        pr_url="https://github.com/mckort/fundlyourdreamadventure/pull/2",
        github_token="tok",
    )
    assert result.get("ok") is True
    assert result.get("skipped") is True
    assert result.get("reason") == "already_in_final_approval"
    assert posted == []


def test_final_approval_skips_when_pr_not_merged(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa

    class FakeResp:
        status_code = 200
        text = "{}"

        def json(self):
            return {
                "title": "FYDA-1: Optimize website",
                "body": "Jira: FYDA-1",
                "merged": False,
            }

    monkeypatch.setattr(fa.requests, "get", lambda *a, **k: FakeResp())
    monkeypatch.setenv("GITHUB_TOKEN", "tok")

    result = fa.transition_issue_to_final_approval_for_pr(
        repo="mckort/fulfillyourdreamadventure",
        pr_number=2,
        pr_url="https://github.com/mckort/fulfillyourdreamadventure/pull/2",
        github_token="tok",
    )
    assert result.get("skipped") is True
    assert result.get("reason") == "pr_not_merged"


def test_final_approval_moves_internal_board_ticket_when_merged(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.store import get_ticket_store

    ticket_store_module._store = None
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)

    store = get_ticket_store()
    board = store.create_board("user-1", name="FYDA Board", project_key="FYDA")
    ticket = store.create_ticket(
        board["board_id"],
        title="Optimize website",
        status="In Progress (AI)",
    )
    key = ticket["key"]

    class FakeCfg:
        status_final_approval = "Final approval (manual)"

        def is_project_allowed(self, project_key: str) -> bool:
            return project_key == "FYDA"

    class FakeResp:
        status_code = 200
        text = "{}"

        def json(self):
            return {
                "title": f"{key}: Optimize website",
                "body": f"Jira: {key}",
                "head": {"ref": "feature"},
                "merged": True,
            }

    posted: list[str] = []
    monkeypatch.setattr(fa.JiraAutomationConfig, "from_env", staticmethod(lambda: FakeCfg()))
    monkeypatch.setattr(fa.requests, "get", lambda *a, **k: FakeResp())
    monkeypatch.setattr(fa, "_post_discord", lambda msg: posted.append(msg))
    monkeypatch.setenv("GITHUB_TOKEN", "tok")

    result = fa.transition_issue_to_final_approval_for_pr(
        repo="mckort/fulfillyourdreamadventure",
        pr_number=2,
        pr_url="https://github.com/mckort/fulfillyourdreamadventure/pull/2",
        github_token="tok",
    )
    updated = store.get_ticket_by_key(key)
    assert result.get("ok") is True
    assert result.get("moved_to") == "Final approval (manual)"
    assert updated is not None
    assert updated.get("status") == "Final approval (manual)"
    assert posted and "PR merged" in posted[0]
    ticket_store_module._store = None


def test_final_approval_stamps_cycle_in_one_write(monkeypatch):
    from bigas.resources.product.jira_automation import final_approval as fa
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.store import get_ticket_store

    ticket_store_module._store = None
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)

    store = get_ticket_store()
    board = store.create_board("user-1", name="FYDA Board", project_key="FYDA")
    ticket = store.create_ticket(
        board["board_id"],
        title="Optimize website",
        status="In Progress (AI)",
    )
    key = ticket["key"]
    wall = "2026-12-01T15:29:50+00:00"
    store.update_ticket(
        ticket["ticket_id"],
        pr_created_at=wall,
        pr_merged_at=wall,
        review={
            "pr_url": "https://github.com/mckort/fulfillyourdreamadventure/pull/2",
            "pr_title": "",
            "items": [],
        },
    )

    class FakeCfg:
        status_final_approval = "Final approval (manual)"

        def is_project_allowed(self, project_key: str) -> bool:
            return project_key == "FYDA"

    class FakeResp:
        status_code = 200
        text = "{}"

        def json(self):
            return {
                "title": f"{key}: Optimize website",
                "body": f"Jira: {key}",
                "head": {"ref": "feature"},
                "merged": True,
                "created_at": "2026-12-01T14:35:37Z",
                "merged_at": "2026-12-01T15:29:48Z",
            }

    from bigas.tickets.review import fetch_pr_cycle_timestamps

    fetches = []

    def _fetch(*args, **kwargs):
        fetches.append(kwargs.get("pr"))
        return fetch_pr_cycle_timestamps(*args, **kwargs)

    stamp_writes = []
    original_update = store.update_ticket

    def _update(ticket_id, **kwargs):
        if "pr_created_at" in kwargs or "pr_merged_at" in kwargs:
            stamp_writes.append(kwargs)
        return original_update(ticket_id, **kwargs)

    monkeypatch.setattr(fa.JiraAutomationConfig, "from_env", staticmethod(lambda: FakeCfg()))
    monkeypatch.setattr(fa.requests, "get", lambda *a, **k: FakeResp())
    monkeypatch.setattr(fa, "_post_discord", lambda msg: None)
    monkeypatch.setattr("bigas.tickets.review.list_pr_file_paths", lambda *a, **k: [])
    monkeypatch.setattr("bigas.tickets.review.fetch_pr_cycle_timestamps", _fetch)
    monkeypatch.setattr(store, "update_ticket", _update)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")

    result = fa.transition_issue_to_final_approval_for_pr(
        repo="mckort/fulfillyourdreamadventure",
        pr_number=2,
        pr_url="https://github.com/mckort/fulfillyourdreamadventure/pull/2",
        github_token="tok",
    )
    updated = store.get_ticket_by_key(key)
    assert result.get("ok") is True
    assert len(fetches) == 1
    assert len(stamp_writes) == 1
    assert stamp_writes[0].get("user_id") == "user-1"
    assert updated["pr_created_at"].startswith("2026-12-01T14:35:37")
    assert updated["pr_merged_at"].startswith("2026-12-01T15:29:48")
    ticket_store_module._store = None


def test_linked_issue_entries_include_relation_type():
    from bigas.resources.product.jira_automation.research import (
        _format_linked_issues,
        _linked_issue_entries,
        _linked_issue_keys,
    )

    fields = {
        "issuelinks": [
            {
                "type": {
                    "name": "Blocks",
                    "inward": "is blocked by",
                    "outward": "blocks",
                },
                "outwardIssue": {"key": "VFA-10"},
            },
            {
                "type": {
                    "name": "Relates",
                    "inward": "relates to",
                    "outward": "relates to",
                },
                "inwardIssue": {"key": "VFA-8"},
            },
        ],
        "parent": {"key": "VFA-1"},
    }
    entries = _linked_issue_entries(fields)
    assert _linked_issue_keys(fields) == ["VFA-10", "VFA-8", "VFA-1"]
    by_key = {e["key"]: e for e in entries}
    assert by_key["VFA-10"]["relation"] == "blocks"
    assert by_key["VFA-10"]["direction"] == "outward"
    assert by_key["VFA-8"]["relation"] == "relates to"
    assert by_key["VFA-8"]["direction"] == "inward"
    assert by_key["VFA-1"]["relation"] == "parent"

    class FakeJira:
        def get_issue(self, key, fields=None):
            return {
                "fields": {
                    "summary": f"Summary {key}",
                    "status": {"name": "To Do"},
                    "issuetype": {"name": "Story"},
                    "description": None,
                }
            }

    text = _format_linked_issues(
        FakeJira(),  # type: ignore[arg-type]
        [],
        entries=entries,
    )
    assert "VFA-10 [blocks →]" in text
    assert "VFA-8 [relates to ←]" in text
    assert "VFA-1 [parent ←]" in text


def test_build_implement_prompt_forbids_confirmation():
    from bigas.resources.product.jira_automation.implement import build_implement_prompt

    prompt = build_implement_prompt(
        issue_key="VFA-14",
        summary="Brand reports",
        brief="logo",
        research="research",
        plan="plan",
        comments_text="(none)",
        repo="mckort/vcfieldassistant",
        attachments_text="### bug.png (image/png)\nRed error: Card declined",
    )
    assert "Do NOT ask for confirmation" in prompt
    assert "Ticket attachments" in prompt
    assert "Card declined" in prompt
    assert "implement immediately" in prompt
    assert "Update the repository README" in prompt
    assert "Update in-app support/help content" in prompt
    assert "small mobile screen" in prompt
    assert "responsive design" in prompt
    assert "VFA-14:" in prompt
    assert "Jira: VFA-14" in prompt
    assert "simple ticket that skipped those steps" in prompt
    assert "dead/unused code created by THIS implementation" in prompt
    assert "Do not leave that dead code in the PR" in prompt
    assert "Do not do a repo-wide unused-code cleanup" in prompt
    assert "run this repository's typecheck and its test command" in prompt
    assert "An external grant is not a workspace member" in prompt
    assert "must not mark the job ready" in prompt
    assert "gpw_ci.sh" in prompt
    assert "omitted count of 0" in prompt
    assert "Required PR base is `main`" in prompt
    assert "Leave it on that base." in prompt
    assert "labeled hotfix that must target production" not in prompt
    assert "Versioned production (required)" not in prompt

    staging_prompt = build_implement_prompt(
        issue_key="VFA-14",
        summary="Brand reports",
        brief="logo",
        research="research",
        plan="plan",
        comments_text="(none)",
        repo="mckort/vcfieldassistant",
        base_branch="staging-0.18.0",
    )
    assert "Required PR base is `staging-0.18.0`" in staging_prompt
    assert "gh pr edit --base staging-0.18.0" in staging_prompt
    assert "Versioned production (required)" in staging_prompt
    assert "Prepare deploy" in staging_prompt
    assert "baseRefName" in staging_prompt
    assert "Never leave a feature PR targeting production" in staging_prompt
    assert "Do not finish while the base is wrong" in staging_prompt

    master_prompt = build_implement_prompt(
        issue_key="VFA-14",
        summary="Brand reports",
        brief="logo",
        research="research",
        plan="plan",
        comments_text="(none)",
        repo="mckort/vcfieldassistant",
        base_branch="master",
    )
    assert "Required PR base is `master`" in master_prompt
    assert "labeled hotfix that must target production" not in master_prompt

    develop_prompt = build_implement_prompt(
        issue_key="VFA-14",
        summary="Brand reports",
        brief="logo",
        research="research",
        plan="plan",
        comments_text="(none)",
        repo="mckort/vcfieldassistant",
        base_branch="develop",
    )
    assert "labeled hotfix that must target production" in develop_prompt


def test_can_launch_implement_allows_simple_ticket():
    from bigas.resources.product.jira_automation.implement import can_launch_implement

    assert can_launch_implement(
        summary="Check margins in button text",
        brief="Check margins in button text",
        research="",
        plan="",
        attachments_text="### shot.png\nGreen CTA with tight padding",
    )
    assert can_launch_implement(
        summary="Fix typo on shipping page",
        brief="Fix typo on shipping page",
        research="",
        plan="",
    )
    assert can_launch_implement(
        summary="",
        brief="",
        research="researched",
        plan="",
    )
    assert not can_launch_implement(
        summary="",
        brief="",
        research="",
        plan="",
        comments_text="(none)",
        attachments_text="(none)",
    )


def test_implement_handler_launches_simple_ticket_without_plan(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl
    from bigas.resources.product.jira_automation.implement import ImplementHandler

    launched = {}
    comments = []

    class FakeCursor:
        def __init__(self, api_key):
            pass

        def launch_implementation(self, **kwargs):
            launched.update(kwargs)
            return {
                "agent_url": "https://cursor.com/agents/bc-simple",
                "agent_id": "bc-simple",
                "run_id": "run-1",
            }

        def get_run_status(self, **kwargs):
            return {
                "status": "RUNNING",
                "done": False,
                "agent_url": "https://cursor.com/agents/bc-simple",
                "pr_url": "",
                "branch_name": "",
            }

    class FakeJira:
        def get_issue(self, key, fields=None):
            return {
                "fields": {
                    "summary": "Check margins in button text",
                    "description": "",
                    "status": {"name": "In Progress (AI)"},
                    "labels": ["marketing"],
                    "issuelinks": [],
                    "parent": None,
                    "project": {"key": "GPWW"},
                }
            }

        def list_comments(self, key, max_results=50):
            return []

        def add_comment(self, key, body):
            comments.append(body)

    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    monkeypatch.setattr(impl, "CursorCloudAgentClient", FakeCursor)
    monkeypatch.setattr(impl, "_poll_budget_seconds", lambda: 0)
    monkeypatch.setattr(impl, "_post_discord_cto", lambda *_a, **_k: None)
    monkeypatch.setattr(
        impl,
        "attachments_text_for_issue",
        lambda *_a, **_k: "### shot.png\nGreen button, tight padding",
    )

    result = ImplementHandler(jira=FakeJira(), cursor_api_key="test-key").run(
        issue_key="GPWW-10",
        repo="Green-Promo-Wear-Global/greenpromowear-website",
    )
    assert result["ok"] is True
    assert result["direct_implement"] is True
    assert result["had_plan_section"] is False
    assert result["had_research_section"] is False
    assert "simple ticket that skipped those steps" in launched["prompt_text"]
    assert "Direct implement" in comments[0]


def test_implement_handler_persists_agent_url_on_internal_ticket(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl
    from bigas.resources.product.jira_automation.implement import ImplementHandler
    from bigas.tickets import store as ticket_store_module
    from bigas.tickets.store import get_ticket_store

    ticket_store_module._store = None
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PROJECT_ID", raising=False)

    store = get_ticket_store()
    board = store.create_board("dev-user", name="VFA", project_key="VFA")
    ticket = store.create_ticket(
        board["board_id"],
        title="Check margins in button text",
        description="Green button, tight padding",
        user_id="dev-user",
    )

    class FakeCursor:
        def __init__(self, api_key):
            pass

        def launch_implementation(self, **kwargs):
            return {
                "agent_url": "https://cursor.com/agents/bc-simple",
                "agent_id": "bc-simple",
                "run_id": "run-1",
            }

        def get_run_status(self, **kwargs):
            return {
                "status": "RUNNING",
                "done": False,
                "agent_url": "https://cursor.com/agents/bc-simple",
                "pr_url": "",
                "branch_name": "",
            }

    class FakeJira:
        def get_issue(self, key, fields=None):
            return {
                "fields": {
                    "summary": ticket["title"],
                    "description": ticket["description"],
                    "status": {"name": "In Progress (AI)"},
                    "labels": [],
                    "issuelinks": [],
                    "parent": None,
                    "project": {"key": "VFA"},
                }
            }

        def list_comments(self, key, max_results=50):
            return []

        def add_comment(self, key, body):
            store.add_comment(ticket["ticket_id"], body)

    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    monkeypatch.setattr(impl, "CursorCloudAgentClient", FakeCursor)
    monkeypatch.setattr(impl, "_poll_budget_seconds", lambda: 0)
    monkeypatch.setattr(impl, "attachments_text_for_issue", lambda *_a, **_k: "")
    monkeypatch.setattr(impl, "_post_discord_cto", lambda *_a, **_k: None)

    result = ImplementHandler(jira=FakeJira(), cursor_api_key="test-key").run(
        issue_key=ticket["key"],
        repo="mckort/vcfieldassistant",
    )
    assert result["ok"] is True
    saved = store.get_ticket(ticket["ticket_id"])
    assert saved["agent_url"] == "https://cursor.com/agents/bc-simple"
    assert saved["agent_id"] == "bc-simple"
    ticket_store_module._store = None


def test_implement_handler_rejects_empty_ticket(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl
    from bigas.resources.product.jira_automation.implement import (
        ImplementHandler,
        ImplementHandlerError,
    )

    class FakeJira:
        def get_issue(self, key, fields=None):
            return {
                "fields": {
                    "summary": "",
                    "description": "",
                    "status": {"name": "In Progress (AI)"},
                    "labels": [],
                    "issuelinks": [],
                    "parent": None,
                    "project": {"key": "GPWW"},
                }
            }

        def list_comments(self, key, max_results=50):
            return []

    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    monkeypatch.setattr(impl, "CursorCloudAgentClient", lambda api_key: None)
    monkeypatch.setattr(impl, "attachments_text_for_issue", lambda *_a, **_k: "(none)")

    with pytest.raises(ImplementHandlerError, match="Nothing to implement"):
        ImplementHandler(jira=FakeJira(), cursor_api_key="test-key").run(
            issue_key="GPWW-99",
            repo="org/repo",
        )


def test_design_prompts_include_readme_impact():
    from bigas.resources.product.jira_automation.prompts import (
        WORKSTREAM_MARKETING,
        WORKSTREAM_PRODUCT,
        design_prompts_for,
    )

    _, build_product = design_prompts_for(WORKSTREAM_PRODUCT)
    product_plan = build_product(
        issue_key="VFA-1",
        summary="x",
        brief="b",
        research="r",
        linked_issues_text="(none)",
        repo_context="(none)",
    )
    assert "### Docs impact" in product_plan
    assert "### In-app help" in product_plan
    assert "### Mobile" in product_plan

    product_system, _ = design_prompts_for(WORKSTREAM_PRODUCT)
    assert "in-app support/help impact" in product_system
    assert "responsive design" in product_system
    assert "small mobile screen" in product_system

    _, build_marketing = design_prompts_for(WORKSTREAM_MARKETING)
    marketing_plan = build_marketing(
        issue_key="WAYW-1",
        summary="x",
        brief="b",
        research="r",
        linked_issues_text="(none)",
        repo_context="(none)",
    )
    assert "### Docs impact" in marketing_plan
    assert "### In-app help" not in marketing_plan
    assert "### Mobile" in marketing_plan

    marketing_system, _ = design_prompts_for(WORKSTREAM_MARKETING)
    assert "responsive design" in marketing_system
    assert "small mobile screen" in marketing_system


def test_resolve_workstream_defaults_to_product():
    from bigas.resources.product.jira_automation.prompts import (
        WORKSTREAM_MARKETING,
        WORKSTREAM_PRODUCT,
        implement_prompt_for,
        research_prompts_for,
        resolve_workstream,
    )

    assert resolve_workstream(None) == WORKSTREAM_PRODUCT
    assert resolve_workstream([]) == WORKSTREAM_PRODUCT
    assert resolve_workstream(["bug", "backend"]) == WORKSTREAM_PRODUCT
    assert resolve_workstream(["Marketing"]) == WORKSTREAM_MARKETING
    assert resolve_workstream(["seo", "marketing"]) == WORKSTREAM_MARKETING

    product_system, build_research = research_prompts_for(WORKSTREAM_PRODUCT)
    marketing_system, _ = research_prompts_for(WORKSTREAM_MARKETING)
    assert "product engineer" in product_system
    assert "marketing + web content" in marketing_system
    assert "delivery_mode" in product_system
    research_user = build_research(
        issue_key="BIG-1",
        summary="s",
        brief="b",
        linked_issues_text="(none)",
        repo_context="(none)",
        web_context="(none)",
    )
    assert "### Delivery" in research_user

    marketing_impl = implement_prompt_for(WORKSTREAM_MARKETING)(
        issue_key="WAYW-1",
        summary="SEO",
        brief="fix titles",
        research="r",
        plan="p",
        comments_text="(none)",
        repo="mckort/roadpal",
    )
    assert "marketing/website" in marketing_impl
    assert "SEO basics" in marketing_impl
    assert "Update the repository README" in marketing_impl
    assert "small mobile screen" in marketing_impl
    assert "responsive design" in marketing_impl
    assert "Do NOT ask for confirmation" in marketing_impl
    assert "dead/unused code created by THIS implementation" in marketing_impl
    assert "Do not leave that dead code in the PR" in marketing_impl
    assert "Do not do a repo-wide unused-code cleanup" in marketing_impl
    assert "run this repository's typecheck and its test command" in marketing_impl
    assert "Required PR base is `main`" in marketing_impl


def test_extract_pr_and_branch_from_cursor_payload():
    from bigas.resources.cto.autofix.cursor_client import extract_pr_and_branch

    pr, branch = extract_pr_and_branch(
        {
            "target": {
                "branchName": "cursor/vfa-14-x",
                "prUrl": "https://github.com/mckort/vcfieldassistant/pull/99",
            }
        }
    )
    assert branch == "cursor/vfa-14-x"
    assert "pull/99" in pr


def test_evaluate_implementation_outcome_finished_no_pr(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl

    monkeypatch.setattr(impl, "lookup_pr_for_branch", lambda **_k: ("", ""))
    out = impl.evaluate_implementation_outcome(
        {
            "status": "FINISHED",
            "pr_url": "",
            "branch_name": "cursor/gone",
            "agent_url": "https://cursor.com/agents/abc",
        },
        repo="mckort/vcfieldassistant",
    )
    assert out["kind"] == "finished_no_pr"
    assert "confirmation" in out["detail"].lower()


def test_evaluate_implementation_outcome_reads_pull_new_branch(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl

    monkeypatch.setattr(impl, "lookup_pr_for_branch", lambda **_k: ("", ""))
    out = impl.evaluate_implementation_outcome(
        {
            "status": "FINISHED",
            "pr_url": "",
            "branch_name": "",
            "result_text": (
                "Automated PR creation failed due to repository permissions. "
                "https://github.com/mckort/bigas/pull/new/cursor/bigas-implement-big-41-c8c5"
            ),
            "agent_url": "https://cursor.com/agents/abc",
        },
        repo="mckort/bigas",
    )
    assert out["kind"] == "finished_no_pr"
    assert out["branch_name"] == "cursor/bigas-implement-big-41-c8c5"


def test_evaluate_implementation_outcome_pr_opened(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl

    monkeypatch.setattr(impl, "lookup_pr_for_branch", lambda **_k: ("", ""))
    monkeypatch.setattr(impl, "_github_pr_title", lambda _url: "VFA-12: Add reports")
    out = impl.evaluate_implementation_outcome(
        {
            "status": "FINISHED",
            "pr_url": "https://github.com/mckort/vcfieldassistant/pull/12",
            "branch_name": "cursor/ok",
            "agent_url": "https://cursor.com/agents/abc",
        },
        repo="mckort/vcfieldassistant",
    )
    assert out["kind"] == "pr_opened"
    assert out["pr_url"].endswith("/pull/12")
    assert out["pr_title"] == "VFA-12: Add reports"


def test_branch_from_implement_status_pull_new_url():
    from bigas.resources.product.jira_automation.implement import (
        branch_from_implement_status,
    )

    branch = branch_from_implement_status(
        {
            "branch_name": "",
            "result_text": (
                "Automated PR creation failed due to repository permissions. "
                "Open manually here:\n"
                "https://github.com/mckort/bigas/pull/new/cursor/bigas-implement-big-41-c8c5"
            ),
        }
    )
    assert branch == "cursor/bigas-implement-big-41-c8c5"


def test_ensure_implement_pr_opens_when_cursor_fails(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl

    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    monkeypatch.setattr(impl, "lookup_pr_for_branch", lambda **_k: ("", ""))

    class FakeResp:
        status_code = 201
        text = '{"html_url":"https://github.com/mckort/bigas/pull/179","title":"BIG-41: Look professional"}'

        def json(self):
            return {
                "html_url": "https://github.com/mckort/bigas/pull/179",
                "title": "BIG-41: Look professional",
            }

    posted = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        posted["url"] = url
        posted["json"] = json
        posted["headers"] = headers
        return FakeResp()

    monkeypatch.setattr(impl.requests, "post", fake_post)

    out = impl.ensure_implement_pr(
        {
            "kind": "finished_no_pr",
            "pr_url": "",
            "status": "FINISHED",
            "branch_name": "cursor/bigas-implement-big-41-c8c5",
            "agent_url": "https://cursor.com/agents/bc-1",
            "detail": "Cursor agent finished without opening a PR.",
        },
        repo="mckort/bigas",
        base_branch="main",
        issue_key="BIG-41",
        summary="Look professional",
        agent_url="https://cursor.com/agents/bc-1",
    )
    assert out["kind"] == "pr_opened"
    assert out["pr_opened_by"] == "bigas"
    assert out["pr_url"].endswith("/pull/179")
    assert posted["json"]["head"] == "cursor/bigas-implement-big-41-c8c5"
    assert posted["json"]["base"] == "main"
    assert posted["json"]["draft"] is False
    assert posted["json"]["title"].startswith("BIG-41:")
    assert "Jira: BIG-41" in posted["json"]["body"]


def test_ensure_implement_pr_skips_cancelled(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl

    def boom(**_k):
        raise AssertionError("should not look up or create a PR")

    monkeypatch.setattr(impl, "lookup_pr_for_branch", boom)
    monkeypatch.setattr(impl, "open_pr_from_branch", boom)

    original = {
        "kind": "failed",
        "pr_url": "",
        "status": "CANCELLED",
        "branch_name": "cursor/gone",
        "detail": "cancelled",
    }
    out = impl.ensure_implement_pr(
        original,
        repo="mckort/bigas",
        base_branch="main",
        issue_key="BIG-41",
        summary="Look professional",
    )
    assert out["kind"] == "failed"
    assert out["pr_url"] == ""


def test_ensure_implement_pr_uses_existing_pr(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl

    monkeypatch.setattr(
        impl,
        "lookup_pr_for_branch",
        lambda **_k: ("https://github.com/mckort/bigas/pull/10", "BIG-41: existing"),
    )

    def boom(**_k):
        raise AssertionError("should not create a second PR")

    monkeypatch.setattr(impl, "open_pr_from_branch", boom)

    out = impl.ensure_implement_pr(
        {
            "kind": "finished_no_pr",
            "pr_url": "",
            "status": "FINISHED",
            "branch_name": "cursor/already",
            "detail": "no pr",
        },
        repo="mckort/bigas",
        base_branch="main",
        issue_key="BIG-41",
        summary="Look professional",
    )
    assert out["kind"] == "pr_opened"
    assert out["pr_url"].endswith("/pull/10")
    assert out.get("pr_opened_by") != "bigas"


def test_poll_budget_defaults_cap_below_cloud_run(monkeypatch):
    monkeypatch.delenv("BIGAS_JIRA_IMPLEMENT_SYNC_WAIT_SECONDS", raising=False)
    monkeypatch.delenv("BIGAS_JIRA_IMPLEMENT_MONITOR_SECONDS", raising=False)
    from bigas.resources.product.jira_automation.implement import _poll_budget_seconds

    assert _poll_budget_seconds() == 840


def test_poll_budget_honors_explicit_sync_wait(monkeypatch):
    monkeypatch.setenv("BIGAS_JIRA_IMPLEMENT_SYNC_WAIT_SECONDS", "120")
    from bigas.resources.product.jira_automation.implement import _poll_budget_seconds

    assert _poll_budget_seconds() == 120


def test_poll_budget_caps_explicit_sync_wait_below_cloud_run(monkeypatch):
    monkeypatch.setenv("BIGAS_JIRA_IMPLEMENT_SYNC_WAIT_SECONDS", "900")
    from bigas.resources.product.jira_automation.implement import _poll_budget_seconds

    assert _poll_budget_seconds() == 840


def test_implement_timeout_comments_inline(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl
    from bigas.resources.product.jira_automation.implement import ImplementHandler

    comments = []

    class FakeCursor:
        def __init__(self, api_key):
            pass

        def launch_implementation(self, **kwargs):
            return {
                "agent_url": "https://cursor.com/agents/bc-slow",
                "agent_id": "bc-slow",
                "run_id": "run-slow",
            }

        def get_run_status(self, **kwargs):
            return {
                "status": "RUNNING",
                "done": False,
                "agent_url": "https://cursor.com/agents/bc-slow",
                "pr_url": "",
                "branch_name": "",
            }

    class FakeJira:
        def get_issue(self, key, fields=None):
            return {
                "fields": {
                    "summary": "Evaluation of AI models",
                    "description": "## Brief\nBuild eval",
                    "status": {"name": "In Progress (AI)"},
                    "labels": [],
                    "issuelinks": [],
                    "parent": None,
                    "project": {"key": "BIG"},
                }
            }

        def list_comments(self, key, max_results=50):
            return []

        def add_comment(self, key, body):
            comments.append(body)

    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    monkeypatch.setattr(impl, "CursorCloudAgentClient", FakeCursor)
    monkeypatch.setattr(impl, "_poll_budget_seconds", lambda: 0)
    monkeypatch.setattr(impl, "attachments_text_for_issue", lambda *_a, **_k: "")
    monkeypatch.setattr(impl, "_post_discord_cto", lambda *_a, **_k: None)
    monkeypatch.setattr(impl, "lookup_implement_branch", lambda **_k: "")

    result = ImplementHandler(jira=FakeJira(), cursor_api_key="test-key").run(
        issue_key="BIG-57",
        repo="mckort/bigas",
    )
    assert result["ok"] is True
    assert result["outcome"] is None
    assert any("monitor timed out" in body for body in comments)


def test_lookup_implement_branch_rejects_prefix_issue_key_collision(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl

    class FakeResp:
        status_code = 200
        text = "[]"

        def json(self):
            return [
                {
                    "ref": (
                        "refs/heads/cursor/bigas-implement-gpww-40-"
                        "add-direct-store-catalog-product-modules-ea11"
                    )
                },
                {
                    "ref": (
                        "refs/heads/cursor/bigas-implement-gpww-49-"
                        "other-work-ea11"
                    )
                },
            ]

    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    monkeypatch.setattr(impl.requests, "get", lambda *a, **k: FakeResp())
    branch = impl.lookup_implement_branch(
        repo="Green-Promo-Wear-Global/greenpromowear-website",
        issue_key="GPWW-4",
    )
    assert branch == ""


def test_lookup_implement_branch_matches_issue_key(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl

    class FakeResp:
        status_code = 200
        text = "[]"

        def json(self):
            return [
                {
                    "ref": (
                        "refs/heads/cursor/bigas-implement-gpww-40-"
                        "add-direct-store-catalog-product-modules-ea11"
                    )
                }
            ]

    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    monkeypatch.setattr(impl.requests, "get", lambda *a, **k: FakeResp())
    branch = impl.lookup_implement_branch(
        repo="Green-Promo-Wear-Global/greenpromowear-website",
        issue_key="GPWW-40",
    )
    assert branch.endswith("ea11")
    assert "gpww-40" in branch


def test_implement_timeout_opens_pr_from_pushed_branch(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl
    from bigas.resources.product.jira_automation.implement import ImplementHandler

    comments = []

    class FakeCursor:
        def __init__(self, api_key):
            pass

        def launch_implementation(self, **kwargs):
            return {
                "agent_url": "https://cursor.com/agents/bc-slow",
                "agent_id": "bc-slow",
                "run_id": "run-slow",
            }

        def get_run_status(self, **kwargs):
            raise AssertionError("poll budget 0 must not call Cursor")

    class FakeJira:
        def get_issue(self, key, fields=None):
            return {
                "fields": {
                    "summary": "Add catalog modules",
                    "description": "## Brief\nAdd modules",
                    "status": {"name": "In Progress (AI)"},
                    "labels": [],
                    "issuelinks": [],
                    "parent": None,
                    "project": {"key": "GPWW"},
                }
            }

        def list_comments(self, key, max_results=50):
            return []

        def add_comment(self, key, body):
            comments.append(body)

    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    monkeypatch.setattr(impl, "CursorCloudAgentClient", FakeCursor)
    monkeypatch.setattr(impl, "_poll_budget_seconds", lambda: 60)
    monkeypatch.setattr(impl, "attachments_text_for_issue", lambda *_a, **_k: "")
    monkeypatch.setattr(impl, "_post_discord_cto", lambda *_a, **_k: None)

    def fake_poll_until_terminal(self, **_kwargs):
        return {
            "kind": "finished_no_pr",
            "pr_url": "",
            "status": "FINISHED",
            "branch_name": "cursor/bigas-implement-gpww-40-ea11",
            "agent_url": "https://cursor.com/agents/bc-slow",
        }

    monkeypatch.setattr(ImplementHandler, "_poll_until_terminal", fake_poll_until_terminal)
    monkeypatch.setattr(
        impl,
        "ensure_implement_pr_from_branch_hint",
        lambda **_k: {
            "kind": "pr_opened",
            "pr_url": "https://github.com/org/repo/pull/40",
            "pr_title": "GPWW-40: Add catalog modules",
            "pr_opened_by": "bigas",
            "branch_name": "cursor/bigas-implement-gpww-40-ea11",
            "status": "FINISHED",
            "agent_url": "https://cursor.com/agents/bc-slow",
        },
    )

    result = ImplementHandler(jira=FakeJira(), cursor_api_key="test-key").run(
        issue_key="GPWW-40",
        repo="Green-Promo-Wear-Global/greenpromowear-website",
    )
    assert result["ok"] is True
    assert result["outcome"]["pr_url"].endswith("/pull/40")
    assert any("PR: https://github.com/org/repo/pull/40" in body for body in comments)
    assert not any("monitor timed out" in body for body in comments)


def test_implement_timeout_recovery_opens_pr_from_running_branch(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl
    from bigas.resources.product.jira_automation.implement import ImplementHandler

    comments = []

    class FakeCursor:
        def __init__(self, api_key):
            pass

        def launch_implementation(self, **kwargs):
            return {
                "agent_url": "https://cursor.com/agents/bc-gpww",
                "agent_id": "bc-gpww",
                "run_id": "run-gpww",
            }

        def get_run_status(self, **kwargs):
            return {
                "status": "RUNNING",
                "done": False,
                "agent_url": "https://cursor.com/agents/bc-gpww",
                "pr_url": "",
                "branch_name": "cursor/gpww-implement-40",
                "result_text": "",
            }

    class FakeJira:
        def get_issue(self, key, fields=None):
            return {
                "fields": {
                    "summary": "Checkout fix",
                    "description": "## Brief\nFix checkout",
                    "status": {"name": "In Progress (AI)"},
                    "labels": [],
                    "issuelinks": [],
                    "parent": None,
                    "project": {"key": "GPWW"},
                }
            }

        def list_comments(self, key, max_results=50):
            return []

        def add_comment(self, key, body):
            comments.append(body)

    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    monkeypatch.setattr(impl, "CursorCloudAgentClient", FakeCursor)
    monkeypatch.setattr(impl, "_poll_budget_seconds", lambda: 0)
    monkeypatch.setattr(impl, "attachments_text_for_issue", lambda *_a, **_k: "")
    monkeypatch.setattr(impl, "_post_discord_cto", lambda *_a, **_k: None)
    monkeypatch.setattr(impl, "lookup_pr_for_branch", lambda **_k: ("", ""))

    class FakeResp:
        status_code = 201
        text = '{"html_url":"https://github.com/org/repo/pull/99","title":"GPWW-40: Checkout fix"}'

        def json(self):
            return {
                "html_url": "https://github.com/org/repo/pull/99",
                "title": "GPWW-40: Checkout fix",
            }

    monkeypatch.setattr(impl.requests, "post", lambda *a, **k: FakeResp())

    result = ImplementHandler(jira=FakeJira(), cursor_api_key="test-key").run(
        issue_key="GPWW-40",
        repo="org/repo",
    )
    assert result["ok"] is True
    assert result["outcome"]["kind"] == "pr_opened"
    assert result["outcome"]["pr_url"].endswith("/pull/99")
    assert any("Implementation agent opened a PR" in body or "Bigas opened" in body for body in comments)


def test_config_maps_implement_status(monkeypatch):
    monkeypatch.setenv("JIRA_AUTOMATION_WEBHOOK_SECRET", "abc")
    from bigas.resources.product.jira_automation.config import HANDLER_IMPLEMENT

    cfg = JiraAutomationConfig.from_env()
    assert cfg.handler_for_status("In Progress (AI)") == HANDLER_IMPLEMENT
    assert cfg.default_base_branch == "main"
    assert cfg.base_branch_for_repo("mckort/vcfieldassistant") == "main"
    assert cfg.base_branch_for_repo("mckort/fulfillyourdreamadventure") == "master"


def test_repo_base_branch_map_env_override(monkeypatch):
    monkeypatch.setenv("JIRA_AUTOMATION_WEBHOOK_SECRET", "abc")
    monkeypatch.setenv(
        "BIGAS_JIRA_REPO_BASE_BRANCH_MAP",
        "mckort/fulfillyourdreamadventure:develop,mckort/vcfieldassistant:main",
    )
    cfg = JiraAutomationConfig.from_env()
    assert cfg.base_branch_for_repo("mckort/fulfillyourdreamadventure") == "develop"
    assert cfg.base_branch_for_repo("mckort/vcfieldassistant") == "main"
    assert cfg.base_branch_for_repo("mckort/unknown-repo") == "main"


def test_verify_webhook_secret_bearer_and_plain():
    assert verify_webhook_secret("s3cret", "s3cret")
    assert verify_webhook_secret("Bearer s3cret", "s3cret")
    assert not verify_webhook_secret("wrong", "s3cret")
    assert not verify_webhook_secret("s3cret", "")


def test_parse_automation_payload_flat_and_nested():
    flat = parse_automation_payload(
        {
            "issue_key": "VFA-9",
            "to_status": "Research and describe (AI)",
            "from_status": "To Do",
        }
    )
    assert flat["issue_key"] == "VFA-9"
    assert flat["project_key"] == "VFA"
    assert flat["to_status"] == "Research and describe (AI)"

    nested = parse_automation_payload(
        {
            "issue": {
                "key": "WAYW-2",
                "fields": {"status": {"name": "Design and plan (AI)"}, "project": {"key": "WAYW"}},
            }
        }
    )
    assert nested["issue_key"] == "WAYW-2"
    assert nested["project_key"] == "WAYW"
    assert nested["to_status"] == "Design and plan (AI)"


def test_allowed_projects_default_to_board_projects(monkeypatch):
    monkeypatch.delenv("BIGAS_JIRA_AUTOMATION_ALLOWED_PROJECTS", raising=False)
    monkeypatch.delenv("JIRA_PROJECT_KEYS", raising=False)
    monkeypatch.setenv("JIRA_PROJECT_KEY", "ACME,BIG")
    assert JiraAutomationConfig.from_env().allowed_projects == ("ACME", "BIG")
    monkeypatch.setenv("BIGAS_JIRA_AUTOMATION_ALLOWED_PROJECTS", "BIG")
    assert JiraAutomationConfig.from_env().allowed_projects == ("BIG",)


def test_config_defaults(monkeypatch):
    monkeypatch.setenv("JIRA_AUTOMATION_WEBHOOK_SECRET", "abc")
    monkeypatch.delenv("BIGAS_JIRA_AUTOMATION_ALLOWED_PROJECTS", raising=False)
    monkeypatch.delenv("JIRA_PROJECT_KEYS", raising=False)
    monkeypatch.delenv("JIRA_PROJECT_KEY", raising=False)
    cfg = JiraAutomationConfig.from_env()
    assert cfg.webhook_secret == "abc"
    assert cfg.allowed_projects == (
        "VFA",
        "WAYW",
        "BIG",
        "REM",
        "GPWW",
        "GPW-PROD",
        "FYDA",
        "MYL",
        "FRI",
        "AURA",
        "POF",
    )
    assert cfg.repo_for_project("VFA") == "mckort/vcfieldassistant"
    assert cfg.repo_for_project("MYL") == "mckort/mylifesdeed"
    assert cfg.repo_for_project("FRI") == "mckort/frimaninvestments"
    assert cfg.repo_for_project("POF") == "mckort/pass-or-fund"
    assert cfg.repo_for_project("GPWW") == "Green-Promo-Wear-Global/greenpromowear-website"
    assert cfg.repo_for_project("GPW-PROD") == "Green-Promo-Wear-Global/GPW"
    assert cfg.handler_for_status("Research and describe (AI)") == HANDLER_RESEARCH
    assert cfg.daily_quota == 50


def test_quota_blocks_after_limit():
    q = DailyQuota(2)
    assert q.try_acquire()[0] is True
    assert q.try_acquire()[0] is True
    ok, used, limit = q.try_acquire()
    assert ok is False
    assert used == 2
    assert limit == 2


def test_quota_release_restores_slot():
    q = DailyQuota(1)
    assert q.try_acquire()[0] is True
    assert q.try_acquire()[0] is False
    used, limit = q.release()
    assert used == 0
    assert limit == 1
    assert q.try_acquire()[0] is True


def test_idempotency_cache():
    c = IdempotencyCache(ttl_s=60)
    assert c.already_processed("a") is False
    c.mark_processed("a")
    assert c.already_processed("a") is True


def test_idempotency_try_claim_and_clear():
    c = IdempotencyCache(ttl_s=60)
    assert c.try_claim("k") is True
    assert c.try_claim("k") is False
    c.clear("k")
    assert c.try_claim("k") is True


def test_handle_event_failure_clears_idempotency_and_quota(monkeypatch):
    jira_automation_service._IDEMPOTENCY = IdempotencyCache(ttl_s=60)
    jira_automation_service._QUOTA = DailyQuota(5)

    cfg = JiraAutomationConfig(
        webhook_secret="s",
        allowed_projects=("VFA",),
        project_repos={"VFA": "mckort/vcfieldassistant"},
        status_handlers={"research and describe (ai)": HANDLER_RESEARCH},
        status_description_approval="Description approval (manual)",
        status_design_approval="Design approval (manual)",
        status_final_approval="Final approval (manual)",
        daily_quota=5,
        default_base_branch="main",
        repo_base_branches={"mckort/vcfieldassistant": "main"},
        project_branch_map={"DEFAULT": "main"},
        discord_pm_env="DISCORD_WEBHOOK_URL_PRODUCT",
        discord_cto_env="DISCORD_WEBHOOK_URL_CTO",
    )
    jira = MagicMock()
    jira.add_comment = MagicMock()
    jira.get_issue.return_value = {
        "key": "VFA-1",
        "fields": {
            "summary": "Test issue",
            "issuetype": {"name": "Task"},
            "status": {"name": "Research and describe (AI)"},
            "project": {"key": "VFA"},
            "labels": [],
        },
    }

    class BoomHandler:
        def __init__(self, *args, **kwargs):
            pass

        def run(self, **kwargs):
            raise ResearchHandlerError("llm down")

    monkeypatch.setattr(
        jira_automation_service,
        "ResearchDescribeHandler",
        BoomHandler,
    )
    monkeypatch.setattr("bigas.tickets.config.use_internal_board", lambda: False)
    monkeypatch.setenv("DISCORD_WEBHOOK_URL_PRODUCT", "")

    svc = JiraAutomationService(config=cfg, jira=jira)
    result = svc.handle_event(
        issue_key="VFA-1",
        to_status="Research and describe (AI)",
        from_status="To Do",
        project_key="VFA",
        idempotency_key="stable-1",
    )
    assert result["ok"] is False
    # Failure must be retryable
    assert not jira_automation_service._IDEMPOTENCY.already_processed(
        f"{HANDLER_RESEARCH}:stable-1"
    )
    used, limit, _day = jira_automation_service._QUOTA.snapshot()
    assert used == 0
    assert limit == 5


def _automation_cfg(**overrides):
    values = dict(
        webhook_secret="s",
        allowed_projects=("BIG", "VFA"),
        project_repos={"BIG": "mckort/bigas", "VFA": "mckort/vcfieldassistant"},
        status_handlers={
            "research and describe (ai)": HANDLER_RESEARCH,
            "design and plan (ai)": HANDLER_DESIGN,
            "in progress (ai)": HANDLER_IMPLEMENT,
        },
        status_description_approval="Description approval (manual)",
        status_design_approval="Design approval (manual)",
        status_final_approval="Final approval (manual)",
        daily_quota=5,
        default_base_branch="main",
        repo_base_branches={"mckort/bigas": "main", "mckort/vcfieldassistant": "main"},
        project_branch_map={"DEFAULT": "main"},
        discord_pm_env="DISCORD_WEBHOOK_URL_PRODUCT",
        discord_cto_env="DISCORD_WEBHOOK_URL_CTO",
    )
    values.update(overrides)
    return JiraAutomationConfig(**values)


def test_handle_event_epic_runs_goal_engine_not_implement(monkeypatch):
    jira_automation_service._IDEMPOTENCY = IdempotencyCache(ttl_s=60)
    jira_automation_service._QUOTA = DailyQuota(5)

    jira = MagicMock()
    jira.get_issue.return_value = {
        "key": "BIG-14",
        "fields": {
            "summary": "Easy to get started",
            "issuetype": {"name": "Epic"},
            "status": {"name": "In Progress (AI)"},
            "project": {"key": "BIG"},
        },
    }
    jira.add_comment = MagicMock()

    implement_called = []

    class BoomImplement:
        def __init__(self, *args, **kwargs):
            pass

        def run(self, **kwargs):
            implement_called.append(kwargs)
            raise AssertionError("ImplementHandler must not run for Epics")

    class FakeEngine:
        def __init__(self, *args, **kwargs):
            pass

        def run(self, *, timeframe_days, epic_key, status_hint):
            assert epic_key == "BIG-14"
            assert status_hint == "In Progress (AI)"
            return {
                "ok": True,
                "results": [
                    {
                        "ok": True,
                        "epic_key": "BIG-14",
                        "phase": "in_progress",
                        "tasks_created": [{"key": "BIG-99", "summary": "Write setup wizard"}],
                    }
                ],
            }

    monkeypatch.setattr(jira_automation_service, "ImplementHandler", BoomImplement)
    monkeypatch.setattr("bigas.agents.proactive_engine.ProactiveGoalEngine", FakeEngine)
    monkeypatch.setenv("DISCORD_WEBHOOK_URL_CTO", "")
    monkeypatch.setenv("DISCORD_WEBHOOK_URL_PRODUCT", "")

    svc = JiraAutomationService(config=_automation_cfg(), jira=jira)
    result = svc.handle_event(
        issue_key="BIG-14",
        to_status="In Progress (AI)",
        from_status="Design approval (manual)",
        project_key="BIG",
        idempotency_key="epic-1",
    )
    assert result["ok"] is True
    assert result["handler"] == "goal_engine"
    assert result["phase"] == "in_progress"
    assert result["left_in_status"] == "In Progress (AI)"
    assert implement_called == []
    comment = jira.add_comment.call_args[0][1]
    assert "Goal Engine" in comment
    assert "BIG-99" in comment


def test_handle_event_task_still_uses_research_handler(monkeypatch):
    jira_automation_service._IDEMPOTENCY = IdempotencyCache(ttl_s=60)
    jira_automation_service._QUOTA = DailyQuota(5)

    jira = MagicMock()
    jira.get_issue.return_value = {
        "key": "VFA-1",
        "fields": {
            "summary": "Ship export",
            "issuetype": {"name": "Task"},
            "status": {"name": "Research and describe (AI)"},
            "project": {"key": "VFA"},
        },
    }

    class OkHandler:
        def __init__(self, *args, **kwargs):
            pass

        def run(self, **kwargs):
            return {"ok": True, "summary": "Ship export", "model": "test"}

    monkeypatch.setattr(jira_automation_service, "ResearchDescribeHandler", OkHandler)
    monkeypatch.setenv("DISCORD_WEBHOOK_URL_PRODUCT", "")

    svc = JiraAutomationService(config=_automation_cfg(), jira=jira)
    result = svc.handle_event(
        issue_key="VFA-1",
        to_status="Research and describe (AI)",
        from_status="To Do",
        project_key="VFA",
        idempotency_key="task-1",
    )
    assert result["ok"] is True
    assert result.get("handler") != "goal_engine"


def test_research_complete_mirrors_to_product_chat(monkeypatch):
    jira_automation_service._IDEMPOTENCY = IdempotencyCache(ttl_s=60)
    jira_automation_service._QUOTA = DailyQuota(5)

    jira = MagicMock()
    jira.get_issue.return_value = {
        "key": "VFA-17",
        "fields": {
            "summary": "Founder section in term sheet",
            "issuetype": {"name": "Task"},
            "status": {"name": "Research and describe (AI)"},
            "project": {"key": "VFA"},
        },
    }

    class OkHandler:
        def __init__(self, *args, **kwargs):
            pass

        def run(self, **kwargs):
            return {"ok": True, "summary": "Founder section in term sheet", "model": "test"}

    posted = []

    def fake_discord(url, message, **kwargs):
        posted.append({"message": message, "agent": kwargs.get("chat_agent_id")})
        return False

    monkeypatch.setattr(jira_automation_service, "ResearchDescribeHandler", OkHandler)
    monkeypatch.setattr(jira_automation_service, "post_to_discord", fake_discord)
    monkeypatch.setattr("bigas.tickets.config.use_internal_board", lambda: False)
    monkeypatch.setenv("DISCORD_WEBHOOK_URL_PRODUCT", "")

    svc = JiraAutomationService(config=_automation_cfg(), jira=jira)
    result = svc.handle_event(
        issue_key="VFA-17",
        to_status="Research and describe (AI)",
        from_status="To Do",
        project_key="VFA",
        idempotency_key="task-chat-1",
    )
    assert result["ok"] is True
    assert posted
    assert posted[0]["agent"] == "product"
    assert "Research complete" in posted[0]["message"]
    assert "VFA-17" in posted[0]["message"]


def test_parse_delivery_mode_label_wins_over_research():
    from bigas.resources.product.jira_automation.delivery import (
        DELIVERY_MODE_EXTERNAL,
        DELIVERY_MODE_REPO_PR,
        EXTERNAL_PUBLISH_LABEL,
        labels_with_delivery_mode,
        parse_delivery_mode,
    )

    research = "### Delivery\ndelivery_mode: repo_pr\nchannels: x\n"
    parsed = parse_delivery_mode(
        "",
        [EXTERNAL_PUBLISH_LABEL],
        research_text=research,
    )
    assert parsed["mode"] == DELIVERY_MODE_EXTERNAL
    assert parsed["source"] == "label"

    parsed_text = parse_delivery_mode("", [], research_text=research)
    assert parsed_text["mode"] == DELIVERY_MODE_REPO_PR
    assert parsed_text["channels"] == ["x"]

    external_research = (
        "### Delivery\ndelivery_mode: external_publish\nchannels: devto, hn\n"
    )
    parsed_ext = parse_delivery_mode("", [], research_text=external_research)
    assert parsed_ext["mode"] == DELIVERY_MODE_EXTERNAL
    assert parsed_ext["channels"] == ["devto", "hn"]

    assert EXTERNAL_PUBLISH_LABEL in labels_with_delivery_mode(
        ["marketing"], mode=DELIVERY_MODE_EXTERNAL
    )
    assert EXTERNAL_PUBLISH_LABEL not in labels_with_delivery_mode(
        ["marketing", EXTERNAL_PUBLISH_LABEL], mode=DELIVERY_MODE_REPO_PR
    )


def test_upsert_deliverable_preserves_other_sections():
    original = (
        f"{BRIEF_HEADING}\n"
        "Launch post\n\n"
        f"{RESEARCH_HEADING}\n"
        "### Delivery\ndelivery_mode: external_publish\n\n"
        f"{PLAN_HEADING}\n"
        "Outline here\n"
    )
    updated = upsert_deliverable_section(
        original, deliverable_markdown="### Title\nHello Dev.to\n"
    )
    assert extract_brief(updated) == "Launch post"
    assert "delivery_mode: external_publish" in extract_section(updated, RESEARCH_HEADING)
    assert "Outline here" in extract_section(updated, PLAN_HEADING)
    assert "Hello Dev.to" in extract_section(updated, DELIVERABLE_HEADING)


def test_design_prompts_external_omit_files():
    from bigas.resources.product.jira_automation.delivery import DELIVERY_MODE_EXTERNAL
    from bigas.resources.product.jira_automation.prompts import (
        WORKSTREAM_MARKETING,
        WORKSTREAM_PRODUCT,
        design_prompts_for,
    )

    system, build = design_prompts_for(
        WORKSTREAM_PRODUCT, delivery_mode=DELIVERY_MODE_EXTERNAL
    )
    assert "external publish" in system.lower() or "external publish" in system
    plan = build(
        issue_key="BIG-46",
        summary="Dev.to launch",
        brief="Post on Dev.to",
        research="delivery_mode: external_publish",
        linked_issues_text="(none)",
        repo_context="(none)",
    )
    assert "### Files likely touched" not in plan
    assert "### Channels and audience" in plan

    marketing_ext_system, _ = design_prompts_for(
        WORKSTREAM_MARKETING, delivery_mode=DELIVERY_MODE_EXTERNAL
    )
    assert "no Cursor PR" in marketing_ext_system


def test_implement_external_skips_cursor(monkeypatch):
    from bigas.resources.product.jira_automation import implement as impl
    from bigas.resources.product.jira_automation.delivery import EXTERNAL_PUBLISH_LABEL

    class FakeJira:
        def __init__(self):
            self.description = None
            self.comments = []
            self.transitions = []

        def get_issue(self, issue_key, fields=None):
            return {
                "fields": {
                    "summary": "Draft launch post",
                    "description": (
                        f"{BRIEF_HEADING}\nPost to Dev.to and HN\n\n"
                        f"{RESEARCH_HEADING}\n"
                        "### Delivery\n"
                        "delivery_mode: external_publish\n"
                        "channels: devto, hn\n\n"
                        f"{PLAN_HEADING}\n"
                        "Write a launch post\n"
                    ),
                    "labels": [EXTERNAL_PUBLISH_LABEL],
                    "project": {"key": "BIG"},
                }
            }

        def list_comments(self, issue_key, max_results=50):
            return []

        def update_description(self, issue_key, description_markdown):
            self.description = description_markdown

        def add_comment(self, issue_key, body_text):
            self.comments.append(body_text)
            return {}

        def transition_issue(self, issue_key, *, to_status_name, comment=None):
            self.transitions.append(to_status_name)
            if comment:
                self.comments.append(comment)

    jira = FakeJira()

    class FakePublishService:
        def draft_deliverable(self, **_kwargs):
            return "### Title\nBigas launch\n\nBody here."

        def create_pending_publish(self, **_kwargs):
            return {
                "publishable_channels": [],
                "manual_channels": ["devto", "hn"],
                "review_url": "",
                "draft_id": "",
            }

        def notify_discord(self, **_kwargs):
            return False

    monkeypatch.setattr(
        "bigas.resources.product.external_publish.service.ExternalPublishService",
        FakePublishService,
    )
    monkeypatch.setattr(
        "bigas.okr.kr_context.okr_context_for_issue_key",
        lambda *_a, **_k: "",
    )

    # Avoid Cursor client init requiring API key
    handler = impl.ImplementHandler.__new__(impl.ImplementHandler)
    handler._jira = jira
    handler._cursor = None
    handler._cursor_model = ""

    result = impl.ImplementHandler.run(
        handler,
        issue_key="BIG-46",
        repo="mckort/bigas",
        base_branch="main",
    )
    assert result["ok"] is True
    assert result.get("cursor_skipped") is True
    assert result.get("implement_kind") == "external_publish"
    assert result.get("moved_to") == "Final approval (manual)"
    assert jira.description is not None
    assert "Bigas launch" in jira.description
    assert DELIVERABLE_HEADING in jira.description
