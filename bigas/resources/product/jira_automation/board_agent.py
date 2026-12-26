"""Tool-using research and design agents for board AI columns."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from bigas.agents.tool_loop import llm_supports_tools, run_write_loop, tool_fn
from bigas.resources.product.jira_automation.github_context import GitHubRepoContext
from bigas.resources.product.jira_automation.web_research import fetch_web_snippets

logger = logging.getLogger(__name__)

WRITE_RESEARCH = "write_research"
WRITE_PLAN = "write_plan"

_INSPECT_TOOLS = [
    tool_fn(
        "search_code",
        "Search the mapped GitHub repo. Returns file paths to open with read_file.",
        {"query": {"type": "string"}},
        ["query"],
    ),
    tool_fn(
        "read_file",
        "Read a UTF-8 file from the mapped GitHub repo.",
        {"path": {"type": "string"}},
        ["path"],
    ),
    tool_fn(
        "list_paths",
        "List top-level paths, or children of a directory prefix.",
        {"prefix": {"type": "string", "description": "Directory path, or empty for repo root."}},
    ),
    tool_fn(
        "web_search",
        "Public web snippets for a short query. Use when the card needs outside context.",
        {"query": {"type": "string"}},
        ["query"],
    ),
    tool_fn("done", "Finish after the write tool succeeded.", {}),
]


def _research_tools() -> List[Dict[str, Any]]:
    return [
        *_INSPECT_TOOLS,
        tool_fn(
            WRITE_RESEARCH,
            "Save the full AI Research markdown body. Call after inspecting the card and repo.",
            {"markdown": {"type": "string"}},
            ["markdown"],
        ),
    ]


def _design_tools(*, repo_ok: bool) -> List[Dict[str, Any]]:
    tools = [
        tool_fn(
            WRITE_PLAN,
            "Save the full AI Plan markdown body. Call after inspecting the card and repo.",
            {"markdown": {"type": "string"}},
            ["markdown"],
        ),
        tool_fn("done", "Finish after the write tool succeeded.", {}),
    ]
    if repo_ok:
        tools = [*_INSPECT_TOOLS, *tools]
    return tools


def _card_user_block(
    *,
    issue_key: str,
    summary: str,
    brief: str,
    comments_text: str,
    attachments_text: str,
    linked_issues_text: str,
    extra: str = "",
) -> str:
    extra_block = f"\n\n{extra.strip()}\n" if extra.strip() else ""
    return f"""Issue: {issue_key}
Summary: {summary}

## Human Brief
{brief or "(empty)"}

## Human follow-up comments
{comments_text or "(none)"}

## Ticket attachments (screenshots are already interpreted)
{attachments_text or "(none)"}

## Linked issues (with relation type)
{linked_issues_text or "(none)"}
{extra_block}"""


def _looks_like_markdown_artifact(text: str) -> bool:
    body = (text or "").strip()
    if len(body) < 80:
        return False
    return "### " in body or "## " in body


class _BoardSession:
    def __init__(
        self,
        *,
        github: GitHubRepoContext,
        repo: str,
        write_tool: str,
        repo_ok: bool,
    ) -> None:
        self.github = github
        self.repo = repo
        self.write_tool = write_tool
        self.repo_ok = repo_ok
        self.artifact = ""

    def dispatch(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if name == "search_code":
            if not self.repo_ok:
                return {"ok": False, "error": "repo inspection is off for this card"}
            return {"ok": True, "hits": self.github.search_code(self.repo, str(args.get("query") or ""))}
        if name == "read_file":
            if not self.repo_ok:
                return {"ok": False, "error": "repo inspection is off for this card"}
            return {"ok": True, "content": self.github.read_file(self.repo, str(args.get("path") or ""))}
        if name == "list_paths":
            if not self.repo_ok:
                return {"ok": False, "error": "repo inspection is off for this card"}
            return {
                "ok": True,
                "paths": self.github.list_paths(self.repo, str(args.get("prefix") or "")),
            }
        if name == "web_search":
            query = str(args.get("query") or "").strip()
            snippets = fetch_web_snippets(query) if query else ""
            return {"ok": True, "snippets": snippets or "(no snippets)"}
        if name == self.write_tool:
            markdown = str(args.get("markdown") or "").strip()
            if len(markdown) < 40:
                return {"ok": False, "error": "markdown is too short"}
            self.artifact = markdown
            return {"ok": True, "artifact": markdown}
        if name == "done":
            if not self.artifact:
                return {"ok": False, "error": f"call {self.write_tool} before done"}
            return {"ok": True, "done": True, "artifact": self.artifact}
        return {"ok": False, "error": f"unknown tool {name}"}


def run_research_agent(
    llm: Any,
    *,
    github: GitHubRepoContext,
    repo: str,
    issue_key: str,
    summary: str,
    brief: str,
    comments_text: str,
    attachments_text: str,
    linked_issues_text: str,
    system_prompt: str,
    required_sections: str,
) -> str:
    """Return research markdown from a tool loop, or empty to fall back."""
    if not llm_supports_tools(llm):
        return ""
    repo_ok = bool((repo or "").strip() and "/" in (repo or ""))
    session = _BoardSession(
        github=github,
        repo=repo,
        write_tool=WRITE_RESEARCH,
        repo_ok=repo_ok,
    )
    system = (
        f"{system_prompt.rstrip()}\n\n"
        "You are a research agent. Inspect the card, search and open the files you need, "
        f"then call {WRITE_RESEARCH} with the full research body and call done. "
        "Do not invent files you did not read. If evidence is weak, say so."
    )
    user = (
        _card_user_block(
            issue_key=issue_key,
            summary=summary,
            brief=brief,
            comments_text=comments_text,
            attachments_text=attachments_text,
            linked_issues_text=linked_issues_text,
        )
        + "\nInspect with tools, then write the research body with these sections:\n"
        + required_sections
    )
    try:
        result = run_write_loop(
            llm,
            system=system,
            user=user,
            tools=_research_tools(),
            dispatch=session.dispatch,
            write_tool=WRITE_RESEARCH,
            accept_text=_looks_like_markdown_artifact,
        )
    except Exception:
        logger.warning("Research agent loop failed for %s", issue_key, exc_info=True)
        return ""
    return (result.artifact or session.artifact or "").strip()


def run_design_agent(
    llm: Any,
    *,
    github: GitHubRepoContext,
    repo: str,
    issue_key: str,
    summary: str,
    brief: str,
    research: str,
    comments_text: str,
    attachments_text: str,
    linked_issues_text: str,
    system_prompt: str,
    okr_context: str = "",
    repo_ok: bool = True,
) -> str:
    """Return plan markdown from a tool loop, or empty to fall back."""
    if not llm_supports_tools(llm):
        return ""
    inspect_repo = bool(repo_ok and (repo or "").strip() and "/" in (repo or ""))
    session = _BoardSession(
        github=github,
        repo=repo,
        write_tool=WRITE_PLAN,
        repo_ok=inspect_repo,
    )
    system = (
        f"{system_prompt.rstrip()}\n\n"
        "You are a design agent. Inspect the approved research, search and open the files "
        f"you need, then call {WRITE_PLAN} with the full plan body and call done. "
        "Do not invent files you did not read."
    )
    extra = f"## AI Research (approved context)\n{research or '(empty)'}"
    if (okr_context or "").strip():
        extra += f"\n\n## OKR context\n{okr_context.strip()}"
    user = (
        _card_user_block(
            issue_key=issue_key,
            summary=summary,
            brief=brief,
            comments_text=comments_text,
            attachments_text=attachments_text,
            linked_issues_text=linked_issues_text,
            extra=extra,
        )
        + "\nInspect with tools, then write the implementation plan."
    )
    try:
        result = run_write_loop(
            llm,
            system=system,
            user=user,
            tools=_design_tools(repo_ok=inspect_repo),
            dispatch=session.dispatch,
            write_tool=WRITE_PLAN,
            accept_text=_looks_like_markdown_artifact,
        )
    except Exception:
        logger.warning("Design agent loop failed for %s", issue_key, exc_info=True)
        return ""
    return (result.artifact or session.artifact or "").strip()
