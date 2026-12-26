"""Tool loops that turn board, review, QA, and CI pipelines into agents."""

from __future__ import annotations

from typing import Any, Dict, List

from bigas.agents.tool_loop import llm_supports_tools, run_write_loop, tool_fn
from bigas.llm.completion import LLMCompletion, ToolCall
from bigas.resources.cto.pr_review.agent import ReviewInspect, run_review_agent
from bigas.resources.cto.qa_agent.drafts import InMemoryQADraftStore
from bigas.resources.cto.qa_agent.service import QAAgentService
from bigas.resources.devops.self_healing import run_self_healing_fix
from bigas.resources.product.jira_automation.board_agent import run_research_agent
from bigas.resources.product.jira_automation.github_context import safe_repo_path


class _OneShotLLM:
    def complete(self, **_kwargs: Any) -> str:
        return "one-shot"


class _ToolLLM:
    def __init__(self, turns: List[LLMCompletion]):
        self._turns = list(turns)
        self.calls = 0

    def complete(self, **_kwargs: Any) -> str:
        self.calls += 1
        return "fallback-text"

    def complete_detailed(self, messages: Any, **_kwargs: Any) -> LLMCompletion:
        self.calls += 1
        if not self._turns:
            return LLMCompletion(text="")
        return self._turns.pop(0)


class _FakeGitHub:
    def search_code(self, repo: str, query: str) -> str:
        return f"- `app.py` ({repo} {query})"

    def read_file(self, repo: str, path: str, *, ref: str = "") -> str:
        return f"File: {path}\n\ndef hello():\n    return 1\n"

    def list_paths(self, repo: str, prefix: str = "") -> str:
        return "- app.py\n- README.md"


def test_safe_repo_path_rejects_escape():
    assert safe_repo_path("src/app.py") == "src/app.py"
    assert safe_repo_path("../secret") == ""
    assert safe_repo_path("/etc/passwd") == "etc/passwd"


def test_oneshot_llm_is_not_treated_as_tool_agent():
    assert llm_supports_tools(_OneShotLLM()) is False
    assert llm_supports_tools(_ToolLLM([])) is True


def test_write_loop_saves_artifact_from_write_tool():
    llm = _ToolLLM(
        [
            LLMCompletion(
                text="",
                tool_calls=(
                    ToolCall(id="1", name="read_file", arguments={"path": "app.py"}),
                ),
            ),
            LLMCompletion(
                text="",
                tool_calls=(
                    ToolCall(
                        id="2",
                        name="write_research",
                        arguments={"markdown": "### What's going on\nThe hello helper lives in app.py and returns 1."},
                    ),
                ),
            ),
            LLMCompletion(
                text="",
                tool_calls=(ToolCall(id="3", name="done", arguments={}),),
            ),
        ]
    )
    artifact = {"text": ""}

    def dispatch(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if name == "read_file":
            return {"ok": True, "content": "def hello(): return 1"}
        if name == "write_research":
            artifact["text"] = str(args.get("markdown") or "")
            return {"ok": True, "artifact": artifact["text"]}
        if name == "done":
            return {"ok": True, "done": True, "artifact": artifact["text"]}
        return {"ok": False}

    result = run_write_loop(
        llm,
        system="research",
        user="look at the card",
        tools=[
            tool_fn("read_file", "read", {"path": {"type": "string"}}, ["path"]),
            tool_fn("write_research", "write", {"markdown": {"type": "string"}}, ["markdown"]),
            tool_fn("done", "done"),
        ],
        dispatch=dispatch,
        write_tool="write_research",
    )
    assert "app.py" in result.artifact
    assert result.used_tools is True
    assert "read_file" in result.trace


def test_research_agent_reads_repo_then_writes():
    body = (
        "### Delivery\ndelivery_mode: repo_pr\n"
        "### What's going on\nhello lives in app.py\n"
        "### What we want\nkeep hello\n"
        "### Done when\nhello still returns 1\n"
    )
    llm = _ToolLLM(
        [
            LLMCompletion(
                text="",
                tool_calls=(ToolCall(id="1", name="read_file", arguments={"path": "app.py"}),),
            ),
            LLMCompletion(
                text="",
                tool_calls=(
                    ToolCall(id="2", name="write_research", arguments={"markdown": body}),
                ),
            ),
            LLMCompletion(text="", tool_calls=(ToolCall(id="3", name="done", arguments={}),)),
        ]
    )
    out = run_research_agent(
        llm,
        github=_FakeGitHub(),  # type: ignore[arg-type]
        repo="acme/demo",
        issue_key="BIG-1",
        summary="Keep hello",
        brief="Keep hello working",
        comments_text="(none)",
        attachments_text="(none)",
        linked_issues_text="(none)",
        system_prompt="You write research.",
        required_sections="### Delivery",
    )
    assert "app.py" in out
    assert llm.calls >= 2


def test_review_agent_requires_standard_headings():
    review = (
        "### Blockers\nNone.\n\n"
        "### Important\nNone.\n\n"
        "### Minor\nNone.\n\n"
        "ready to merge"
    )
    llm = _ToolLLM(
        [
            LLMCompletion(
                text="",
                tool_calls=(
                    ToolCall(id="1", name="read_file", arguments={"path": "app.py"}),
                ),
            ),
            LLMCompletion(
                text="",
                tool_calls=(
                    ToolCall(id="2", name="write_review", arguments={"markdown": review}),
                ),
            ),
            LLMCompletion(text="", tool_calls=(ToolCall(id="3", name="done", arguments={}),)),
        ]
    )
    inspect = ReviewInspect(
        read_file=lambda path: f"File: {path}\nprint(1)\n",
        search_code=lambda query: f"- app.py ({query})",
    )
    out = run_review_agent(
        llm,
        inspect=inspect,
        system_prompt="Review the diff.",
        user_prompt="Diff:\n+print(1)",
    )
    assert "### Blockers" in out
    assert "ready to merge" in out


def test_qa_agent_tool_loop_calls_then_evaluates(monkeypatch):
    store = InMemoryQADraftStore()
    service = QAAgentService(draft_store=store)
    service._llm = _ToolLLM(
        [
            LLMCompletion(
                text="",
                tool_calls=(
                    ToolCall(
                        id="1",
                        name="call_mcp_tool",
                        arguments={"name": "tool_a", "arguments": {}, "rationale": "changed"},
                    ),
                ),
            ),
            LLMCompletion(
                text="",
                tool_calls=(
                    ToolCall(
                        id="2",
                        name="record_evaluation",
                        arguments={
                            "tool_name": "tool_a",
                            "status": "excellent",
                            "summary": "Looks great",
                        },
                    ),
                ),
            ),
            LLMCompletion(text="", tool_calls=(ToolCall(id="3", name="done", arguments={}),)),
        ]
    )
    service._model = "test-model"

    mock_client = type("C", (), {})()
    mock_client.list_tools = lambda: [{"name": "tool_a", "description": "demo"}]
    mock_client.call_tool = lambda name, arguments: {"is_error": False, "text": "good output"}

    monkeypatch.setenv("DISCORD_WEBHOOK_URL_QA", "https://discord.test/qa")
    monkeypatch.setattr("bigas.resources.cto.qa_agent.service.MCPClient", lambda *a, **k: mock_client)
    monkeypatch.setattr("bigas.resources.cto.qa_agent.service.post_to_discord", lambda *a, **k: True)

    result = service.run(diff="diff changes tool_a", mcp_endpoint_url="https://mcp.example.test")
    assert result["summary"]["all_excellent"] is True
    assert result["results"][0]["tool_name"] == "tool_a"


def test_self_healing_tool_loop_opens_hotfix(monkeypatch):
    llm = _ToolLLM(
        [
            LLMCompletion(
                text="",
                tool_calls=(ToolCall(id="1", name="read_file", arguments={"path": "app.py"}),),
            ),
            LLMCompletion(
                text="",
                tool_calls=(
                    ToolCall(
                        id="2",
                        name="create_github_pr",
                        arguments={
                            "title": "fix(ci): tests",
                            "files_to_change": {"app.py": "print('fixed')\n"},
                        },
                    ),
                ),
            ),
        ]
    )
    monkeypatch.setattr(
        "bigas.llm.factory.get_llm_client",
        lambda **_k: (llm, "test-model"),
    )
    monkeypatch.setattr(
        "bigas.resources.devops.self_healing.fetch_github_action_logs",
        lambda **_k: {"logs": "AssertionError", "summary": "failed"},
    )
    monkeypatch.setattr(
        "bigas.resources.devops.self_healing.get_commit_diff",
        lambda **_k: {"diff": "diff --git a/app.py", "files_changed": 1},
    )
    created = {}

    def fake_pr(**kwargs):
        created.update(kwargs)
        return {"summary": "opened", "pr_number": 7, "html_url": "https://github.com/acme/demo/pull/7"}

    monkeypatch.setattr("bigas.resources.devops.self_healing.create_github_pr", fake_pr)
    monkeypatch.setattr("bigas.resources.devops.self_healing._post_discord_devops", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "bigas.resources.devops.self_healing.GitHubRepoContext.read_file",
        lambda self, repo, path, ref="": f"File: {path}\nprint('broken')\n",
    )

    result = run_self_healing_fix(
        repo="acme/demo",
        run_id=99,
        head_sha="abc123",
        head_branch="main",
        workflow_name="CI",
        html_url="https://github.com/acme/demo/actions/runs/99",
    )
    assert result["status"] == "ok"
    assert result["pr_number"] == 7
    assert created["files_to_change"]["app.py"] == "print('fixed')\n"
