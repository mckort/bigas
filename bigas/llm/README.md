# LLM abstraction (OpenAI + Gemini + Anthropic)

The `bigas.llm` package provides a single provider-agnostic interface for chat-style LLM calls used across CTO PR review, progress updates, release notes, marketing analytics, and SaaS duplicate recommendation checks.

## Usage

- **Feature code** does not import `openai` or `google.generativeai` directly. It uses:
  ```python
  from bigas.llm.factory import get_llm_client
  llm, model = get_llm_client(feature="cto_pr_review", explicit_model=request_model)
  text = llm.complete(messages=[...], max_tokens=4000, temperature=0.3)
  completion = llm.complete_detailed(messages=[...], tools=openai_tool_defs)
  # completion.tool_calls is a tuple of ToolCall(id, name, arguments)
  ```

- **Provider** is inferred from the **model name**:
  - `gpt-*` → OpenAI (requires `OPENAI_API_KEY`)
  - `gemini-*` → Gemini (requires `GEMINI_API_KEY` from [Google AI Studio](https://aistudio.google.com/apikey))
  - `claude-*` → Anthropic (requires `ANTHROPIC_API_KEY`)

- **Model resolution** (same for all features):
  1. `explicit_model` (e.g. request body `llm_model`)
  2. Per-feature env (e.g. `BIGAS_CTO_PR_REVIEW_MODEL`)
  3. `LLM_MODEL` (provider-agnostic)
  4. Per-feature default, when one is set (OKR evaluate: `gemini-4-carbon`)
  5. Default `gemini-3.1-pro-preview`

## Gemini (Google AI API key)

Set `GEMINI_API_KEY` from [Google AI Studio](https://aistudio.google.com/apikey). Use a Gemini model name (e.g. `LLM_MODEL=gemini-3.1-pro-preview`) so the provider is inferred.

## Per-feature env overrides

| Feature                   | Env var                              |
|---------------------------|--------------------------------------|
| CTO PR review             | `BIGAS_CTO_PR_REVIEW_MODEL`          |
| Progress updates          | `BIGAS_PROGRESS_UPDATES_MODEL`       |
| Release notes             | `BIGAS_RELEASE_NOTES_MODEL`          |
| Weekly X posts            | `BIGAS_X_POSTS_MODEL`                |
| Marketing                 | `BIGAS_MARKETING_LLM_MODEL`          |
| Duplicate recommendation  | `BIGAS_DUPLICATE_RECOMMENDATION_MODEL` |
| OKR research              | `BIGAS_OKR_RESEARCH_MODEL`             |
| OKR plan                  | `BIGAS_OKR_PLAN_MODEL`                 |
| Monday OKR pulse comment  | `BIGAS_OKR_PULSE_MODEL`                |
| OKR evaluate              | `BIGAS_OKR_EVALUATE_MODEL`             |
| Proactive goals / Epics   | `BIGAS_PROACTIVE_GOALS_MODEL`          |

## Anthropic (Claude)

Set `ANTHROPIC_API_KEY`. Use a Claude model name (e.g. `BIGAS_OKR_RESEARCH_MODEL=claude-fable-5-1`) so the provider is inferred. Leave `LLM_MODEL` on Gemini unless you want Claude for every feature.
