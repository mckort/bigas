"""Tests for listing conflicted open PRs when a base branch advances."""
from __future__ import annotations

import os

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")

from bigas.resources.cto.autofix.heal_conflicts import list_conflicted_open_prs
from bigas.resources.cto.autofix.service import AutofixService
from bigas.resources.cto.chat_summaries import summarize_heal_base_conflicts_result


class FakeGH:
    def __init__(self, opens=None, details=None):
        self.opens = list(opens or [])
        self.details = dict(details or {})
        self.listed = []
        self.gets = []

    def list_open_pull_requests(self, owner, repo, *, base=None, **kwargs):
        self.listed.append((owner, repo, base))
        return list(self.opens)

    def get_pull_request(self, owner, repo, pr_number):
        self.gets.append(pr_number)
        if pr_number in self.details:
            return dict(self.details[pr_number])
        for row in self.opens:
            if row.get("number") == pr_number:
                return dict(row)
        return {"number": pr_number, "mergeable": True, "mergeable_state": "clean"}


def test_list_conflicted_open_prs_filters_drafts_and_clean(monkeypatch):
    gh = FakeGH(
        opens=[
            {
                "number": 10,
                "draft": False,
                "title": "Feature A",
                "html_url": "https://github.com/acme/app/pull/10",
                "mergeable": False,
                "mergeable_state": "dirty",
                "head": {"ref": "feat-a"},
            },
            {
                "number": 11,
                "draft": True,
                "title": "Draft",
                "mergeable": False,
                "mergeable_state": "dirty",
            },
            {
                "number": 12,
                "draft": False,
                "title": "Clean",
                "mergeable": True,
                "mergeable_state": "clean",
            },
            {
                "number": 13,
                "draft": False,
                "title": "Just merged sibling",
                "mergeable": False,
                "mergeable_state": "dirty",
            },
        ]
    )
    monkeypatch.setattr(
        "bigas.resources.cto.autofix.heal_conflicts.GitHubPRCommentClient",
        lambda token: gh,
    )
    result = list_conflicted_open_prs(
        repo="acme/app",
        base_branch="main",
        github_token="t",
        exclude_pr_numbers=[13],
    )
    assert gh.listed == [("acme", "app", "main")]
    assert result["conflicted_count"] == 1
    assert result["conflicted"][0]["pr_number"] == 10
    assert result["conflicted"][0]["pr_url"].endswith("/pull/10")
    reasons = {row["pr_number"]: row["reason"] for row in result["skipped"]}
    assert reasons[11] == "draft"
    assert reasons[12] == "not_conflicted"
    assert reasons[13] == "excluded"
    # List rows that already include mergeable are not refetched.
    assert gh.gets == []


def test_list_rows_without_mergeable_fetch_before_sleep(monkeypatch):
    sleeps = []
    gh = FakeGH(
        opens=[{"number": 10, "draft": False, "title": "Feature A"}],
        details={
            10: {
                "number": 10,
                "title": "Feature A",
                "html_url": "https://github.com/acme/app/pull/10",
                "mergeable": False,
                "mergeable_state": "dirty",
                "head": {"ref": "feat-a"},
            }
        },
    )
    monkeypatch.setattr(
        "bigas.resources.cto.autofix.heal_conflicts.GitHubPRCommentClient",
        lambda token: gh,
    )
    monkeypatch.setattr(
        "bigas.resources.cto.autofix.heal_conflicts.time.sleep",
        lambda seconds: sleeps.append(seconds),
    )
    result = list_conflicted_open_prs(
        repo="acme/app",
        base_branch="main",
        github_token="t",
    )
    assert gh.gets == [10]
    assert sleeps == []
    assert result["conflicted_count"] == 1
    assert result["conflicted"][0]["pr_number"] == 10


def test_summarize_heal_base_conflicts_result():
    assert "No conflicted" in summarize_heal_base_conflicts_result(
        {"repo": "acme/app", "base_branch": "main", "conflicted_count": 0}
    )
    text = summarize_heal_base_conflicts_result(
        {
            "repo": "acme/app",
            "base_branch": "staging-0.3.0",
            "conflicted_count": 1,
            "conflicted": [
                {"pr_number": 9, "pr_url": "https://github.com/acme/app/pull/9"}
            ],
        }
    )
    assert "1 conflicted" in text
    assert "staging-0.3.0" in text
    assert "pull/9" in text


def test_autofix_launches_for_merge_conflicts_without_review_comment(monkeypatch):
    launched = {}

    class FakeGH:
        def get_pull_request(self, *args, **kwargs):
            return {
                "merged": False,
                "mergeable_state": "dirty",
                "mergeable": False,
                "title": "BIG-266: Something",
                "body": "",
                "head": {"ref": "feat/x"},
                "base": {"ref": "main"},
            }

        def get_pr_head_commit_meta(self, *args, **kwargs):
            return "abc123", "feat: work", "2026-09-17T17:00:00Z"

        def list_pr_commit_messages(self, *args, **kwargs):
            return []

        def count_autofix_rounds(self, *args, **kwargs):
            return 0, 0

        def record_autofix_round(self, *args, **kwargs):
            return 1, 0

        def get_marked_comment(self, **kwargs):
            return None

    class FakeCursor:
        def __init__(self, api_key):
            pass

        def launch_pr_autofix(self, **kwargs):
            launched.update(kwargs)
            return {
                "agent_id": "bc-1",
                "agent_url": "https://cursor.com/agents/bc-1",
                "run_id": "run-1",
            }

    monkeypatch.setattr(
        "bigas.resources.cto.autofix.service.GitHubPRCommentClient",
        lambda token: FakeGH(),
    )
    monkeypatch.setattr(
        "bigas.resources.cto.autofix.service.CursorCloudAgentClient",
        FakeCursor,
    )
    monkeypatch.setattr(
        "bigas.resources.cto.autofix.service._head_ci",
        lambda *a, **k: {"failed": [], "pending": False, "unavailable": False},
    )
    result = AutofixService(cursor_api_key="c", github_token="t").run(
        repo="owner/repo", pr_number=9
    )
    assert result.get("launched") is True
    assert result.get("merge_conflict") is True
    assert "Merge conflicts" in launched["prompt_text"]
