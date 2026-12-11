from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import openai

from bigas.llm.client import LLMClient
from bigas.llm.completion import LLMCompletion, ToolCall
from bigas.llm.limits import supports_temperature, uses_max_completion_tokens
from bigas.llm.usage import TokenUsage, usage_from_mapping


class OpenAILLMClient(LLMClient):
    """
    LLMClient implementation backed by OpenAI's Chat Completions API.
    """

    def __init__(self, *, api_key: str, model: str) -> None:
        self._client = openai.OpenAI(api_key=api_key)
        self._model = model

    @property
    def model_name(self) -> str:
        return self._model

    def complete(
        self,
        messages: List[Dict[str, str]],
        *,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        **kwargs: Any,
    ) -> str:
        return self.complete_detailed(
            messages,
            max_tokens=max_tokens,
            temperature=temperature,
            **kwargs,
        ).text

    def complete_detailed(
        self,
        messages: List[Dict[str, str]],
        *,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        **kwargs: Any,
    ) -> LLMCompletion:
        create_kwargs: Dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            **kwargs,
        }
        if temperature is not None and supports_temperature(self._model):
            create_kwargs["temperature"] = temperature
        if max_tokens is not None:
            if uses_max_completion_tokens(self._model):
                # Some OpenAI SDK versions reject max_completion_tokens as a kwarg; extra_body works.
                extra = dict(create_kwargs.get("extra_body") or {})
                extra["max_completion_tokens"] = max_tokens
                create_kwargs["extra_body"] = extra
            else:
                create_kwargs["max_tokens"] = max_tokens
        completion = self._client.chat.completions.create(**create_kwargs)
        choice = completion.choices[0]
        finish = getattr(choice, "finish_reason", None)
        usage_obj = getattr(completion, "usage", None)
        usage = TokenUsage()
        if usage_obj is not None:
            if isinstance(usage_obj, dict):
                usage = usage_from_mapping(usage_obj)
            else:
                usage = usage_from_mapping(
                    {
                        "prompt_tokens": getattr(usage_obj, "prompt_tokens", None),
                        "completion_tokens": getattr(usage_obj, "completion_tokens", None),
                        "total_tokens": getattr(usage_obj, "total_tokens", None),
                    }
                )
        tool_calls = _tool_calls_from_openai_message(getattr(choice, "message", None))
        return LLMCompletion(
            text=(choice.message.content or "").strip(),
            finish_reason=str(finish) if finish is not None else None,
            usage=usage,
            tool_calls=tool_calls,
        )


def _tool_calls_from_openai_message(message: Any) -> tuple:
    raw = getattr(message, "tool_calls", None) if message is not None else None
    if not raw:
        return ()
    out = []
    for index, tc in enumerate(raw):
        fn = getattr(tc, "function", None)
        name = (getattr(fn, "name", None) or "").strip() if fn is not None else ""
        if not name:
            continue
        try:
            args = json.loads(getattr(fn, "arguments", None) or "{}")
        except json.JSONDecodeError:
            args = {}
        if not isinstance(args, dict):
            args = {}
        call_id = (getattr(tc, "id", None) or "").strip() or f"call_{index}_{name}"
        out.append(ToolCall(id=call_id, name=name, arguments=args))
    return tuple(out)
