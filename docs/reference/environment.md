# Environment variables

The canonical generated reference (every key from module manifests) is **[env.md](env.md)**. Regenerate with `python scripts/gen_env.py` after you edit `bigas/modules/*/module.yaml`.

This page keeps the high-level groups from the product README. For deploy-specific wiring see [deploy/cloud-run.md](../deploy/cloud-run.md) and `deploy.sh`.

## Required (core)

| Variable | Description |
|---|---|
| `GA4_PROPERTY_ID` | Default Google Analytics 4 property ID (Admin → Property Details). Used when no project is named. |
| `GOOGLE_PROJECT_ID` | Google Cloud project ID |
| `GOOGLE_SERVICE_ACCOUNT_EMAIL` | Service account email |

## LLM (at least one provider required)

| Variable | Description |
|---|---|
| `GEMINI_API_KEY` | Gemini API key — **default LLM**; used when `LLM_MODEL` is unset or starts with `gemini-` |
| `OPENAI_API_KEY` | OpenAI API key — alternative; used when `LLM_MODEL` starts with `gpt-` |
| `ANTHROPIC_API_KEY` | Anthropic API key — used by model eval for Claude candidates. Add the name to `SECRET_MANAGER_SECRET_NAMES` |
| `LLM_MODEL` | Global default model; defaults to `gemini-3.1-pro-preview` if unset |

## Storage, auth, and modules

| Variable | Description |
|---|---|
| `BIGAS_STORAGE` | `sqlite` (default locally), `firestore` (Cloud Run), or `memory` (ephemeral tests). Legacy `CHAT_STORAGE_MODE` still works. |
| `BIGAS_DATA_DIR` | Directory for SQLite and file attachments (default `./data`). |
| `BIGAS_SCHEDULER` | `internal` (Docker/local), `external` (Cloud Run + Cloud Scheduler), or `off`. See [scheduler.md](../scheduler.md). |
| `CHAT_AUTH_MODE` | `dev`, `local` (password + session), or `firebase`. |
| `BIGAS_SESSION_SECRET` | Required when `CHAT_AUTH_MODE=local`. |
| `BIGAS_MODULES` | Comma list or `all` / `none`. See [optional-areas.md](optional-areas.md). |
| `BIGAS_PORTFOLIO_CONFIG` | On Cloud Run: JSON portfolio uploaded by `deploy.sh` from local `bigas.portfolio.yaml`. |

## Optional (selected)

| Variable | Description |
|---|---|
| `DISCORD_WEBHOOK_URL_*` | Per-specialist Discord mirrors |
| `STORAGE_BUCKET_NAME` | GCS bucket for report storage (default: `bigas-analytics-reports`) |
| `JIRA_*` | External Jira instead of the built-in board at `/board` |
| `GITHUB_TOKEN` | PR review, implement fallback, DevOps dispatch |
| `CURSOR_API_KEY` | Drag to **In Progress (AI)** → Cursor cloud PR |
| `BIGAS_USAGE_PROVIDERS` | CFO usage sources (`cursor`, `gcp_billing`, …) |
| `BIGAS_AGENT_GATEWAY` | `on` for outside agents with approvals — [agent-gateway.md](../agent-gateway.md) |
| `BIGAS_PUBLIC_URL` | Public URL for repo webhooks and doctor checks |
| `BIGAS_PLUGINS_PATH` | Instance plugins — [extending.md](../extending.md) |

Per-feature model overrides, email ingest, outbound email, and the full key list: **[env.md](env.md)** and `env.example`.