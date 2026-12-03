"""Wrap an LLM client to emit ``llm_usage`` structured logs on every call."""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, List, Optional

from bigas.llm.client import LLMClient
from bigas.llm.completion import LLMCompletion
from bigas.llm.usage import TokenUsage, usage_from_mapping, usage_log_payload

logger = logging.getLogger(__name__)


def _default_usage_extra(*, feature: str, model: str) -> Dict[str, Any]:
    import os

    name = (model or "").lower()
    if "flash" in name:
        tier = "helper"
    elif "pro" in name:
        tier = "judgment"
    else:
        tier = None
    extra: Dict[str, Any] = {
        "app": "bigas",
        "gcp_project": (
            (os.environ.get("GOOGLE_CLOUD_PROJECT") or "").strip()
            or (os.environ.get("GOOGLE_PROJECT_ID") or "").strip()
            or None
        ),
    }
    if tier:
        extra["model_tier"] = tier
    return extra


class LoggingLLMClient(LLMClient):
    """
    Delegates to an inner LLMClient and logs list-price usage after each call.

    ``complete()`` goes through ``complete_detailed()`` so chat and other
    call sites that only use ``complete()`` are covered. Logging never raises.
    """

    def __init__(self, inner: Any, *, feature: str, model: str) -> None:
        self._inner = inner
        self._feature = feature
        self._model = model

    @property
    def model_name(self) -> str:
        return getattr(self._inner, "model_name", None) or self._model

    @property
    def _client(self) -> Any:
        # Chief-of-staff GPT tool-calling reads llm._client directly.
        if not hasattr(self._inner, "_client"):
            raise AttributeError("_client")
        return self._inner._client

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
        started = time.perf_counter()
        result = self._inner.complete_detailed(
            messages,
            max_tokens=max_tokens,
            temperature=temperature,
            **kwargs,
        )
        duration_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
        self._log_usage(getattr(result, "usage", None), duration_ms=duration_ms)
        return result

    def complete_multimodal(
        self,
        parts: List[Any],
        *,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        **kwargs: Any,
    ) -> LLMCompletion:
        """Delegate multimodal vision calls and emit ``llm_usage`` when counts exist."""
        multimodal = getattr(self._inner, "complete_multimodal", None)
        if not callable(multimodal):
            raise AttributeError("complete_multimodal")
        started = time.perf_counter()
        result = multimodal(
            parts,
            max_tokens=max_tokens,
            temperature=temperature,
            **kwargs,
        )
        duration_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
        self._log_usage(getattr(result, "usage", None), duration_ms=duration_ms)
        return result

    def record_openai_response(self, response: Any) -> None:
        """Log usage from an OpenAI Chat Completions response (tool-calling loop)."""
        usage_obj = getattr(response, "usage", None)
        if usage_obj is None:
            return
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
        self._log_usage(usage)

    def _log_usage(
        self,
        usage: Optional[TokenUsage],
        *,
        duration_ms: Optional[int] = None,
    ) -> None:
        if usage is None or not usage.has_counts:
            return
        try:
            from bigas.gateway import request_cost
            from bigas.llm.usage import estimate_cost_usd

            extra = _default_usage_extra(feature=self._feature, model=self._model)
            agent_id = request_cost.current_gateway_agent_id()
            if agent_id:
                extra["gateway_agent_id"] = agent_id
            if duration_ms is not None and duration_ms > 0:
                extra["duration_ms"] = int(duration_ms)
            payload = usage_log_payload(
                feature=self._feature,
                model=self._model,
                usage=usage,
                **extra,
            )
            est = payload.get("est_cost_usd")
            if est is None:
                est = estimate_cost_usd(self._model, usage)
            if agent_id and est is not None:
                request_cost.add_bigas_cost_usd(float(est))
            logger.info(
                json.dumps(
                    payload,
                    ensure_ascii=True,
                    sort_keys=True,
                )
            )
        except Exception:
            logger.warning("Failed to emit llm_usage log", exc_info=True)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)
