"""Tests for BIGAS_CTO_AUTO_MERGE squash-merge helper."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from bigas.resources.cto.endpoints import _ci_gate_for_pr, _maybe_auto_merge_pr
from bigas.resources.cto.pr_review.github_client import (
    GitHubMergeNotReadyError,
    GitHubPRCommentClient,
    GitHubPRCommentError,
)


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
def test_maybe_auto_merge_skipped_when_disabled(mock_discord, monkeypatch):
    monkeypatch.delenv("BIGAS_CTO_AUTO_MERGE", raising=False)
    result = _maybe_auto_merge_pr(
        repo="acme/app",
        pr_number=12,
        pr_url="https://github.com/acme/app/pull/12",
        github_token="tok",
    )
    assert result.get("skipped") is True
    mock_discord.assert_not_called()


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_skips_quietly_when_already_merged(
    mock_client_cls, mock_discord, monkeypatch
):
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    client = MagicMock()
    client.get_pull_request.return_value = {"merged": True, "node_id": "PR_x"}
    mock_client_cls.return_value = client

    result = _maybe_auto_merge_pr(
        repo="acme/app",
        pr_number=12,
        pr_url="https://github.com/acme/app/pull/12",
        github_token="tok",
    )

    assert result.get("skipped") is True
    assert result.get("reason") == "pr_already_merged"
    assert result.get("merged") is True
    client.merge_pull_request.assert_not_called()
    mock_discord.assert_not_called()


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_skips_quietly_on_405_when_merged(
    mock_client_cls, mock_discord, monkeypatch
):
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    client = MagicMock()
    # First check (pre-merge) says open; merge 405; re-check says merged.
    client.get_pull_request.side_effect = [
        {"merged": False, "node_id": "PR_x"},
        {"merged": True, "node_id": "PR_x"},
    ]
    client.merge_pull_request.side_effect = GitHubMergeNotReadyError(
        "Pull Request is not mergeable"
    )
    mock_client_cls.return_value = client

    result = _maybe_auto_merge_pr(
        repo="acme/app",
        pr_number=12,
        pr_url="https://github.com/acme/app/pull/12",
        github_token="tok",
    )

    assert result.get("skipped") is True
    assert result.get("reason") == "pr_already_merged"
    client.enable_pull_request_auto_merge.assert_not_called()
    mock_discord.assert_not_called()


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_success_posts_discord(
    mock_client_cls, mock_discord, monkeypatch
):
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    client = MagicMock()
    client.get_pull_request.return_value = {"merged": False, "node_id": "PR_x"}
    client.merge_pull_request.return_value = {
        "merged": True,
        "sha": "abc123def",
        "message": "Pull Request successfully merged",
    }
    mock_client_cls.return_value = client

    result = _maybe_auto_merge_pr(
        repo="acme/app",
        pr_number=12,
        pr_url="https://github.com/acme/app/pull/12",
        github_token="tok",
    )

    assert result.get("ok") is True
    assert result.get("merged") is True
    assert result.get("merge_method") == "squash"
    assert result.get("sha") == "abc123def"
    client.merge_pull_request.assert_called_once_with(
        owner="acme",
        repo="app",
        pr_number=12,
        merge_method="squash",
        commit_title="Merge pull request (#12)",
    )
    client.enable_pull_request_auto_merge.assert_not_called()
    client.mark_pull_request_ready_for_review.assert_not_called()
    posted = mock_discord.call_args[0][0]
    assert "PR auto-merged" in posted
    assert "squash" in posted
    assert "https://github.com/acme/app/pull/12" in posted
    assert "draft" not in posted.lower()
    assert mock_discord.call_args.kwargs.get("mirror_thread") is False


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_blocks_vfa_pr_still_on_main(
    mock_client_cls, mock_discord, monkeypatch
):
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    monkeypatch.setenv("PROJECT_BRANCH_MAPPING", "VFA:staging,DEFAULT:main")
    client = MagicMock()
    client.get_pull_request.return_value = {
        "merged": False,
        "node_id": "PR_x",
        "title": "VFA-63: Switch living analysis default",
        "base": {"ref": "main"},
        "labels": [],
    }
    mock_client_cls.return_value = client

    result = _maybe_auto_merge_pr(
        repo="mckort/vcfieldassistant",
        pr_number=205,
        pr_url="https://github.com/mckort/vcfieldassistant/pull/205",
        github_token="tok",
        issue_key="VFA-63",
    )

    assert result.get("merged") is False
    assert result.get("reason") == "versioned_staging_base_required"
    client.merge_pull_request.assert_not_called()
    posted = mock_discord.call_args[0][0]
    assert "auto-merge blocked" in posted.lower()


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_allows_vfa_release_pr_onto_main(
    mock_client_cls, mock_discord, monkeypatch
):
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    monkeypatch.setenv("PROJECT_BRANCH_MAPPING", "VFA:staging,DEFAULT:main")
    title = "Release 0.71.0: merge staging-0.71.0 into main (VFA-199, VFA-200)"
    client = MagicMock()
    client.get_pull_request.return_value = {
        "merged": False,
        "node_id": "PR_x",
        "title": title,
        "head": {"ref": "staging-0.71.0"},
        "base": {"ref": "main"},
        "labels": [],
    }
    client.merge_pull_request.return_value = {
        "merged": True,
        "sha": "abc123def",
        "message": "Pull Request successfully merged",
    }
    mock_client_cls.return_value = client

    result = _maybe_auto_merge_pr(
        repo="mckort/vcfieldassistant",
        pr_number=880,
        pr_url="https://github.com/mckort/vcfieldassistant/pull/880",
        github_token="tok",
    )

    assert result.get("ok") is True
    assert result.get("merged") is True
    client.merge_pull_request.assert_called_once_with(
        owner="mckort",
        repo="vcfieldassistant",
        pr_number=880,
        merge_method="squash",
        commit_title=f"{title} (#880)",
    )
    posted = mock_discord.call_args[0][0]
    assert "auto-merge blocked" not in posted.lower()
    assert "staging-0`" not in posted


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_includes_jira_label(
    mock_client_cls, mock_discord, monkeypatch
):
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    client = MagicMock()
    client.get_pull_request.return_value = {
        "merged": False,
        "node_id": "PR_x",
        "title": "Let chat agents use tools, then answer",
    }
    client.merge_pull_request.return_value = {
        "merged": True,
        "sha": "abc123def",
        "message": "Pull Request successfully merged",
    }
    mock_client_cls.return_value = client

    result = _maybe_auto_merge_pr(
        repo="acme/app",
        pr_number=12,
        pr_url="https://github.com/acme/app/pull/12",
        github_token="tok",
        issue_key="BIG-15",
        issue_summary="Restructure README and add Solo Founder Playbooks",
    )

    assert result.get("ok") is True
    client.merge_pull_request.assert_called_once_with(
        owner="acme",
        repo="app",
        pr_number=12,
        merge_method="squash",
        commit_title="BIG-15: Let chat agents use tools, then answer (#12)",
    )
    posted = mock_discord.call_args[0][0]
    assert "`BIG-15` — Restructure README and add Solo Founder Playbooks" in posted
    assert "Let chat agents use tools, then answer" in posted


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_extracts_jira_key_from_pr_title(
    mock_client_cls, mock_discord, monkeypatch
):
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    client = MagicMock()
    client.get_pull_request.return_value = {
        "merged": False,
        "node_id": "PR_x",
        "title": "BIG-15: Let chat agents use tools",
        "body": "",
        "head": {"ref": "feature"},
    }
    client.merge_pull_request.return_value = {
        "merged": True,
        "sha": "abc123def",
    }
    mock_client_cls.return_value = client

    result = _maybe_auto_merge_pr(
        repo="acme/app",
        pr_number=12,
        pr_url="https://github.com/acme/app/pull/12",
        github_token="tok",
    )

    assert result.get("ok") is True
    client.merge_pull_request.assert_called_once_with(
        owner="acme",
        repo="app",
        pr_number=12,
        merge_method="squash",
        commit_title="BIG-15: Let chat agents use tools (#12)",
    )
    posted = mock_discord.call_args[0][0]
    assert "`BIG-15`" in posted


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_enables_native_when_checks_block(
    mock_client_cls, mock_discord, monkeypatch
):
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    client = MagicMock()
    client.get_pull_request.return_value = {"merged": False, "node_id": "PR_x"}
    client.merge_pull_request.side_effect = GitHubMergeNotReadyError(
        "Required status check pending"
    )
    client.enable_pull_request_auto_merge.return_value = {
        "enabled": True,
        "merge_method": "squash",
        "enabled_at": "2026-08-11T07:00:00Z",
    }
    mock_client_cls.return_value = client

    result = _maybe_auto_merge_pr(
        repo="acme/app",
        pr_number=12,
        pr_url="https://github.com/acme/app/pull/12",
        github_token="tok",
    )

    assert result.get("ok") is True
    assert result.get("merged") is False
    assert result.get("auto_merge_enabled") is True
    client.enable_pull_request_auto_merge.assert_called_once_with(
        owner="acme",
        repo="app",
        pr_number=12,
        merge_method="squash",
        commit_headline="Merge pull request (#12)",
    )
    posted = mock_discord.call_args[0][0]
    assert "PR auto-merge enabled" in posted
    assert "checks" in posted.lower()


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_failure_posts_discord(
    mock_client_cls, mock_discord, monkeypatch
):
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    client = MagicMock()
    client.get_pull_request.return_value = {"merged": False, "node_id": "PR_x"}
    client.merge_pull_request.side_effect = GitHubPRCommentError("Merge conflict")
    mock_client_cls.return_value = client

    result = _maybe_auto_merge_pr(
        repo="acme/app",
        pr_number=12,
        pr_url="https://github.com/acme/app/pull/12",
        github_token="tok",
    )

    assert result.get("ok") is False
    assert result.get("merged") is False
    client.enable_pull_request_auto_merge.assert_not_called()
    posted = mock_discord.call_args[0][0]
    assert "PR auto-merge failed" in posted


@patch("bigas.resources.cto.pr_review.github_client.requests.put")
def test_merge_pull_request_squash_payload(mock_put):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = '{"merged": true, "sha": "deadbeef"}'
    mock_resp.json.return_value = {"merged": True, "sha": "deadbeef"}
    mock_put.return_value = mock_resp

    client = GitHubPRCommentClient(token="tok")
    data = client.merge_pull_request(owner="acme", repo="app", pr_number=3)

    assert data["sha"] == "deadbeef"
    mock_put.assert_called_once()
    _, kwargs = mock_put.call_args
    assert kwargs["json"]["merge_method"] == "squash"


@patch("bigas.resources.cto.pr_review.github_client.requests.put")
def test_merge_pull_request_405_is_not_ready(mock_put):
    mock_resp = MagicMock()
    mock_resp.status_code = 405
    mock_resp.text = '{"message": "Required status check pending"}'
    mock_resp.json.return_value = {"message": "Required status check pending"}
    mock_put.return_value = mock_resp

    client = GitHubPRCommentClient(token="tok")
    with pytest.raises(GitHubMergeNotReadyError, match="status check"):
        client.merge_pull_request(owner="acme", repo="app", pr_number=3)


@patch("bigas.resources.cto.pr_review.github_client.requests.put")
def test_merge_pull_request_conflict_raises(mock_put):
    mock_resp = MagicMock()
    mock_resp.status_code = 409
    mock_resp.text = '{"message": "Merge conflict"}'
    mock_resp.json.return_value = {"message": "Merge conflict"}
    mock_put.return_value = mock_resp

    client = GitHubPRCommentClient(token="tok")
    with pytest.raises(GitHubPRCommentError, match="Merge conflict"):
        client.merge_pull_request(owner="acme", repo="app", pr_number=3)


@patch("bigas.resources.cto.pr_review.github_client.requests.put")
def test_merge_pull_request_403_includes_github_message(mock_put):
    mock_resp = MagicMock()
    mock_resp.status_code = 403
    mock_resp.text = '{"message": "Resource not accessible by personal access token"}'
    mock_resp.json.return_value = {
        "message": "Resource not accessible by personal access token"
    }
    mock_put.return_value = mock_resp

    client = GitHubPRCommentClient(token="tok")
    with pytest.raises(
        GitHubPRCommentError,
        match="Resource not accessible by personal access token",
    ):
        client.merge_pull_request(owner="acme", repo="app", pr_number=3)


@patch("bigas.resources.cto.pr_review.github_client.requests.post")
@patch.object(GitHubPRCommentClient, "get_pull_request")
def test_enable_pull_request_auto_merge_graphql(mock_get_pr, mock_post):
    mock_get_pr.return_value = {"node_id": "PR_kwDOTest"}
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = '{"data":{}}'
    mock_resp.json.return_value = {
        "data": {
            "enablePullRequestAutoMerge": {
                "pullRequest": {
                    "id": "PR_kwDOTest",
                    "number": 3,
                    "autoMergeRequest": {
                        "enabledAt": "2026-08-11T07:00:00Z",
                        "mergeMethod": "SQUASH",
                    },
                }
            }
        }
    }
    mock_post.return_value = mock_resp

    client = GitHubPRCommentClient(token="tok")
    data = client.enable_pull_request_auto_merge(
        owner="acme",
        repo="app",
        pr_number=3,
        commit_headline="VFA-59: fix(deploy): use GCR mirror (#3)",
    )
    assert data["enabled"] is True
    assert data["merge_method"] == "squash"
    _, kwargs = mock_post.call_args
    assert kwargs["json"]["variables"]["mergeMethod"] == "SQUASH"
    assert (
        kwargs["json"]["variables"]["commitHeadline"]
        == "VFA-59: fix(deploy): use GCR mirror (#3)"
    )


@patch("bigas.resources.cto.pr_review.github_client.requests.post")
@patch.object(GitHubPRCommentClient, "get_pull_request")
def test_disable_pull_request_auto_merge_graphql(mock_get_pr, mock_post):
    mock_get_pr.return_value = {"node_id": "PR_kwDOTest"}
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = '{"data":{}}'
    mock_resp.json.return_value = {
        "data": {
            "disablePullRequestAutoMerge": {
                "pullRequest": {
                    "id": "PR_kwDOTest",
                    "number": 3,
                    "autoMergeRequest": None,
                }
            }
        }
    }
    mock_post.return_value = mock_resp

    client = GitHubPRCommentClient(token="tok")
    data = client.disable_pull_request_auto_merge(
        owner="acme",
        repo="app",
        pr_number=3,
    )
    assert data["disabled"] is True
    assert data["already_disabled"] is False
    _, kwargs = mock_post.call_args
    assert "disablePullRequestAutoMerge" in kwargs["json"]["query"]
    assert kwargs["json"]["variables"]["pullRequestId"] == "PR_kwDOTest"


@patch("bigas.resources.cto.pr_review.github_client.requests.post")
@patch.object(GitHubPRCommentClient, "get_pull_request")
def test_disable_pull_request_auto_merge_already_merged(mock_get_pr, mock_post):
    mock_get_pr.return_value = {"node_id": "PR_kwDOTest"}
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = '{"errors":[]}'
    mock_resp.json.return_value = {
        "errors": [{"message": "Pull request is already merged"}]
    }
    mock_post.return_value = mock_resp

    client = GitHubPRCommentClient(token="tok")
    data = client.disable_pull_request_auto_merge(
        owner="acme",
        repo="app",
        pr_number=3,
    )
    assert data["disabled"] is True
    assert data["already_disabled"] is True
    assert data["pr_number"] == 3


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_marks_draft_ready_then_merges(
    mock_client_cls, mock_discord, monkeypatch
):
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    client = MagicMock()
    client.get_pull_request.return_value = {
        "merged": False,
        "draft": True,
        "node_id": "PR_x",
    }
    client.merge_pull_request.return_value = {
        "merged": True,
        "sha": "abc123def",
        "message": "Pull Request successfully merged",
    }
    mock_client_cls.return_value = client

    result = _maybe_auto_merge_pr(
        repo="acme/app",
        pr_number=12,
        pr_url="https://github.com/acme/app/pull/12",
        github_token="tok",
    )

    assert result.get("ok") is True
    assert result.get("merged") is True
    assert result.get("draft_converted") is True
    client.mark_pull_request_ready_for_review.assert_called_once_with(
        owner="acme",
        repo="app",
        pr_number=12,
        node_id="PR_x",
    )
    client.merge_pull_request.assert_called_once()
    posted = mock_discord.call_args[0][0]
    assert "PR auto-merged" in posted
    assert "Marked draft as ready for review" in posted


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_draft_convert_failure_skips_merge(
    mock_client_cls, mock_discord, monkeypatch
):
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    client = MagicMock()
    client.get_pull_request.return_value = {
        "merged": False,
        "draft": True,
        "node_id": "PR_x",
    }
    client.mark_pull_request_ready_for_review.side_effect = GitHubPRCommentError(
        "GitHub returned 403 marking PR ready for review."
    )
    mock_client_cls.return_value = client

    result = _maybe_auto_merge_pr(
        repo="acme/app",
        pr_number=12,
        pr_url="https://github.com/acme/app/pull/12",
        github_token="tok",
    )

    assert result.get("ok") is False
    assert result.get("merged") is False
    assert result.get("draft") is True
    assert result.get("draft_converted") is False
    client.merge_pull_request.assert_not_called()
    posted = mock_discord.call_args[0][0]
    assert "PR auto-merge failed" in posted
    assert "draft" in posted.lower()


@patch("bigas.resources.cto.pr_review.github_client.requests.post")
def test_mark_pull_request_ready_for_review_posts(mock_post):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = '{"data":{}}'
    mock_resp.json.return_value = {
        "data": {
            "markPullRequestReadyForReview": {
                "pullRequest": {
                    "id": "PR_kwDOTest",
                    "isDraft": False,
                    "url": "https://github.com/acme/app/pull/3",
                }
            }
        }
    }
    mock_post.return_value = mock_resp

    client = GitHubPRCommentClient(token="tok")
    data = client.mark_pull_request_ready_for_review(
        owner="acme", repo="app", pr_number=3, node_id="PR_kwDOTest"
    )

    assert data["ok"] is True
    assert data["already_ready"] is False
    assert data["draft"] is False
    mock_post.assert_called_once()
    args, kwargs = mock_post.call_args
    assert args[0] == "https://api.github.com/graphql"
    assert kwargs["json"]["variables"]["pullRequestId"] == "PR_kwDOTest"


@patch("bigas.resources.cto.pr_review.github_client.requests.post")
@patch.object(GitHubPRCommentClient, "get_pull_request")
def test_mark_pull_request_ready_for_review_graphql_error_already_ready(
    mock_get_pr, mock_post
):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = '{"errors":[{"message":"Validation Failed"}]}'
    mock_resp.json.return_value = {
        "errors": [{"message": "Validation Failed"}],
    }
    mock_post.return_value = mock_resp
    mock_get_pr.return_value = {
        "draft": False,
        "node_id": "PR_x",
        "html_url": "https://github.com/acme/app/pull/3",
    }

    client = GitHubPRCommentClient(token="tok")
    data = client.mark_pull_request_ready_for_review(
        owner="acme", repo="app", pr_number=3, node_id="PR_x"
    )

    assert data["ok"] is True
    assert data["already_ready"] is True


@patch("bigas.resources.cto.pr_review.github_client.requests.post")
@patch.object(GitHubPRCommentClient, "get_pull_request")
def test_mark_pull_request_ready_for_review_graphql_error_still_draft_raises(
    mock_get_pr, mock_post
):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = '{"errors":[{"message":"Pull request is in draft"}]}'
    mock_resp.json.return_value = {
        "errors": [{"message": "Pull request is in draft"}],
    }
    mock_post.return_value = mock_resp
    mock_get_pr.return_value = {"draft": True, "node_id": "PR_x"}

    client = GitHubPRCommentClient(token="tok")
    with pytest.raises(GitHubPRCommentError, match="ready for review"):
        client.mark_pull_request_ready_for_review(
            owner="acme", repo="app", pr_number=3, node_id="PR_x"
        )


def test_final_approval_after_merge_skips_until_merged(monkeypatch):
    from bigas.resources.cto.endpoints import _final_approval_after_merge

    called = []

    def fake_hook(**kwargs):
        called.append(kwargs)
        return {"ok": True}

    monkeypatch.setattr(
        "bigas.resources.cto.endpoints._jira_final_approval_for_pr",
        fake_hook,
    )
    skipped = _final_approval_after_merge(
        repo="acme/app",
        pr_number=1,
        pr_url="https://github.com/acme/app/pull/1",
        github_token="tok",
        merged=False,
    )
    assert skipped.get("reason") == "pr_not_merged"
    assert called == []

    moved = _final_approval_after_merge(
        repo="acme/app",
        pr_number=1,
        pr_url="https://github.com/acme/app/pull/1",
        github_token="tok",
        merged=True,
    )
    assert moved.get("ok") is True
    assert called and called[0].get("assume_merged") is True


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_refuses_when_tests_failed(
    mock_client_cls, mock_discord, monkeypatch
):
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    client = MagicMock()
    client.get_pull_request.return_value = {
        "merged": False,
        "node_id": "PR_x",
        "title": "VFA-257: Lint",
        "head": {"sha": "abc123"},
    }
    client.list_commit_check_runs.return_value = [
        {"name": "bigas / review", "status": "in_progress"},
        {
            "name": "test",
            "status": "completed",
            "conclusion": "failure",
            "details_url": "https://github.com/acme/app/actions/runs/1",
        },
    ]
    mock_client_cls.return_value = client

    result = _maybe_auto_merge_pr(
        repo="acme/app",
        pr_number=12,
        pr_url="https://github.com/acme/app/pull/12",
        github_token="tok",
    )

    assert result.get("merged") is False
    assert result.get("reason") == "checks_failed"
    client.merge_pull_request.assert_not_called()
    client.enable_pull_request_auto_merge.assert_not_called()
    mock_discord.assert_called_once()


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_waits_when_tests_pending(
    mock_client_cls, mock_discord, monkeypatch
):
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    client = MagicMock()
    client.get_pull_request.return_value = {
        "merged": False,
        "node_id": "PR_x",
        "title": "VFA-257: Lint",
        "head": {"sha": "abc123"},
    }
    client.list_commit_check_runs.return_value = [
        {"name": "test", "status": "in_progress"},
    ]
    mock_client_cls.return_value = client

    result = _maybe_auto_merge_pr(
        repo="acme/app",
        pr_number=12,
        pr_url="https://github.com/acme/app/pull/12",
        github_token="tok",
    )

    assert result.get("merged") is False
    assert result.get("reason") == "checks_pending"
    client.merge_pull_request.assert_not_called()
    mock_discord.assert_not_called()


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_ignores_its_own_review_check(
    mock_client_cls, mock_discord, monkeypatch
):
    """This repo's review job is named `review`. Waiting on it deadlocks."""
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    client = MagicMock()
    client.get_pull_request.return_value = {
        "merged": False,
        "node_id": "PR_x",
        "title": "BIG-171: Ignore the review check",
        "head": {"sha": "abc123"},
    }
    client.list_commit_check_runs.return_value = [
        {"name": "review", "status": "in_progress"},
        {"name": "gate", "status": "completed", "conclusion": "success"},
    ]
    client.merge_pull_request.return_value = {
        "merged": True,
        "sha": "abc123",
        "message": "Pull Request successfully merged",
    }
    mock_client_cls.return_value = client

    result = _maybe_auto_merge_pr(
        repo="mckort/bigas",
        pr_number=12,
        pr_url="https://github.com/mckort/bigas/pull/12",
        github_token="tok",
    )

    assert result.get("merged") is True
    client.merge_pull_request.assert_called_once()


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
def test_maybe_auto_merge_waits_on_a_product_repo_review_check(
    mock_client_cls, mock_discord, monkeypatch
):
    """A product repo's own `review` or `gate` job is a real check."""
    monkeypatch.setenv("BIGAS_CTO_AUTO_MERGE", "true")
    client = MagicMock()
    client.get_pull_request.return_value = {
        "merged": False,
        "node_id": "PR_x",
        "title": "ACME-1: Ship",
        "head": {"sha": "abc123"},
    }
    client.list_commit_check_runs.return_value = [
        {"name": "bigas / review", "status": "completed", "conclusion": "success"},
        {"name": "review", "status": "in_progress"},
    ]
    mock_client_cls.return_value = client

    pending = _maybe_auto_merge_pr(
        repo="acme/app",
        pr_number=12,
        pr_url="https://github.com/acme/app/pull/12",
        github_token="tok",
    )
    assert pending.get("merged") is False
    assert pending.get("reason") == "checks_pending"

    client.list_commit_check_runs.return_value = [
        {"name": "gate", "status": "completed", "conclusion": "failure"},
    ]
    failed = _maybe_auto_merge_pr(
        repo="acme/app",
        pr_number=12,
        pr_url="https://github.com/acme/app/pull/12",
        github_token="tok",
    )
    assert failed.get("merged") is False
    assert failed.get("reason") == "checks_failed"
    client.merge_pull_request.assert_not_called()


def test_ci_gate_names_clean_checks_passed(monkeypatch):
    states = {
        "passed": {"failed": [], "pending": []},
        "failed": {"failed": [{"name": "test"}], "pending": []},
        "pending": {"failed": [], "pending": ["test"]},
    }

    def fake_ci(_token, _owner, _repo, _sha):
        payload = states[fake_ci.state]
        return {**payload, "unavailable": False}

    fake_ci.state = "passed"
    monkeypatch.setattr(
        "bigas.resources.cto.endpoints._ci_for_commit", fake_ci
    )
    pr = {"head": {"sha": "abc123"}}
    for expected in ("passed", "failed", "pending"):
        fake_ci.state = expected
        gate = _ci_gate_for_pr("tok", "acme", "app", pr)
        assert gate["state"] == expected
