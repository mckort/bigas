# AI Team Tips (X queue catalog)

Ten standalone posts for `@bigasmyaiteam`, seeded from `data/social_post_catalogs/ai-team-tips.json`. Manage scheduling in the app at `/social-posts` (linked from the cockpit week summary).

Editorial rewrite rules: [x-tips-rewrite-prompt.md](./x-tips-rewrite-prompt.md).

## Cadence (default)

- One post per **weekday** at **14:00 UTC** until the series is exhausted.
- Override per project in **Social posts** → schedule settings.

## Posts

| ID | Pillar | Chars | Hashtags |
| --- | --- | ---: | --- |
| tip-01 | AI Agents & Workflows | 212 | #AIagents #BuildInPublic |
| tip-02 | AI Agents & Workflows | 222 | #SoftwareEngineering #OpenSource |
| tip-03 | AI Agents & Workflows | 225 | #AI #MCP |
| tip-04 | AI Agents & Workflows | 250 | #Productivity #Developers |
| tip-05 | MCP | 187 | #MCP #AIagents |
| tip-06 | MCP | 192 | #Testing #DevOps |
| tip-07 | MCP | 214 | #AppSec #AI |
| tip-08 | Bigas & solo founder HQ | 189 | #Startup #OKR |
| tip-09 | Bigas & solo founder HQ | 197 | #FinOps #AI |
| tip-10 | Bigas & solo founder HQ | 201 | #OpenSource #SoloFounder |

## Full text

### tip-01

```
AI agents can ship code. Production still needs you.

In Bigas, agents research, implement, review, autofix, and merge. Deploy waits for your yes.

Speed to main. Human gate before users. #AIagents #BuildInPublic
```

### tip-02

```
One mega prompt for code, CI, and spend gets confused.

Bigas routes to specialists instead: CTO for code, DevOps for CI, CFO for token spend.

Each keeps its own context. Clearer judgment. #SoftwareEngineering #OpenSource
```

### tip-03

```
Hardcoding "if they say deploy, call deploy" breaks on the next wording.

Bigas gives agents clear MCP tools and live state, then lets the model choose what to call.

Same tools. Better judgment when the ask changes. #AI #MCP
```

### tip-04

```
Chatbots hand you a checklist. Agents should leave a PR.

In Bigas, a board card becomes research, a plan, then code with review and autofix, through merge if you allow it.

Don't ask for advice. Ask for a reviewable change. #Productivity #Developers
```

### tip-05

```
Wiring a custom API for every AI tool is expensive debt.

Bigas speaks MCP over HTTP, so Cursor, Claude, Grok, or a script can use the same tools.

One protocol. Any agent. #MCP #AIagents
```

### tip-06

```
Don't burn cloud keys just to test an agent.

Bigas can run the same MCP tools against local mocks, then point at production when you're ready.

Same prompts. Safer iteration. #Testing #DevOps
```

### tip-07

```
Don't give an agent the keys to everything.

In Bigas, outside agents get Look, Propose, or Operate, plus per-project and per-service caps. Deploy still needs your approval.

Least privilege for AI too. #AppSec #AI
```

### tip-08

```
Agents ship fast, including the wrong work.

Bigas ties board cards to quarterly OKRs. If a task doesn't move a Key Result, don't run the agent on it.

Direction before speed. #Startup #OKR
```

### tip-09

```
Runaway agents hit the credit card first.

Bigas tracks AI and cloud spend in the cockpit, by project and agent, with budgets and alerts beside delivery.

Cost is part of the ship loop. #FinOps #AI
```

### tip-10

```
Solo founders don't have time for glue code between tools.

Bigas is one open-source HQ: board, agent gateway, and MCP. Docker or Cloud Run, one LLM key, minutes to first run.

#OpenSource #SoloFounder
```

## JSON schema (catalog files)

Each catalog under `data/social_post_catalogs/*.json`:

- `series`, `title`, `project_key`, `channel` (`x`), `account` (handle without `@`)
- `cadence`: `weekdays_only`, `post_hour_utc`, optional `minutes_between_posts`
- `posts[]`: `id`, `pillar`, `text`, `tags[]`

Runtime queue rows add `scheduled_at`, `status`, and X post ids after publish.

## Other catalog series

| Series | Project | X account | File |
| --- | --- | --- | --- |
| `ai-team-tips` | BIG | `@bigasmyaiteam` | `ai-team-tips.json` |
| `vfa-product-updates` | VFA | `@vcfieldassistan` | `vfa-product-updates.json` |
| `myl-product-updates` | MYL | `@mylifesdeed` | `myl-product-updates.json` |
| `pof-product-updates` | POF | `@passorfund` | `pof-product-updates.json` |

Load any series from `/social-posts`, or `POST /api/social-posts/seed` / MCP `seed_social_posts` with that `series` id. Publishing needs the handle in `X_ACCOUNTS` (and credentials); map with `X_ACCOUNT_PROJECT_MAP` when aliases are ambiguous.

## AI posting instructions (per project / account)

On `/social-posts`, each project's schedule section stores:

- **AI posting instructions** — free-text brief for agents (focus, mix of topics, tone)
- **Source URLs** — hub/entry https pages (home, case index, advice index), not every article. Saving rejects a non-`https://` link or one without a host.

MCP agents call `get_social_posting_brief` with `project_key` first. The response includes `ai_instructions`, `source_urls`, `recent_texts` (queue + posted history), and `guidance`. Fetch the listed hubs, then follow same-host links to individual cases or articles as needed (no need to maintain every case URL). Avoid repeating `recent_texts` verbatim, then `create_social_post`. Successful publishes append to `recent_posted_texts` on the schedule so history survives the 7-day purge of posted queue rows.

For `scheduled_at`, the **calendar date is enough**. An external weekday cron posts due rows at the project post hour (UTC); use that day's date (midnight UTC or the post hour from `cadence`).

## Add an X account for auto-posting

Use this whenever Bigas should post as a new handle (weekly X drafts or scheduled `/social-posts`).

1. **OAuth PIN script** (repo root, with the shared app keys):
   ```bash
   export X_API_KEY="$(gcloud secrets versions access latest --secret=X_API_KEY --project=bigas-503008)"
   export X_API_SECRET="$(gcloud secrets versions access latest --secret=X_API_SECRET --project=bigas-503008)"
   .venv/bin/python scripts/x_oauth_pin.py <handle>
   ```
   Approve in the browser while signed in as that handle. The script prints `X_ACCESS_TOKEN_<SUFFIX>` and `X_ACCESS_SECRET_<SUFFIX>`.
2. Store those two values in Secret Manager (they do not need to stay in `.env`; other handles are GSM-only). Never paste tokens into chat. If you use `sync_env_to_secret_manager.py`, put them in `.env.bigas-503008` only long enough to sync.
3. Append `<handle>` to the `X_ACCOUNTS` secret; add the two secret names to `SECRET_MANAGER_SECRET_NAMES` (`.env.bigas-503008` + Cloud Run).
4. Set `X_ACCOUNT_PROJECT_MAP` (plain env) to include `handle:PROJECT_KEY`, e.g. `greenpromowear:GPWW`.
5. Update Cloud Run / redeploy so the new secret names load (only when the owner explicitly asks).

Agents: prefer this script over inventing tokens or guessing Secret Manager names. Same checklist lives in root `AGENTS.md`.

## Ops

- **Seed:** `POST /api/social-posts/seed` with body `{ "series": "ai-team-tips" }` (idempotent), or MCP `seed_social_posts`. Same for `vfa-product-updates`, `myl-product-updates`, `pof-product-updates`.
- **Refresh copy after catalog edits:** seed with `force: true`, or edit each row in `/social-posts` / MCP `update_social_post` (catalog seed skips an already-loaded series).
- **List / pause / cancel:** MCP `list_social_posts` and `update_social_post` (`status=paused` or `cancelled`). Those tools do not delete rows.
- **Publish due:** Cloud Scheduler calls `POST /mcp/tools/post_scheduled_social` (same access key as other cron jobs). Only rows with a valid `scheduled_at` at or before now are sent. Each row is marked `publishing` before the X call so a retry does not post it twice. That same non-dry-run job deletes posted, failed, cancelled, and stuck publishing rows older than 7 days. Opening the queue does not delete them, and `dry_run: true` does not either.
