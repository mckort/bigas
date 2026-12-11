"""Missing/invalid review inputs must not spam Discord."""

from __future__ import annotations

from unittest.mock import patch

from flask import Flask

from bigas.resources.cto.endpoints import (
    _discord_cursor_usage_suffix,
    _discord_review_posted_message,
    cto_bp,
)


def _app():
    app = Flask(__name__)
    app.register_blueprint(cto_bp)
    app.config["TESTING"] = True
    return app


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
def test_missing_repo_returns_400_without_discord(mock_discord):
    client = _app().test_client()
    res = client.post("/mcp/tools/review_and_comment_pr", json={})
    assert res.status_code == 400
    assert "repo is required" in (res.get_json() or {}).get("error", "")
    assert (res.get_json() or {}).get("summary")
    mock_discord.assert_not_called()


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
def test_invalid_repo_returns_400_without_discord(mock_discord):
    client = _app().test_client()
    res = client.post(
        "/mcp/tools/review_and_comment_pr",
        json={"repo": "not-a-pair", "pr_number": 1},
    )
    assert res.status_code == 400
    assert "owner/repo" in (res.get_json() or {}).get("error", "")
    mock_discord.assert_not_called()


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
def test_missing_pr_number_returns_400_without_discord(mock_discord):
    client = _app().test_client()
    res = client.post(
        "/mcp/tools/review_and_comment_pr",
        json={"repo": "mckort/vcfieldassistant"},
    )
    assert res.status_code == 400
    assert "pr_number" in (res.get_json() or {}).get("error", "")
    mock_discord.assert_not_called()


@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
def test_pr_url_satisfies_repo_and_number(mock_discord, monkeypatch):
    for key in ("GITHUB_TOKEN", "GH_TOKEN", "github_token"):
        monkeypatch.delenv(key, raising=False)
    client = _app().test_client()
    res = client.post(
        "/mcp/tools/review_and_comment_pr",
        json={"pr_url": "https://github.com/mckort/vcfieldassistant/pull/121"},
    )
    assert res.status_code == 400
    err = (res.get_json() or {}).get("error", "")
    assert "repo is required" not in err
    assert "pr_number" not in err
    assert "GitHub token" in err
    mock_discord.assert_not_called()


@patch("bigas.resources.cto.endpoints.AutofixService")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
def test_cursor_agent_url_satisfies_agent_id(mock_discord, mock_service):
    mock_service.return_value.poll_status.return_value = {
        "done": False,
        "ok": True,
        "status": "RUNNING",
        "agent_id": "bc-c71a88db-7821-4e44-9717-9f845ad7406b",
        "run_id": None,
        "agent_url": "https://cursor.com/agents/bc-c71a88db-7821-4e44-9717-9f845ad7406b",
    }
    client = _app().test_client()
    res = client.post(
        "/mcp/tools/autofix_followup",
        json={
            "pr_url": "https://github.com/mckort/vcfieldassistant/pull/121",
            "agent_id": "https://cursor.com/agents/bc-c71a88db-7821-4e44-9717-9f845ad7406b",
        },
    )
    assert res.status_code == 200
    body = res.get_json() or {}
    assert body.get("agent_id") == "bc-c71a88db-7821-4e44-9717-9f845ad7406b"
    assert "still running" in (body.get("summary") or "").lower()
    mock_discord.assert_not_called()


def test_post_cto_status_skips_chat_thread(monkeypatch):
    from bigas.resources.cto import endpoints as ep

    calls = []

    def fake_post(message, *, mirror_thread=True):
        calls.append({"message": message, "mirror_thread": mirror_thread})

    monkeypatch.setattr(ep, "_post_to_discord_cto", fake_post)
    ep._post_cto_status("**CTO autofix launched** (1/5)\nPR: https://github.com/acme/app/pull/1")
    assert calls == [
        {
            "message": "**CTO autofix launched** (1/5)\nPR: https://github.com/acme/app/pull/1",
            "mirror_thread": False,
        }
    ]


@patch("bigas.resources.cto.endpoints._fetch_pull_request", return_value={})
@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
def test_autofix_loop_protection_skips_chat_thread(mock_discord, _mock_pr):
    from bigas.resources.cto.endpoints import _notify_autofix_loop_protection

    _notify_autofix_loop_protection(
        repo="acme/app",
        pr_number=1,
        pr_url="https://github.com/acme/app/pull/1",
        autofix_count=5,
        max_iterations=5,
        github_token="tok",
    )
    assert mock_discord.call_args.kwargs.get("mirror_thread") is False
    assert "CTO autofix stopped" in mock_discord.call_args.args[0]


@patch("bigas.resources.cto.endpoints._final_approval_after_merge", return_value={"ok": True, "issue_key": "BIG-158"})
@patch("bigas.resources.cto.endpoints._maybe_auto_merge_pr", return_value={"merged": True, "ok": True})
@patch("bigas.resources.cto.endpoints._fetch_pull_request", return_value={"title": "BIG-158: CI"})
@patch("bigas.resources.cto.endpoints.AutofixService")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
def test_autofix_pr_moves_ticket_when_auto_merge_lands(
    _discord, mock_service, _mock_pr, mock_merge, mock_approval
):
    mock_service.return_value.run.return_value = {
        "skipped": True,
        "review_clean": True,
        "ci_settled": True,
        "reason": "review looks clean (LGTM)",
    }
    client = _app().test_client()
    res = client.post(
        "/mcp/tools/autofix_pr",
        json={
            "repo": "acme/app",
            "pr_number": 9,
            "cursor_api_key": "ck",
            "github_token": "tok",
        },
    )
    assert res.status_code == 200
    body = res.get_json() or {}
    assert (body.get("auto_merge") or {}).get("merged") is True
    assert (body.get("jira_final_approval") or {}).get("issue_key") == "BIG-158"
    mock_merge.assert_called_once()
    mock_approval.assert_called_once()
    assert mock_approval.call_args.kwargs["merged"] is True


@patch("bigas.resources.cto.endpoints._final_approval_after_merge", return_value={"skipped": True})
@patch("bigas.resources.cto.endpoints._maybe_auto_merge_pr", return_value={"merged": True, "ok": True})
@patch("bigas.resources.cto.endpoints._fetch_pull_request", return_value={"title": "BIG-158: CI"})
@patch("bigas.resources.cto.endpoints.AutofixService")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
def test_autofix_pr_does_not_merge_when_ci_is_not_settled(
    _discord, mock_service, _mock_pr, mock_merge, mock_approval
):
    mock_service.return_value.run.return_value = {
        "skipped": True,
        "review_clean": True,
        "ci_settled": False,
        "reason": "review looks clean (LGTM)",
    }
    client = _app().test_client()
    res = client.post(
        "/mcp/tools/autofix_pr",
        json={"repo": "acme/app", "pr_number": 9, "cursor_api_key": "ck"},
    )
    assert res.status_code == 200
    mock_merge.assert_not_called()
    mock_approval.assert_not_called()


@patch("bigas.resources.cto.endpoints._fetch_pull_request", return_value={"title": "Fix"})
@patch("bigas.resources.cto.endpoints.AutofixService")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
def test_autofix_launched_skips_chat_thread(mock_discord, mock_service, _mock_pr):
    mock_service.return_value.run.return_value = {
        "launched": True,
        "agent_url": "https://cursor.com/agents/bc-1",
        "agent_id": "bc-1",
        "autofix_round": 1,
        "max_iterations": 5,
    }
    client = _app().test_client()
    res = client.post(
        "/mcp/tools/autofix_pr",
        json={"repo": "acme/app", "pr_number": 1, "cursor_api_key": "ck"},
    )
    assert res.status_code == 200
    assert mock_discord.called
    assert mock_discord.call_args.kwargs.get("mirror_thread") is False
    assert "CTO autofix launched" in mock_discord.call_args.args[0]


def test_post_to_discord_cto_chunks_skips_chat_thread(monkeypatch):
    from bigas.resources.cto import endpoints as ep

    calls = []

    def fake_long(webhook_url, text, **kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(ep, "_cto_discord_webhook", lambda: "https://discord.example/cto")
    monkeypatch.setattr(ep, "post_long_to_discord", fake_long)
    ep._post_to_discord_cto_chunks("**CTO PR review done**\n### Blockers:\nNone.")
    assert calls
    assert calls[0].get("mirror_thread") is False
    assert calls[0].get("chat_agent_id") == "cto"


def test_discord_review_posted_message_puts_pr_on_first_chunk():
    msg = _discord_review_posted_message(
        done_label="**CTO PR review done**",
        pr_url="https://github.com/Green-Promo-Wear-Global/greenpromowear-website/pull/14",
        comment_url="https://github.com/Green-Promo-Wear-Global/greenpromowear-website/pull/14#issuecomment-1",
        review_body="### Blockers:\nNone.",
        cost_suffix="\nEstimated LLM cost: ~$0.1800 (gemini-pro-latest, 1 attempt)",
    )
    header, _, body = msg.partition("\n\n---\n\n")
    assert header.startswith("**CTO PR review done**")
    assert "PR: https://github.com/Green-Promo-Wear-Global/greenpromowear-website/pull/14" in header
    assert "Comment: https://github.com/Green-Promo-Wear-Global/greenpromowear-website/pull/14#issuecomment-1" in header
    assert "Estimated LLM cost:" in header
    assert body == "### Blockers:\nNone."


def test_discord_review_posted_message_without_comment_url():
    msg = _discord_review_posted_message(
        done_label="**CTO PR re-review after autofix done**",
        pr_url="https://github.com/acme/repo/pull/2",
        comment_url="",
        review_body="### Important:\nMissing CSS",
    )
    assert msg.startswith("**CTO PR re-review after autofix done**\nPR: https://github.com/acme/repo/pull/2\n")
    assert "Comment: (no URL returned from GitHub.)" in msg
    assert "### Important:\nMissing CSS" in msg


def test_discord_review_posted_message_includes_pr_title_as_link():
    msg = _discord_review_posted_message(
        done_label="**CTO PR review done**",
        pr_url="https://github.com/mckort/bigas/pull/11",
        comment_url="https://github.com/mckort/bigas/pull/11#issuecomment-1",
        review_body="Looks good.",
        pr_title="BIG-11: Implement create_jira_issue tool",
    )
    header, _, body = msg.partition("\n\n---\n\n")
    assert (
        "[BIG-11: Implement create_jira_issue tool]"
        "(https://github.com/mckort/bigas/pull/11)"
    ) in header
    assert "PR: https://github.com/mckort/bigas/pull/11" not in header
    assert body == "Looks good."


def test_cursor_usage_suffix_returns_ready_metering_without_a_thread(monkeypatch):
    def fake_fetch(**kwargs):
        assert kwargs["retries"] == 1
        assert kwargs["retry_delay_seconds"] == 0
        return {"ok": True, "discord_lines": ["Cursor usage: 10 tokens"]}

    monkeypatch.setattr(
        "bigas.resources.cto.endpoints.fetch_cursor_run_usage",
        fake_fetch,
    )

    def _unexpected_thread(*_args, **_kwargs):
        raise AssertionError("ready metering must not start a background retry")

    monkeypatch.setattr("bigas.resources.cto.endpoints.threading.Thread", _unexpected_thread)
    suffix = _discord_cursor_usage_suffix(agent_id="bc-1")
    assert suffix == "\nCursor usage: 10 tokens"


def test_cursor_usage_suffix_retries_lag_off_the_request_thread(monkeypatch):
    calls = []

    def fake_fetch(**kwargs):
        calls.append(kwargs)
        if kwargs.get("retries") == 1:
            return {"ok": True, "discord_lines": []}
        return {"ok": True, "discord_lines": ["Cursor usage: 12 tokens"]}

    posted = []
    started = {}

    class _ImmediateThread:
        def __init__(self, target, name=None, daemon=None):
            started["target"] = target
            started["name"] = name
            started["daemon"] = daemon

        def start(self):
            started["started"] = True

    monkeypatch.setattr(
        "bigas.resources.cto.endpoints.fetch_cursor_run_usage",
        fake_fetch,
    )
    monkeypatch.setattr(
        "bigas.resources.cto.endpoints.threading.Thread",
        _ImmediateThread,
    )
    monkeypatch.setattr(
        "bigas.resources.cto.endpoints._post_cto_status",
        lambda message: posted.append(message),
    )
    suffix = _discord_cursor_usage_suffix(
        agent_id="bc-1",
        run_id="run-9",
        context="PR: example",
    )
    assert suffix == ""
    assert calls == [
        {
            "agent_id": "bc-1",
            "run_id": "run-9",
            "api_key": None,
            "retries": 1,
            "retry_delay_seconds": 0,
        }
    ]
    assert started["started"] is True
    assert started["daemon"] is True
    assert started["name"] == "cursor-run-usage"
    assert posted == []
    started["target"]()
    assert calls[1]["agent_id"] == "bc-1"
    assert calls[1]["run_id"] == "run-9"
    assert "retries" not in calls[1]
    assert posted == ["PR: example\nCursor usage: 12 tokens"]


def test_cursor_usage_suffix_skips_retry_when_unconfigured(monkeypatch):
    monkeypatch.setattr(
        "bigas.resources.cto.endpoints.fetch_cursor_run_usage",
        lambda **kwargs: {"ok": False, "reason": "CURSOR_API_KEY not set"},
    )

    def _unexpected_thread(*_args, **_kwargs):
        raise AssertionError("missing API key must not retry")

    monkeypatch.setattr("bigas.resources.cto.endpoints.threading.Thread", _unexpected_thread)
    assert _discord_cursor_usage_suffix(agent_id="bc-1") == ""


@patch("bigas.resources.cto.endpoints._discord_cursor_usage_suffix", return_value="")
@patch("bigas.resources.cto.endpoints._maybe_auto_merge_pr", return_value={"skipped": True})
@patch("bigas.resources.cto.endpoints._final_approval_after_merge", return_value={"skipped": True})
@patch("bigas.resources.cto.endpoints.PRReviewService")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
@patch("bigas.resources.cto.endpoints._fetch_pull_request", return_value={"title": "Fix", "merged": False})
@patch("bigas.resources.cto.endpoints.AutofixService")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto_chunks")
def test_autofix_followup_rereviews_when_no_new_commit(
    _chunks,
    _discord,
    mock_service,
    _mock_pr,
    mock_gh,
    mock_review,
    _merge,
    _jira,
    _usage,
):
    from bigas.llm.usage import TokenUsage
    from bigas.resources.cto.pr_review.service import PRReviewResult

    svc = mock_service.return_value
    svc.poll_status.return_value = {
        "done": True,
        "ok": True,
        "status": "FINISHED",
        "agent_id": "bc-1",
        "run_id": "run-1",
        "agent_url": "https://cursor.com/agents/bc-1",
        "result_text": "Logo is still used in index.html; no commit needed.",
    }
    svc.get_pr_head_commit.return_value = ("abc123", "[bigas-autofix] keep logo")
    svc.fetch_pr_diff.return_value = "diff --git a/x b/x"
    svc.count_autofix_commits.return_value = 1
    svc.count_autofix_rounds.return_value = (1, 0)
    mock_gh.return_value.get_marked_comment.return_value = {
        "body": "### Important\n- unused logo",
        "html_url": "https://github.com/acme/app/pull/1#issuecomment-1",
    }
    mock_gh.return_value.post_or_update_pr_comment.return_value = {
        "html_url": "https://github.com/acme/app/pull/1#issuecomment-1"
    }
    mock_review.return_value.review.return_value = PRReviewResult(
        text=(
            "### Blockers\nNone.\n\n### Important\nNone.\n\n"
            "### Minor\nNone.\n\nReady to merge.\n"
        ),
        model="gemini-pro-latest",
        usage=TokenUsage(prompt_tokens=1, candidates_tokens=1, total_tokens=2),
    )

    client = _app().test_client()
    res = client.post(
        "/mcp/tools/autofix_followup",
        json={
            "repo": "acme/app",
            "pr_number": 1,
            "agent_id": "bc-1",
            "baseline_head_sha": "abc123",
            "finalize": True,
            "github_token": "tok",
            "cursor_api_key": "ck",
        },
    )
    assert res.status_code == 200
    body = res.get_json() or {}
    assert body.get("rereviewed") is True
    assert body.get("fixes_pushed") is False
    assert body.get("ready_to_merge") is True
    mock_review.return_value.review.assert_called_once()


@patch("bigas.resources.cto.endpoints._discord_cursor_usage_suffix", return_value="")
@patch("bigas.resources.cto.endpoints._maybe_auto_merge_pr", return_value={"merged": True, "ok": True})
@patch("bigas.resources.cto.endpoints._final_approval_after_merge", return_value={"skipped": True})
@patch("bigas.resources.cto.endpoints.PRReviewService")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
@patch("bigas.resources.cto.endpoints._fetch_pull_request", return_value={"title": "Fix", "merged": False})
@patch("bigas.resources.cto.endpoints.AutofixService")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto_chunks")
def test_autofix_followup_merges_when_nits_agent_pushes_nothing(
    _chunks,
    _discord,
    mock_service,
    _mock_pr,
    mock_gh,
    mock_review,
    mock_approval,
    mock_merge,
    _usage,
):
    from bigas.llm.usage import TokenUsage
    from bigas.resources.cto.pr_review.service import PRReviewResult

    svc = mock_service.return_value
    svc.poll_status.return_value = {
        "done": True,
        "ok": True,
        "status": "FINISHED",
        "agent_id": "bc-1",
        "run_id": "run-1",
        "agent_url": "https://cursor.com/agents/bc-1",
        "result_text": "The test name is not duplicated. No change.",
    }
    svc.get_pr_head_commit.return_value = ("abc123", "[bigas-autofix] [nits-only] look again")
    svc.fetch_pr_diff.return_value = "diff --git a/x b/x"
    svc.count_autofix_rounds.return_value = (2, 1)
    mock_gh.return_value.get_marked_comment.return_value = None
    mock_gh.return_value.post_or_update_pr_comment.return_value = {
        "html_url": "https://github.com/acme/app/pull/1#issuecomment-2"
    }
    mock_review.return_value.review.return_value = PRReviewResult(
        text=(
            "### Blockers\nNone.\n\n### Important\nNone.\n\n"
            "### Minor\n- Duplicate test name.\n\n"
            "The pull request is ready to merge.\n"
        ),
        model="gemini-pro-latest",
        usage=TokenUsage(prompt_tokens=1, candidates_tokens=1, total_tokens=2),
    )

    client = _app().test_client()
    res = client.post(
        "/mcp/tools/autofix_followup",
        json={
            "repo": "acme/app",
            "pr_number": 1,
            "agent_id": "bc-1",
            "baseline_head_sha": "abc123",
            "finalize": True,
            "github_token": "tok",
            "cursor_api_key": "ck",
        },
    )
    assert res.status_code == 200
    body = res.get_json() or {}
    assert body.get("fixes_pushed") is False
    assert body.get("accepted_leftover_nits") is True
    assert body.get("ready_to_merge") is True
    mock_merge.assert_called_once()
    mock_approval.assert_called_once()


@patch(
    "bigas.resources.cto.endpoints._ci_for_commit",
    return_value={"failed": [{"name": "test"}], "pending": [], "unavailable": False},
)
@patch("bigas.resources.cto.endpoints._discord_cursor_usage_suffix", return_value="")
@patch("bigas.resources.cto.endpoints._maybe_auto_merge_pr", return_value={"skipped": True})
@patch("bigas.resources.cto.endpoints._final_approval_after_merge", return_value={"skipped": True})
@patch("bigas.resources.cto.endpoints.PRReviewService")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
@patch("bigas.resources.cto.endpoints._fetch_pull_request", return_value={"title": "Fix", "merged": False})
@patch("bigas.resources.cto.endpoints.AutofixService")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto_chunks")
def test_autofix_followup_stops_at_cap_when_ci_still_fails(
    _chunks,
    mock_discord,
    mock_service,
    _mock_pr,
    mock_gh,
    mock_review,
    _jira,
    _merge,
    _usage,
    _ci,
):
    from bigas.llm.usage import TokenUsage
    from bigas.resources.cto.pr_review.service import PRReviewResult

    svc = mock_service.return_value
    svc.poll_status.return_value = {
        "done": True,
        "ok": True,
        "status": "FINISHED",
        "agent_id": "bc-1",
        "run_id": "run-1",
        "agent_url": "https://cursor.com/agents/bc-1",
        "result_text": "Fixed the test.",
    }
    svc.get_pr_head_commit.return_value = (
        "def456",
        "BIG-158: [bigas-autofix] fix the test",
    )
    svc.fetch_pr_diff.return_value = "diff --git a/x b/x"
    svc.count_autofix_rounds.return_value = (5, 0)
    mock_gh.return_value.get_marked_comment_body.return_value = None
    mock_gh.return_value.post_or_update_pr_comment.return_value = {
        "html_url": "https://github.com/acme/app/pull/1#issuecomment-3"
    }
    mock_review.return_value.review.return_value = PRReviewResult(
        text=_CLEAN_REVIEW,
        model="gemini-pro-latest",
        usage=TokenUsage(prompt_tokens=1, candidates_tokens=1, total_tokens=2),
    )

    client = _app().test_client()
    res = client.post(
        "/mcp/tools/autofix_followup",
        json={
            "repo": "acme/app",
            "pr_number": 1,
            "agent_id": "bc-1",
            "baseline_head_sha": "abc123",
            "finalize": True,
            "github_token": "tok",
            "cursor_api_key": "ck",
        },
    )
    assert res.status_code == 200
    body = res.get_json() or {}
    messages = [call.args[0] for call in mock_discord.call_args_list]
    assert body.get("ci_failed") is True
    assert body.get("ready_to_merge") is False
    assert body.get("loop_protection") is True
    assert any("CTO autofix stopped (loop protection)" in message for message in messages)
    assert not any("may launch another autofix round" in message for message in messages)


@patch(
    "bigas.resources.cto.endpoints._ci_for_commit",
    return_value={"failed": [{"name": "test"}], "pending": [], "unavailable": False},
)
@patch("bigas.resources.cto.endpoints._discord_cursor_usage_suffix", return_value="")
@patch("bigas.resources.cto.endpoints.PRReviewService")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
@patch("bigas.resources.cto.endpoints._fetch_pull_request", return_value={"title": "Fix", "merged": False})
@patch("bigas.resources.cto.endpoints.AutofixService")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto_chunks")
def test_autofix_followup_may_retry_ci_while_under_the_cap(
    _chunks,
    mock_discord,
    mock_service,
    _mock_pr,
    mock_gh,
    mock_review,
    _usage,
    _ci,
):
    from bigas.llm.usage import TokenUsage
    from bigas.resources.cto.pr_review.service import PRReviewResult

    svc = mock_service.return_value
    svc.poll_status.return_value = {
        "done": True,
        "ok": True,
        "status": "FINISHED",
        "agent_id": "bc-1",
        "run_id": "run-1",
        "agent_url": "https://cursor.com/agents/bc-1",
        "result_text": "Fixed the test.",
    }
    svc.get_pr_head_commit.return_value = (
        "def456",
        "BIG-158: [bigas-autofix] fix the test",
    )
    svc.fetch_pr_diff.return_value = "diff --git a/x b/x"
    svc.count_autofix_rounds.return_value = (1, 0)
    mock_gh.return_value.get_marked_comment_body.return_value = None
    mock_gh.return_value.post_or_update_pr_comment.return_value = {
        "html_url": "https://github.com/acme/app/pull/1#issuecomment-4"
    }
    mock_review.return_value.review.return_value = PRReviewResult(
        text=_CLEAN_REVIEW,
        model="gemini-pro-latest",
        usage=TokenUsage(prompt_tokens=1, candidates_tokens=1, total_tokens=2),
    )

    client = _app().test_client()
    res = client.post(
        "/mcp/tools/autofix_followup",
        json={
            "repo": "acme/app",
            "pr_number": 1,
            "agent_id": "bc-1",
            "baseline_head_sha": "abc123",
            "finalize": True,
            "github_token": "tok",
            "cursor_api_key": "ck",
        },
    )
    assert res.status_code == 200
    body = res.get_json() or {}
    messages = [call.args[0] for call in mock_discord.call_args_list]
    assert body.get("ci_failed") is True
    assert body.get("loop_protection") is False
    assert any("may launch another autofix round" in message for message in messages)


@patch("bigas.resources.cto.endpoints._discord_cursor_usage_suffix", return_value="")
@patch("bigas.resources.cto.endpoints.PRReviewService")
@patch("bigas.resources.cto.endpoints._fetch_pull_request", return_value={"title": "Fix", "merged": False})
@patch("bigas.resources.cto.endpoints.AutofixService")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
def test_autofix_followup_skips_rereview_when_agent_asks_confirmation(
    _discord,
    mock_service,
    _mock_pr,
    mock_review,
    _usage,
):
    svc = mock_service.return_value
    svc.poll_status.return_value = {
        "done": True,
        "ok": True,
        "status": "FINISHED",
        "agent_id": "bc-1",
        "run_id": "run-1",
        "agent_url": "https://cursor.com/agents/bc-1",
        "result_text": "Proposed changes. Shall I proceed with implementing these?",
    }
    svc.get_pr_head_commit.return_value = ("abc123", "feat: original")

    client = _app().test_client()
    res = client.post(
        "/mcp/tools/autofix_followup",
        json={
            "repo": "acme/app",
            "pr_number": 1,
            "agent_id": "bc-1",
            "baseline_head_sha": "abc123",
            "finalize": True,
            "github_token": "tok",
            "cursor_api_key": "ck",
        },
    )
    assert res.status_code == 200
    body = res.get_json() or {}
    assert body.get("rereviewed") is False
    assert body.get("fixes_pushed") is False
    assert body.get("asked_confirmation") is True
    mock_review.return_value.review.assert_not_called()


_CLEAN_REVIEW = (
    "### Blockers\nNone.\n\n### Important\nNone.\n\n### Minor\nNone.\n\nReady to merge.\n"
)


@patch("bigas.resources.cto.endpoints._discord_cursor_usage_suffix", return_value="")
@patch("bigas.resources.cto.endpoints._maybe_auto_merge_pr")
@patch("bigas.resources.cto.endpoints.PRReviewService")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
@patch(
    "bigas.resources.cto.endpoints._fetch_pull_request",
    return_value={"title": "BIG-77: Stop accidental merge", "merged": False},
)
@patch(
    "bigas.resources.cto.endpoints._resolve_pr_diff_text",
    return_value="diff --git a/x b/x\n+",
)
@patch(
    "bigas.resources.product.jira_automation.final_approval.ensure_board_ticket_for_pr",
    return_value={"skipped": True},
)
@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto_chunks")
def test_chat_review_does_not_auto_merge(
    _chunks,
    _discord,
    _ticket,
    _diff,
    _pr,
    mock_gh,
    mock_review,
    mock_merge,
    _usage,
):
    from bigas.llm.usage import TokenUsage
    from bigas.resources.cto.pr_review.service import PRReviewResult

    mock_review.return_value.review.return_value = PRReviewResult(
        text=_CLEAN_REVIEW,
        model="gemini-pro-latest",
        usage=TokenUsage(prompt_tokens=1, candidates_tokens=1, total_tokens=2),
    )
    mock_gh.return_value.post_or_update_pr_comment.return_value = {
        "html_url": "https://github.com/acme/app/pull/1#issuecomment-1"
    }
    mock_gh.return_value.count_autofix_rounds.return_value = (0, 0)

    client = _app().test_client()
    res = client.post(
        "/mcp/tools/review_and_comment_pr",
        json={"repo": "acme/app", "pr_number": 1, "github_token": "tok"},
    )
    assert res.status_code == 200
    body = res.get_json() or {}
    assert body.get("ready_to_merge") is True
    assert (body.get("auto_merge") or {}).get("reason") == "chat_review_does_not_merge"
    mock_merge.assert_not_called()


@patch("bigas.resources.cto.endpoints._discord_cursor_usage_suffix", return_value="")
@patch("bigas.resources.cto.endpoints._final_approval_after_merge", return_value={"skipped": True})
@patch(
    "bigas.resources.cto.endpoints._maybe_auto_merge_pr",
    return_value={"merged": True},
)
@patch("bigas.resources.cto.endpoints.PRReviewService")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
@patch(
    "bigas.resources.cto.endpoints._fetch_pull_request",
    return_value={"title": "BIG-77: Stop accidental merge", "merged": False},
)
@patch(
    "bigas.resources.cto.endpoints._resolve_pr_diff_text",
    return_value="diff --git a/x b/x\n+",
)
@patch(
    "bigas.resources.product.jira_automation.final_approval.ensure_board_ticket_for_pr",
    return_value={"skipped": True},
)
@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto_chunks")
def test_actions_review_may_auto_merge(
    _chunks,
    _discord,
    _ticket,
    _diff,
    _pr,
    mock_gh,
    mock_review,
    mock_merge,
    _jira,
    _usage,
):
    from bigas.llm.usage import TokenUsage
    from bigas.resources.cto.pr_review.service import PRReviewResult

    mock_review.return_value.review.return_value = PRReviewResult(
        text=_CLEAN_REVIEW,
        model="gemini-pro-latest",
        usage=TokenUsage(prompt_tokens=1, candidates_tokens=1, total_tokens=2),
    )
    mock_gh.return_value.post_or_update_pr_comment.return_value = {
        "html_url": "https://github.com/acme/app/pull/1#issuecomment-1"
    }
    mock_gh.return_value.count_autofix_rounds.return_value = (0, 0)

    client = _app().test_client()
    res = client.post(
        "/mcp/tools/review_and_comment_pr",
        json={
            "repo": "acme/app",
            "pr_number": 1,
            "github_token": "tok",
            "auto_merge": True,
        },
    )
    assert res.status_code == 200
    body = res.get_json() or {}
    assert body.get("ready_to_merge") is True
    assert (body.get("auto_merge") or {}).get("merged") is True
    mock_merge.assert_called_once()


_HEAD = "a" * 40


@patch("bigas.resources.cto.endpoints._resolve_pr_diff_text")
@patch("bigas.resources.cto.endpoints.PRReviewService")
@patch("bigas.resources.cto.endpoints.GitHubPRCommentClient")
@patch(
    "bigas.resources.cto.endpoints._fetch_pull_request",
    return_value={"title": "BIG-77: Stop accidental merge", "merged": False, "head": {"sha": _HEAD}},
)
@patch("bigas.resources.cto.endpoints._post_to_discord_cto")
@patch("bigas.resources.cto.endpoints._post_to_discord_cto_chunks")
def test_review_skips_when_head_sha_already_reviewed(
    _chunks,
    mock_discord,
    _pr,
    mock_gh,
    mock_review,
    mock_diff,
):
    mock_gh.return_value.get_marked_comment.return_value = {
        "html_url": "https://github.com/acme/app/pull/1#issuecomment-9",
        "body": (
            "### Blockers\nNone.\n\n"
            "<!-- bigas-ai-review-marker -->\n"
            f"<!-- bigas-reviewed-sha: {_HEAD} -->"
        ),
    }

    client = _app().test_client()
    res = client.post(
        "/mcp/tools/review_and_comment_pr",
        json={"repo": "acme/app", "pr_number": 1, "github_token": "tok", "diff": "x"},
    )
    assert res.status_code == 200
    body = res.get_json() or {}
    assert body.get("skipped") is True
    assert body.get("reason") == "already_reviewed"
    assert "already has a Bigas review" in (body.get("summary") or "")
    mock_review.return_value.review.assert_not_called()
    mock_diff.assert_not_called()
    mock_discord.assert_not_called()
    _chunks.assert_not_called()
