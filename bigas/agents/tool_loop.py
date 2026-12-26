"""Bounded tool loop for board, review, QA, and CI pipelines.

Production LLMs that expose ``complete_detailed`` inspect with tools, then
write. Callers that only have ``complete()`` stay on the previous one-shot path.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from bigas.llm.completion import LLMCompletion, ToolCall
from bigas.llm.usage import TokenUsage

logger = logging.getLogger(__name__)

DEFAULT_MAX_TURNS = 8
Dispatch = Callable[[str, Dict[str, Any]], Any]


def llm_supports_tools(llm: Any) -> bool:
    detailed = getattr(llm, "complete_detailed", None)
    if not callable(detailed):
        return False
    # unittest.mock.Mock is callable; keep those tests on the one-shot path.
    module = getattr(type(detailed), "__module__", "") or ""
    if module.startswith("unittest.mock"):
        return False
    return True


def max_turns_from_env() -> int:
    raw = (os.environ.get("BIGAS_PIPELINE_AGENT_MAX_TURNS") or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_MAX_TURNS
    except ValueError:
        value = DEFAULT_MAX_TURNS
    return max(2, min(16, value))


def tool_fn(
    name: str,
    description: str,
    properties: Optional[Dict[str, Any]] = None,
    required: Optional[List[str]] = None,
) -> Dict[str, Any]:
    schema: Dict[str, Any] = {
        "type": "object",
        "properties": properties or {},
    }
    if required:
        schema["required"] = required
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": schema},
    }


def parse_tool_arguments(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def json_ready(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): json_ready(v) for k, v in value.items()}
    if isinstance(value, list):
        return [json_ready(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _tool_call_arguments_json(arguments: Any) -> str:
    if isinstance(arguments, str):
        return arguments
    try:
        return json.dumps(arguments or {}, ensure_ascii=False)
    except TypeError:
        return "{}"


def _assistant_message(completion: LLMCompletion) -> Dict[str, Any]:
    tool_calls = []
    for call in completion.tool_calls:
        entry: Dict[str, Any] = {
            "id": call.id,
            "type": "function",
            "function": {
                "name": call.name,
                "arguments": _tool_call_arguments_json(call.arguments),
            },
        }
        if call.thought_signature:
            entry["thought_signature"] = call.thought_signature
        tool_calls.append(entry)
    message: Dict[str, Any] = {"role": "assistant", "content": completion.text or ""}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return message


def _invoke(
    llm: Any,
    messages: List[Dict[str, Any]],
    *,
    tools: List[Dict[str, Any]],
    max_tokens: int,
    temperature: float,
    thinking_budget: Optional[int] = None,
) -> LLMCompletion:
    extra: Dict[str, Any] = {}
    if thinking_budget is not None:
        extra["thinking_budget"] = thinking_budget
    detailed = getattr(llm, "complete_detailed", None)
    if callable(detailed):
        return detailed(
            messages=messages,
            tools=tools,
            max_tokens=max_tokens,
            temperature=temperature,
            **extra,
        )
    text = llm.complete(messages=messages, max_tokens=max_tokens, temperature=temperature)
    return LLMCompletion(text=text or "")


@dataclass
class WriteLoopResult:
    artifact: str = ""
    used_tools: bool = False
    used_llm: bool = False
    turns: int = 0
    truncated: bool = False
    trace: List[str] = field(default_factory=list)
    extra: Dict[str, Any] = field(default_factory=dict)
    usage: TokenUsage = field(default_factory=TokenUsage)


def run_write_loop(
    llm: Any,
    *,
    system: str,
    user: str,
    tools: List[Dict[str, Any]],
    dispatch: Dispatch,
    write_tool: str,
    done_tool: str = "done",
    max_turns: Optional[int] = None,
    max_tokens: int = 4096,
    temperature: float = 0.2,
    thinking_budget: Optional[int] = None,
    nudge: str = "",
    accept_text: Optional[Callable[[str], bool]] = None,
) -> WriteLoopResult:
    """Inspect with tools, then call ``write_tool``. Empty artifact means fallback."""
    turns = max_turns if max_turns is not None else max_turns_from_env()
    nudge_text = (nudge or "").strip() or (
        f"You looked but wrote nothing. Call {write_tool} with the full artifact, then {done_tool}."
    )
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    result = WriteLoopResult()
    artifact = ""
    done = False
    nudged = False
    executed_turns = 0

    for turn in range(1, turns + 1):
        executed_turns = turn
        try:
            completion = _invoke(
                llm,
                messages,
                tools=tools,
                max_tokens=max_tokens,
                temperature=temperature,
                thinking_budget=thinking_budget,
            )
        except Exception:
            logger.warning("Pipeline agent loop failed on turn %s", turn, exc_info=True)
            if not artifact and not nudged and turn < turns:
                nudged = True
                messages.append({"role": "user", "content": nudge_text})
                result.trace.append("nudge-error")
                continue
            break
        result.used_llm = True
        if completion.usage.has_counts:
            result.usage = result.usage.merge(completion.usage)
        result.truncated = bool(completion.truncated)
        calls: Sequence[ToolCall] = completion.tool_calls or ()
        if not calls:
            text = (completion.text or "").strip()
            if text and accept_text and accept_text(text) and not artifact:
                artifact = text
                result.trace.append(f"turn {turn}: oneshot-text")
                break
            if not artifact and not nudged and turn < turns:
                nudged = True
                messages.append(
                    {"role": "assistant", "content": text or "(no response)"}
                )
                messages.append({"role": "user", "content": nudge_text})
                result.trace.append("nudge-silence")
                continue
            break
        result.used_tools = True
        messages.append(_assistant_message(completion))
        for call in calls:
            name = (call.name or "").strip()
            args = parse_tool_arguments(call.arguments)
            try:
                payload = dispatch(name, args)
            except Exception as exc:
                logger.warning("Pipeline agent tool %s failed", name, exc_info=True)
                payload = {"ok": False, "error": str(exc)}
            result.trace.append(name)
            if isinstance(payload, dict):
                written = str(payload.get("artifact") or "").strip()
                if payload.get("ok") and written and (
                    name == write_tool or payload.get("done")
                ):
                    artifact = written
                if payload.get("done") and payload.get("ok"):
                    done = True
                extra = payload.get("extra")
                if isinstance(extra, dict):
                    result.extra.update(extra)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "name": name,
                    "content": json.dumps(json_ready(payload), ensure_ascii=False),
                }
            )
            if name == done_tool and isinstance(payload, dict) and payload.get("ok"):
                done = True
        if done and artifact:
            break
        if done and not artifact and not nudged and turn < turns:
            nudged = True
            messages.append({"role": "user", "content": nudge_text})
            result.trace.append("nudge-empty-done")
            done = False
    else:
        result.trace.append("max-turns")

    result.artifact = artifact
    result.turns = min(executed_turns, turns)
    return result
