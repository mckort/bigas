"""Tool-using inspect loop before a CTO PR review is written."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from bigas.agents.tool_loop import llm_supports_tools, run_write_loop, tool_fn
from bigas.llm.completion import LLMCompletion
from bigas.llm.usage import TokenUsage
from bigas.resources.product.jira_automation.github_context import GitHubRepoContext, safe_repo_path

logger = logging.getLogger(__name__)

WRITE_REVIEW = "write_review"
INSPECT_PHASES = frozenset({"initial", "post_autofix"})
_CONTINUE_PROMPT = (
    "Continue the PR review exactly where you left off. "
    "Do not repeat any prior text. Finish all remaining sections "
    "(Blockers, Important, Minor) and end cleanly."
)


@dataclass(frozen=True)
class ReviewInspect:
    read_file: Callable[[str], str]
    search_code: Callable[[str], str]


def inspect_for_pr(
    *,
    github_token: str,
    owner: str,
    repo_name: str,
    head_sha: str,
) -> Optional[ReviewInspect]:
    token = (github_token or "").strip()
    repo = f"{owner}/{repo_name}".strip("/")
    sha = (head_sha or "").strip()
    if not token or "/" not in repo:
        return None
    from bigas.resources.cto.pr_review.github_client import GitHubPRCommentClient

    client = GitHubPRCommentClient(token=token)
    searcher = GitHubRepoContext(token=token)

    def read_file(path: str) -> str:
        safe = safe_repo_path(path)
        if not safe:
            return "(invalid path)"
        if not sha:
            return searcher.read_file(repo, safe)
        try:
            text = client.get_text_file(owner, repo_name, safe, sha)
        except Exception as e:
            logger.warning("PR review read_file failed for %s: %s", safe, e)
            return f"(read failed: {e})"
        if text is None:
            return f"(file not found at PR head: {safe})"
        if len(text) > 24_000:
            text = text[:24_000] + "\n…(truncated)"
        return f"File: {safe} @ {sha[:12]}\n\n{text}"

    def search_code(query: str) -> str:
        return searcher.search_code(repo, query)

    return ReviewInspect(read_file=read_file, search_code=search_code)


def _review_tools() -> List[Dict[str, Any]]:
    return [
        tool_fn(
            "search_code",
            "Search the repository. Returns file paths to open with read_file.",
            {"query": {"type": "string"}},
            ["query"],
        ),
        tool_fn(
            "read_file",
            "Read a UTF-8 file at the pull request head.",
            {"path": {"type": "string"}},
            ["path"],
        ),
        tool_fn(
            WRITE_REVIEW,
            "Save the full review markdown, using the required Blockers / Important / Minor format.",
            {"markdown": {"type": "string"}},
            ["markdown"],
        ),
        tool_fn("done", "Finish after write_review succeeded.", {}),
    ]


def _looks_like_review(text: str) -> bool:
    body = text or ""
    return "### Blockers" in body and "### Important" in body and "### Minor" in body


@dataclass
class ReviewAgentResult:
    text: str = ""
    usage: TokenUsage = field(default_factory=TokenUsage)
    attempts: int = 0
    truncated: bool = False


class _ReviewSession:
    def __init__(self, inspect: ReviewInspect) -> None:
        self.inspect = inspect
        self.artifact = ""

    def dispatch(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if name == "search_code":
            return {"ok": True, "hits": self.inspect.search_code(str(args.get("query") or ""))}
        if name == "read_file":
            return {"ok": True, "content": self.inspect.read_file(str(args.get("path") or ""))}
        if name == WRITE_REVIEW:
            markdown = str(args.get("markdown") or "").strip()
            if not _looks_like_review(markdown):
                return {
                    "ok": False,
                    "error": "markdown must include ### Blockers, ### Important, and ### Minor",
                }
            self.artifact = markdown
            return {"ok": True, "artifact": markdown}
        if name == "done":
            if not self.artifact:
                return {"ok": False, "error": "call write_review before done"}
            return {"ok": True, "done": True, "artifact": self.artifact}
        return {"ok": False, "error": f"unknown tool {name}"}


def run_review_agent(
    llm: Any,
    *,
    inspect: ReviewInspect,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 8000,
    temperature: float = 0.1,
    thinking_budget: Optional[int] = None,
    max_continuations: int = 3,
) -> ReviewAgentResult:
    empty = ReviewAgentResult()
    if not llm_supports_tools(llm):
        return empty
    session = _ReviewSession(inspect)
    system = (
        f"{system_prompt.rstrip()}\n\n"
        "You are a review agent. The diff is in the user message. Open callers, tests, "
        f"and the rest of a changed file when the hunk is not enough. Then call {WRITE_REVIEW} "
        "with the full review and call done. Do not invent files you did not read."
    )
    user = (
        f"{user_prompt.rstrip()}\n\n"
        "Inspect with tools when a finding depends on code outside the diff, then write the review."
    )
    try:
        result = run_write_loop(
            llm,
            system=system,
            user=user,
            tools=_review_tools(),
            dispatch=session.dispatch,
            write_tool=WRITE_REVIEW,
            max_tokens=max_tokens,
            temperature=temperature,
            thinking_budget=thinking_budget,
            accept_text=_looks_like_review,
        )
    except Exception:
        logger.warning("PR review agent loop failed", exc_info=True)
        return empty
    from bigas.resources.cto.pr_review.service import _looks_incomplete

    text = (result.artifact or session.artifact or "").strip()
    usage = result.usage
    attempts = max(1, result.turns) if text or result.used_llm else 0
    truncated = bool(result.truncated or (text and _looks_incomplete(text)))
    continuations = 0
    while text and truncated and continuations < max(0, max_continuations):
        continuations += 1
        call_kwargs: Dict[str, Any] = {
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
                {"role": "assistant", "content": text},
                {"role": "user", "content": _CONTINUE_PROMPT},
            ],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if thinking_budget is not None:
            call_kwargs["thinking_budget"] = thinking_budget
        try:
            detailed = getattr(llm, "complete_detailed", None)
            if callable(detailed):
                completion = detailed(**call_kwargs)
            else:
                completion_text = llm.complete(**call_kwargs)
                completion = LLMCompletion(text=(completion_text or "").strip())
        except Exception:
            logger.warning("PR review agent continuation failed", exc_info=True)
            break
        attempts += 1
        if completion.usage.has_counts:
            usage = usage.merge(completion.usage)
        piece = (completion.text or "").strip()
        if not piece:
            break
        text = f"{text}\n{piece}".strip()
        truncated = bool(completion.truncated or _looks_incomplete(piece))
    return ReviewAgentResult(
        text=text,
        usage=usage,
        attempts=attempts,
        truncated=truncated,
    )
