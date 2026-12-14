from __future__ import annotations

import logging
import os
from typing import Optional, Tuple

from bigas.llm.anthropic_client import AnthropicLLMClient
from bigas.llm.client import LLMClient
from bigas.llm.logging_client import LoggingLLMClient
from bigas.llm.openai_client import OpenAILLMClient
from bigas.llm.gemini_client import GeminiLLMClient

logger = logging.getLogger(__name__)

DEFAULT_LLM_MODEL = "gemini-3.1-pro-preview"

FEATURE_ENV_MAP = {
    "cto_pr_review": "BIGAS_CTO_PR_REVIEW_MODEL",
    "progress_updates": "BIGAS_PROGRESS_UPDATES_MODEL",
    "release_notes": "BIGAS_RELEASE_NOTES_MODEL",
    "marketing": "BIGAS_MARKETING_LLM_MODEL",
    "duplicate_recommendation": "BIGAS_DUPLICATE_RECOMMENDATION_MODEL",
    "jira_research": "BIGAS_JIRA_RESEARCH_MODEL",
    "jira_design": "BIGAS_JIRA_DESIGN_MODEL",
    "x_posts": "BIGAS_X_POSTS_MODEL",
    "qa_agent": "BIGAS_QA_AGENT_MODEL",
    "chat": "BIGAS_CHAT_MODEL",
    "proactive_goals": "BIGAS_PROACTIVE_GOALS_MODEL",
    "ticket_attachments": "BIGAS_TICKET_ATTACHMENTS_MODEL",
    "cfo_ai_usage": "BIGAS_CFO_AI_USAGE_MODEL",
    "okr_research": "BIGAS_OKR_RESEARCH_MODEL",
    "okr_plan": "BIGAS_OKR_PLAN_MODEL",
    "okr_pulse": "BIGAS_OKR_PULSE_MODEL",
    "okr_ai_estimate": "BIGAS_OKR_AI_ESTIMATE_MODEL",
    "okr_evaluate": "BIGAS_OKR_EVALUATE_MODEL",
    "model_eval_judge": "MODEL_EVAL_JUDGE_MODEL",
    "model_eval": "MODEL_EVAL_MODEL",
}

# Per-feature defaults when the feature env and LLM_MODEL are unset.
FEATURE_DEFAULT_MODELS = {
    "okr_evaluate": "gemini-4-carbon",
}


def _env_model(key: Optional[str]) -> Optional[str]:
    if not key:
        return None
    val = (os.environ.get(key) or "").strip()
    return val or None


def _resolve_model_name(*, feature: str, explicit_model: Optional[str] = None) -> str:
    explicit = (explicit_model or "").strip()
    if explicit:
        return explicit
    feature_env = FEATURE_ENV_MAP.get(feature)
    feature_default = (FEATURE_DEFAULT_MODELS.get(feature) or "").strip() or None
    return (
        _env_model(feature_env)
        or _env_model("LLM_MODEL")
        or feature_default
        or DEFAULT_LLM_MODEL
    )


def resolve_marketing_model(caller_model: Optional[str] = None) -> str:
    """Model name for ad portfolio summaries and related marketing LLM calls."""
    return _resolve_model_name(feature="marketing", explicit_model=caller_model)


def _infer_provider_from_model(model: str) -> str:
    lower = model.lower()
    if lower.startswith("gpt-") or "gpt" in lower:
        return "openai"
    if lower.startswith("gemini-") or "gemini" in lower:
        return "gemini"
    if lower.startswith("claude") or "claude" in lower:
        return "anthropic"
    raise ValueError(
        f"Unsupported model prefix: {model!r}. "
        "Expected 'gpt-*' (OpenAI), 'gemini-*' (Gemini), or 'claude-*' (Anthropic)."
    )


def get_llm_client(
    *,
    feature: str,
    explicit_model: Optional[str] = None,
    openai_api_key: Optional[str] = None,
    gemini_api_key: Optional[str] = None,
    anthropic_api_key: Optional[str] = None,
) -> Tuple[LLMClient, str]:
    """
    Return a logging-wrapped LLM client and the resolved model name for a given feature.

    Every ``complete`` / ``complete_detailed`` call emits an ``llm_usage`` Cloud Logging
    line (list-price estimate) tagged with ``feature``.

    Resolution order for the model:
      1. explicit_model (e.g. request body llm_model)
      2. per-feature env override
      3. LLM_MODEL (provider-agnostic)
      4. per-feature default (FEATURE_DEFAULT_MODELS), when one is set
      5. hard-coded default "gemini-3.1-pro-preview"

    Optional openai_api_key / gemini_api_key / anthropic_api_key override env
    (e.g. for per-tenant keys in SaaS). Claude models (``claude-*``) use ``ANTHROPIC_API_KEY``.
    """
    model = _resolve_model_name(feature=feature, explicit_model=explicit_model)
    logger.info("Resolved LLM model feature=%s model=%s", feature, model)

    provider = _infer_provider_from_model(model)

    if provider == "gemini":
        api_key = gemini_api_key or os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError(
                "Gemini provider requires GEMINI_API_KEY (from https://aistudio.google.com/apikey)."
            )
        client = GeminiLLMClient(api_key=api_key, model=model)
        return LoggingLLMClient(client, feature=feature, model=model), model

    if provider == "anthropic":
        api_key = anthropic_api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set for Anthropic / Claude")
        client = AnthropicLLMClient(api_key=api_key, model=model)
        return LoggingLLMClient(client, feature=feature, model=model), model

    # default to OpenAI
    api_key = openai_api_key or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY not set for OpenAI provider")
    client = OpenAILLMClient(api_key=api_key, model=model)
    return LoggingLLMClient(client, feature=feature, model=model), model

