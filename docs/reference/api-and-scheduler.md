# API and scheduler reference

MCP tool HTTP endpoints and Cloud Scheduler automation for Bigas.

## MCP tool endpoints

All endpoint names below are **relative to `/mcp/tools/`**. For example, `POST weekly_analytics_report` means `POST /mcp/tools/weekly_analytics_report`.

When chat is enabled, Discord notifications are mirrored to the matching specialist thread: marketing reports → Marketing Analyst, Jira research / release notes / progress updates / X drafts → Product Manager, PR review / implement / QA / site alerts → CTO, weekly AI/cloud cost briefing → CFO, CI self-heal → DevOps, Goal Engine and Monday OKR pulse → Chief of Staff. Short “on its way…” pings stay Discord-only. `CHAT_ENABLED=false` skips those chat posts.

Find your service URL with:
```bash
gcloud run services describe <your-service-name> --region=your-region --format='value(status.url)'
```

### GA4 web analytics

| Endpoint | Description |
|---|---|
| `POST weekly_analytics_report` | Full weekly GA4 report → Discord and the Marketing Analyst chat thread. Slow; use `async: true` from MCP |
| `POST weekly_analytics_report_async` | Same report, returns `job_id` immediately — poll `get_job_status` / `get_job_result` |
| `GET get_latest_report` | Retrieve the most recent stored report |
| `GET get_stored_reports` | List all stored reports |
| `POST analyze_trends` | Trend analysis. `post_to_discord` defaults to false |
| `POST analyze_underperforming_pages` | CRO + SEO + UX recommendations for high-traffic, low-conversion pages |
| `POST ask_analytics_question` | Ad-hoc natural language question (`question` required; optional `project_key` selects the GA4 property) |
| `POST fetch_analytics_report` | Standard GA4 report |
| `POST fetch_custom_report` | Custom dimensions/metrics report |
| `POST cleanup_old_reports` | Delete reports older than N days |

```bash
# Analyze underperforming pages
curl -X POST https://your-service-url.a.run.app/mcp/tools/analyze_underperforming_pages \
  -H "Content-Type: application/json" \
  -d '{"max_pages": 3}'
```

### LinkedIn Ads

| Endpoint | Description |
|---|---|
| `POST run_linkedin_portfolio_report` | One-command: discover creatives → fetch analytics → summarize → Discord and Marketing Analyst chat |
| `POST run_linkedin_portfolio_report_async` | Async variant of the above — returns a `job_id` immediately |
| `POST list_linkedin_creatives_for_period` | Discover creatives with activity in a date range (no hard-coded creative IDs) |
| `POST fetch_linkedin_ad_analytics_report` | Fetch raw LinkedIn adAnalytics, cache in GCS |
| `POST fetch_linkedin_creative_demographics_portfolio` | Fetch per-creative, per-dimension demographic analytics (job title, function, ...), cache in GCS |
| `POST summarize_linkedin_ad_analytics` | Summarize an enriched report from GCS → Discord |
| `POST summarize_linkedin_creative_portfolio` | Summarize per-ad top segments + recommendations across multiple creatives → Discord |
| `GET linkedin_ads_health_check` | Verify API access and list ad accounts |
| `POST linkedin_exchange_code` | Exchange OAuth authorization code for refresh token |

```bash
# One-command portfolio report
curl -X POST https://your-service-url.a.run.app/mcp/tools/run_linkedin_portfolio_report \
  -H "Content-Type: application/json" \
  -d '{"account_urn": "urn:li:sponsoredAccount:123456", "discovery_relative_range": "LAST_30_DAYS"}'
```

> Ads reports are cached in GCS by a SHA-256 hash of request parameters. Use `"force_refresh": true` to bypass the cache.

### Reddit Ads

| Endpoint | Description |
|---|---|
| `POST run_reddit_portfolio_report` | One-command: fetch performance + audience → summarize → Discord and Marketing Analyst chat |
| `POST run_reddit_portfolio_report_async` | Async variant of the above — returns a `job_id` immediately |
| `POST fetch_reddit_ad_analytics_report` | Fetch Reddit Ads performance report, store in GCS |
| `POST fetch_reddit_audience_report` | Audience breakdown by interests, communities, or geography |
| `POST summarize_reddit_ad_analytics` | Summarize an enriched report from GCS → Discord |
| `GET reddit_ads_health_check` | Verify API access and list ad accounts |
| `POST reddit_exchange_code` | Exchange OAuth authorization code for refresh token |

### Google Ads

Requires `GOOGLE_ADS_DEVELOPER_TOKEN` plus ADC (Cloud Run SA or local ADC). Grant that identity access in Google Ads UI. Set `GOOGLE_ADS_CUSTOMER_ID` (and `GOOGLE_ADS_LOGIN_CUSTOMER_ID` when using an MCC).

| Endpoint | Description |
|---|---|
| `GET google_ads_health_check` | Verify ADC + developer token; list accessible customer IDs |
| `POST fetch_google_ads_recommendations` | Read-only Optimization Score recommendations (type, campaign, impact) + score/uplift — does not apply or dismiss |
| `POST run_google_ads_portfolio_report` | Campaign/ad/audience performance report → Discord and Marketing Analyst chat |
| `POST run_google_ads_portfolio_report_async` | Async variant — returns a `job_id` immediately |

### Paid ads & cross-platform

| Endpoint | Description |
|---|---|
| `POST run_meta_portfolio_report` | Meta (Facebook/Instagram) campaign performance → Discord and Marketing Analyst chat |
| `POST run_meta_portfolio_report_async` | Async variant — returns a `job_id` immediately |
| `POST run_cross_platform_marketing_analysis` | LinkedIn + Reddit + Google Ads + Meta in one report → Discord and Marketing Analyst chat |
| `POST run_cross_platform_marketing_analysis_async` | Async variant — returns a `job_id` immediately (use for long runs instead of a 900s Cloud Run timeout) |
| `POST get_job_status` | Poll status of any async job by `job_id` |
| `POST get_job_result` | Fetch the result of a finished async job by `job_id` |

### Product & engineering

| Endpoint | Description |
|---|---|
| `POST create_ticket` | Create a Task, Feature, Bug, or Improvement on the internal board (or Jira); returns issue key + URL. Shared by every chat agent and MCP client. Use Feature for new user-facing product work; Improvement for polish, UX, copy, and upgrades to existing behavior. Set `marketing=true` for marketing-related tickets (adds label `marketing`). Optional `parent_epic_key` links to a known Epic; omit it for a standalone ticket. Optional `status` sets the column. Optional `owner` (preferred) or `assignee` — card Owner who drives the pipeline (human name or agent id such as `grok`). **Reporter** is stamped automatically from the signed-in user or gateway agent token. Alias: `create_jira_issue` |
| `POST lookup_ticket` | Look up one or more tickets (including parent Epic) and/or list open Epics. Accepts a range such as `BIG-15 to BIG-18`. Shared by every chat agent. Does not decide whether a new ticket should use that parent. Alias: `lookup_jira` |
| `POST search_tickets` | Search the board (or Jira) with JQL. Optional `assignee` / `reporter` filters (e.g. `assignee=grok`). Pass `unclaimed_only: true` to skip cards with an active Implementer. Internal-board rows include `reporter`, `assignee`/`owner`, stored `claimed_by`, and `implementer` only while that lease is active (`claim_expires_at` is included). Alias: `search_jira` |
| `POST claim_ticket` | Atomically claim a card as Implementer for research/plan/implement (`claimed_by` lease; does not change Owner). Returns **409** if another agent holds an active claim. Propose tier. |
| `POST release_ticket` | Release your claim (or `force: true` for the owner to break a stale lock). Propose tier. |
| `POST heartbeat_ticket` | Extend your active claim lease. Propose tier. |
| `POST update_ticket` | Update an existing ticket: board column (`status`), description (`description`), `owner` / `assignee` (pass `""` to clear Owner), Up next (`up_next`), and labels (`labels`, `add_labels`, `remove_labels`). At least one of those fields with `issue_key`. Outside Agents may drive without claiming; 409 if another Implementer holds the claim. The response includes current `status`, `description`, `labels`, `reporter`, `owner`/`assignee`, `claimed_by`, `claim_expires_at`, and `implementer` only while the lease is active (and `title` / `summary`). |
| `POST jira_status_automation` | Jira Automation webhook: AI handlers when issues move into AI columns — see [walkthrough](../walkthroughs/jira-card-to-merged-pr.md) |
| `POST jira_status_automation_job` | Poll a background `jira_status_automation` job by `job_id` |
| `POST create_release_notes` | Board/Jira Fix Version → release notes + blog draft + social copy; optional semver GitHub Release and mark released (board carry-forward). Prefer `mark_project_release_released` to close a cut without notes |
| `POST ship_project_release` | Create GitHub `vX.Y.Z` if missing and deploy that tag (cut not on prod yet). Board close still needs green post-check + `mark_project_release_released` when `needs_mark_released` is set |
| `POST mark_project_release_released` | Close board cut when prod already has it: GitHub release if missing + mark released + carry-forward |
| `POST cherry_pick_hotfix` | Cherry-pick a merged staging PR to `main` and open a hotfix PR (`@bigas hotfix ISSUE-KEY`) |
| `POST progress_updates` | Issues moved to Done in last N days → team progress update → Discord and Product Manager chat |
| `POST generate_weekly_x_post` | Last N days of internal-board Done + git (+ Jira if configured) → one X draft per mapped account → Discord and Product Manager chat Approve/Skip per account |
| `POST draft_external_publish` | Draft Dev.to / Hacker News / X copy for a ticket or brief. Does not publish. When channel keys exist, returns a Discord Approve link. Requires the access key |
| `POST publish_external_channel` | Publish to Dev.to or X. Direct publish sends the channel payload. Approving a pending draft requires `draft_id`, `channel`, and the HMAC `token` from the review URL. Requires the access key. HN is paste-only |
| `POST weekly_okr_pulse` | Monday OKR pulse from `/objectives`: mechanical KR health, then reasoned next steps per at-risk KR and optional new To Do (skips Done / already-shipped work). Opt-in LLM comment cannot replace the counts |
| `POST review_and_comment_pr` | PR diff → AI code review comment posted to GitHub. Details: [docs/cto-pr-review.md](../cto-pr-review.md) |
| `POST autofix_pr` | Launch a Cursor cloud agent to push fixes for the findings in the last Bigas review comment |
| `POST autofix_followup` | Poll the autofix agent; on completion, re-reviews the PR and posts the result to Discord. Details: [docs/cto-autofix.md](../cto-autofix.md) |
| `POST fetch_ai_usage` | Optional cost rollup from plugged-in usage providers (`BIGAS_USAGE_PROVIDERS`). Details: [docs/cto-ai-usage.md](../cto-ai-usage.md) |
| `POST weekly_cto_ai_report` | Weekly cost summary + LLM analysis → CFO chat (whatever usage providers are enabled) |
| `POST website_monitor` | CTO tool: check configured websites (`MONITOR_URLS`) for availability and SSL certificate health. Alerts via Discord (`DISCORD_WEBHOOK_URL_CTO`) on failures. |

### DevOps & self-healing CI

| Endpoint | Description |
|---|---|
| `POST check_deployment_risk` | Compare git refs and flag migrations, lockfiles, deploy config before production deploy |
| `POST prepare_deploy` | Versioned prepare deploy (staging-x.y.z → main); outside agents Operate + Deploy Write only |
| `POST get_deploy_risk_report` | Risk report for a prepared deploy (gateway Operate only) |
| `POST confirm_deploy` | Confirm and trigger production deploy after prepare (gateway Operate only) |
| `POST cancel_deploy` | Cancel prepared deploy or close release PR (gateway Operate only) |
| `POST trigger_deployment` | Dispatch GitHub Actions deploy workflow(s) via `workflow_dispatch` |
| `POST get_deployment_status` | Poll a GitHub Actions workflow run by ID |
| `POST check_website_health` | HTTP GET health check on a live site URL |
| `POST fetch_github_action_logs` | Download and parse failed job logs from a workflow run (zip with size threshold, or per-job fallback) |
| `POST create_github_pr` | Create a `bigas-hotfix/*` branch with file changes and open a pull request (payload up to ~1 MB so large files like README fit) |
| `POST github_workflow_run` | GitHub webhook: failed `workflow_run` → hotfix PR; successful deploy on a semver tag also closes that board Release. See [self-healing walkthrough](../walkthroughs/chat-to-production-deploy.md#walkthrough-self-healing-cicd-failed-github-actions--hotfix-pr) |
| `POST self_healing_ci_job` | Poll an async self-healing job by `job_id` |

---

## Cloud Scheduler automation

Locally and in Docker Compose, `BIGAS_SCHEDULER=internal` (default) runs recurring jobs from module manifests without GCP. On Cloud Run, use `external` (default when `K_SERVICE` is set) and POST the same URLs from [Google Cloud Scheduler](https://console.cloud.google.com/cloudscheduler), crontab, systemd, or GitHub Actions — see [docs/scheduler.md](../scheduler.md).

**Goals and OKRs** (canonical schedules, bodies, and the setup script): [docs/scheduler.md](../scheduler.md).

| Job | Cron | URL |
|---|---|---|
| Weekly analytics | `0 9 * * 1` | `.../weekly_analytics_report` |
| Monday OKR pulse (counts only) | `0 9 * * 1` | `.../weekly_okr_pulse` |
| Monday OKR plan (card cap) | `15 9 * * 1` | `.../weekly_okr_plan` |
| Monthly OKR impact review | `0 9 1 * *` | `.../monthly_okr_impact_review` |
| Monthly OKR research | `15 9 1 * *` | `.../monthly_okr_research` |
| Page analysis | `0 10 * * 2` | `.../analyze_underperforming_pages` |
| LinkedIn portfolio | `0 9 * * 1` | `.../run_linkedin_portfolio_report` |
| Weekly X post draft | `0 9 * * 1` | `.../generate_weekly_x_post` |
| Scheduled social posts (queue) | `0 14 * * 1-5` | `.../mcp/tools/post_scheduled_social` |
| Pass or Fund → VFA case blog (plugin) | `0 9 * * 5` (Fri; in-app every other week from 2026-12-04) | `.../publish_passorfund_case_blog` |
| Cleanup old reports | `0 2 1 * *` | `.../cleanup_old_reports` |
| Cleanup chat activity | `0 2 * * 1` | `.../cleanup_old_activity` |
| Website monitoring | `0 8 * * *` | `.../website_monitor` |
| Bigas AI usage | `0 16 * * 0` | `.../weekly_cto_ai_report` (CFO chat) |
| Email ingest (COS inbox) | `0 5 * * *` | `.../api/v1/providers/email/sync` |
| Prune expired owner sessions | `30 3 * * *` | `.../tasks/auth/prune-expired` |
| Proactive goal evaluation | `0 23 * * 0` | `.../api/agents/evaluate-goals` |
| AI model evaluation (VFA pack, plugin) | `0 16 1 * *` (1st of month, Europe/Stockholm) | `.../tasks/eval/vfa-living-analysis` |
| AI model evaluation (OKR loop) | `0 16 1 * *` (monthly, Europe/Stockholm) | `.../tasks/eval/okr-goal-loop` |

All jobs use **HTTP POST** to your Cloud Run service URL. Since Cloud Run scales to zero between runs, a scheduled job is also a scheduled cold-start — expect the first request after idle time to take a few seconds longer.

### AI Model Evaluation Engine (Cloud Scheduler)

Bigas periodically benchmarks flagship LLM models (OpenAI, Anthropic, Gemini) against **eval packs** — self-contained YAML files with fixtures, prompts, and optional Bigas-side web research. Each run reads the vendors' model-overview pages ([Claude](https://platform.claude.com/docs/en/models/overview), [OpenAI](https://developers.openai.com/api/docs/models), [Gemini](https://ai.google.dev/gemini-api/docs/models)) and takes **at most two current reasoning models per provider**, then skips ids already eliminated and retests the champion **and the current production baseline**. Core ships **Bigas OKR goal loop** (`eval/okr-goal-loop.pack.yaml`, baseline `gemini:gemini-3.8-flash`, frozen Acme Shop snapshot). Instance packs (for example VC Field Assistant living analysis) live under `BIGAS_PLUGINS_PATH` — see [docs/extending.md](../extending.md). Override the baseline with `EVAL_BASELINE_MODEL`. Bigas runs the models, scores with a **two-judge panel** (Gemini + Claude by default) plus mechanical checks, stores `ranking.json` plus a readable `report.html` / `report.md`, posts a ranking summary to the **Product Manager** chat thread and Discord, and includes a signed clickable report link (`/eval/reports/<use-case>/<run-id>`). The report shows mean score and per-judge scores.

The OKR pack scores the production **tool loop** on a frozen snapshot — not live GA4 or the board.

**Isolation rules (hard):**

- Eval never writes to a VFA customer workspace (no live analysis, preview, description, labels, or usage).
- Fixtures use public `company` + `url` only — never `workspaceId` / `companyId`.
- Artifacts live in Bigas GCS (`eval-runs/...`) only.

Set `EVAL_STORAGE_BUCKET` (or reuse `STORAGE_BUCKET_NAME`). Optional: `MODEL_EVAL_JUDGE_MODELS` (CSV, default `gemini:gemini-3.1-pro-preview,anthropic:claude-sonnet-5`), `MODEL_EVAL_BUDGET_USD` (default $15 per run), `TAVILY_API_KEY` / `EVAL_TAVILY_API_KEY` for landscape search. Without a search key, landscape still runs on the fixture page alone. Omit `company`/`url` in the request to run every pack fixture; pass them to score a single company.

CLI (local):

```bash
python scripts/run_eval.py --pack okr-goal-loop --dry-run
```

Cloud Scheduler on the **1st of each month at 16:00 Europe/Stockholm** (`0 16 1 * *`) for `okr-goal-loop` (and optional plugin packs such as `vfa-living-analysis` on `bigas.me`). Body `every_n_weeks: 1` runs on every trigger (no in-app biweekly skip). Same auth as evaluate-goals (`X-Bigas-Access-Key` or `CRON_SECRET`):

```bash
gcloud scheduler jobs create http bigas-eval-okr-loop \
  --location=europe-west1 \
  --schedule="0 16 1 * *" \
  --time-zone="Europe/Stockholm" \
  --uri="https://YOUR-SERVICE-URL.a.run.app/tasks/eval/okr-goal-loop" \
  --http-method=POST \
  --headers="Content-Type=application/json,X-Bigas-Access-Key=YOUR_ACCESS_KEY" \
  --message-body='{"every_n_weeks":1}' \
  --attempt-deadline=1800s
```

The production baseline is always re-tested (even if it lost a previous round). Only other previously eliminated models are skipped until a new champion wins. Set `EVAL_MODELS_PER_PROVIDER=1` to keep a single current challenger per vendor.

### Proactive Goal Engine (Cloud Scheduler)

**Epics are not Objectives.** Quarterly OKRs live on `/objectives` (see [from quarterly Objective to shipped work](../walkthroughs/quarterly-objective-to-shipped-work.md)). The Goal Engine below is the weekly loop on **Epics**: delivery containers that Chief of Staff breaks into Tasks. You still create Epics on the native `/board` (or in Jira when `USE_INTERNAL_BOARD=false`) and drag them through the same columns as Tasks — but Epics never go through Research-write / Design-write / Cursor implement. With the internal board, `evaluate-goals` reads those Epics from the ticket store. With Jira as the driver, `jira_status_automation` still runs the Goal Engine on Epic status changes. Cloud Scheduler repeats the evaluation weekly for Epics still in those columns.

| Epic status | Agent behavior |
|---|---|
| **Research and describe (AI)** (or `Research`) | Chief of Staff suggests research/discovery Tasks linked to the Epic; Epic stays in the column |
| **Design and plan (AI)** (or `Plan`) | Chief of Staff breaks the Epic into Todo-ready Tasks; Epic stays in the column |
| **In Progress (AI)** (or `In Progress`) | Progress report → Discord + Chief chat; delegates to Product, Marketing, CTO, CFO, and DevOps; creates new Tasks for the next cycle (never Epics). Child work in `In Progress` / `In Progress (AI)` counts as active. |
| **To Do** (Epic) | Ignored — not treated as an active goal |

With `BIGAS_ACCESS_MODE=restricted`, Cloud Scheduler sends `X-Bigas-Access-Key` (same as email ingest and website monitor). `/api/agents` stays public for the chat UI; this webhook is the exception and **always** requires auth (access key or legacy `CRON_SECRET`), even when access mode is `open`.

Optional env:

- `BIGAS_GOAL_EPIC_STATUSES` — comma-separated Epic workflow statuses to evaluate (default: `Research,Plan,In Progress,Research and describe (AI),Design and plan (AI),In Progress (AI)`)
- `BIGAS_GOAL_IN_PROGRESS_TASK_STATUSES` — child-task statuses treated as active work (default: `In Progress,In Progress (AI)`)
- `JIRA_EPIC_LINK_FIELD` / `JIRA_EPIC_JQL_FIELD` — `parent` for team-managed boards; `Epic Link` / your custom field ID for company-managed Jira
- `DISCORD_WEBHOOK_URL_CHIEF` — progress reports (falls back to `DISCORD_WEBHOOK_URL_PRODUCT`)
- `timeframe_days` in the scheduler body — lookback for closed Jira work, merged PRs, and GA4; tasks target the **next** same-length cycle
- `BIGAS_GOAL_DEFAULT_TIMEFRAME_DAYS` — same window when the Goal Engine runs from a Jira Epic drag (default `7`)

```bash
gcloud scheduler jobs create http bigas-evaluate-goals \
  --location=europe-west1 \
  --schedule="0 23 * * 0" \
  --time-zone="Europe/Stockholm" \
  --uri="https://YOUR-SERVICE-URL.a.run.app/api/agents/evaluate-goals" \
  --http-method=POST \
  --headers="Content-Type=application/json,X-Bigas-Access-Key=YOUR_ACCESS_KEY" \
  --message-body='{"timeframe_days": 7}' \
  --attempt-deadline=900s
```

Returns **200 OK** with the full evaluation result. Runs synchronously so Cloud Run keeps CPU allocated for the duration (Cloud Run timeout is 900s). `0 23 * * 0` = Sunday 23:00 Europe/Stockholm.

Cloud Scheduler must send `X-Bigas-Access-Key` or `Authorization: Bearer` with a configured `BIGAS_ACCESS_KEY`. Existing jobs that still send `Authorization: Bearer <CRON_SECRET>` continue to work when `CRON_SECRET` is set.

### Objectives / OKR schedulers (Cloud Scheduler)

Use two weekly jobs plus two monthly jobs. Full table: [docs/scheduler.md](../scheduler.md). Idempotent provisioner:

```bash
BIGAS_SERVICE_URL=https://YOUR-SERVICE-URL.a.run.app \
BIGAS_ACCESS_KEY=YOUR_ACCESS_KEY \
./scripts/setup_okr_schedulers.sh --apply
```

- **`weekly_okr_pulse`** — mechanical scoreboard only; set `"propose_work": false` so Monday does not open cards (09:00 Europe/Stockholm).
- **`weekly_okr_plan`** — in-progress loop with `card_cap` (default 3, `BIGAS_OKR_WEEKLY_CARD_CAP`); optional `project_keys` such as `GPWW`. Each Objective also enforces `BIGAS_OKR_MAX_OPEN_CARDS` (default 5) on linked open work; stale open cards get advisory comments after `BIGAS_OKR_STALE_CARD_DAYS` (default 21) and appear in the Monday pulse.
- **`monthly_okr_impact_review`** — verdict **keep/kill/unclear** on Done OKR cards after `BIGAS_OKR_IMPACT_REVIEW_DAYS` (default 21); writes learnings to the Objective and `/learnings`. On demand: `POST /api/okr/impact-review/run` with optional `card_id`, `force`, `days_after_done`.
- **`monthly_okr_research`** — re-run research for Objectives still in **Research and describe (AI)** (1st of month).

Epic **evaluate-goals** stays weekly on Sunday; it is not OKR automation.

### Pass or Fund → VFA case blog (Cloud Scheduler, plugin)

On `bigas.me`, the `passorfund_blog` plugin provides `publish_passorfund_case_blog`. It republishes the latest Pass or Fund case onto VC Field Assistant (`/passorfund` + `/blog`) with the **full** guest deal memo. No public VFA API: Bigas calls the Pass or Fund workspace MCP with `VFA_PASSORFUND_MCP_URL` + `VFA_PASSORFUND_MCP_TOKEN`, opens a content PR on `mckort/vcfieldassistant` against the current board `pr_base`, opens a companion allowlist PR on `mckort/pass-or-fund`, and posts Discord (marketing webhook) so you can review → merge staging → deploy VFA → then merge the PoF CTA allowlist before the newsletter.

Cadence: Cloud Scheduler every **Friday 09:00 Europe/Stockholm**; body `every_n_weeks: 2` with epoch **2026-12-04** (first run before the 2026-12-07 newsletter, then every other Friday). Off-weeks return `skipped_cadence`. Use `force: true` for a one-off.

Secrets: `VFA_PASSORFUND_MCP_URL`, `VFA_PASSORFUND_MCP_TOKEN`, `GITHUB_TOKEN`, `DISCORD_WEBHOOK_URL_MARKETING`. Add the two `VFA_PASSORFUND_*` names to `SECRET_MANAGER_SECRET_NAMES`, put values in `.env`, then `python scripts/sync_env_to_secret_manager.py` and redeploy so Cloud Run loads them (without this the Friday job fails with “Set VFA_PASSORFUND_MCP_URL…”). Standing tickets: BIG-220 (job), VFA-359 (VFA PRs), POF-52 (allowlist PRs).

```bash
gcloud scheduler jobs create http bigas-pof-case-blog \
  --location=europe-west1 \
  --schedule="0 9 * * 5" \
  --time-zone="Europe/Stockholm" \
  --uri="https://YOUR-SERVICE-URL.a.run.app/mcp/tools/publish_passorfund_case_blog" \
  --http-method=POST \
  --headers="Content-Type=application/json,X-Bigas-Access-Key=YOUR_ACCESS_KEY" \
  --message-body='{"every_n_weeks": 2, "post_to_discord": true}' \
  --attempt-deadline=320s
```

`0 9 * * 5` = Friday 09:00 Europe/Stockholm. Dry-run: `{"dry_run": true, "force": true}`.

### Email ingest with Cloud Scheduler

The Chief of Staff can triage a dedicated inbox (e.g. `cos@bigas.me` on Migadu) via IMAP polling. Unread mail is shown **verbatim** in the **Chief of Staff** chat thread. Suggested replies can be edited and sent from the UI (SMTP, same mailbox credentials) — nothing is sent without your click.

Configure IMAP credentials (`BIGAS_EMAIL_IMAP_SERVER`, `BIGAS_EMAIL_USERNAME`, `BIGAS_EMAIL_PASSWORD`) in Secret Manager and add those names to `SECRET_MANAGER_SECRET_NAMES`. Set `BIGAS_EMAIL_SYNC_USER_EMAIL` to the chat account that should receive triage (or rely on the first `CHAT_ADMIN_EMAILS` entry). That user must have signed into chat at least once so Firestore has their profile.

Recommended schedule: once per night before you start work (5:00 CET):

```bash
gcloud scheduler jobs create http bigas-email-sync \
  --location=europe-west1 \
  --schedule="0 5 * * *" \
  --time-zone="Europe/Stockholm" \
  --uri="https://YOUR-SERVICE-URL.a.run.app/api/v1/providers/email/sync" \
  --http-method=POST \
  --headers="Content-Type=application/json,X-Bigas-Access-Key=YOUR_ACCESS_KEY" \
  --message-body="{}"
```

With `BIGAS_ACCESS_MODE=restricted`, Cloud Scheduler must send `X-Bigas-Access-Key` (or `Authorization: Bearer`). Long email bodies are truncated automatically (`BIGAS_EMAIL_MAX_BODY_CHARS`, default 8000).

### Website monitoring with Cloud Scheduler

The `website_monitor` endpoint checks your websites for HTTP availability and SSL certificate health. Configure the URLs via the `MONITOR_URLS` environment variable (comma-separated), then set up a Cloud Scheduler job:

```bash
# Scheduler location must be a supported region (e.g. europe-west1, not europe-north1).
# With BIGAS_ACCESS_MODE=restricted, send X-Bigas-Access-Key. Cloud Run is currently
# --allow-unauthenticated, so OIDC is optional; add --oidc-service-account-email if you
# later require Cloud Run IAM invoker.
gcloud scheduler jobs create http bigas-website-monitor \
  --location=europe-west1 \
  --schedule="0 8 * * *" \
  --time-zone="Europe/Stockholm" \
  --uri="https://YOUR-SERVICE-URL.a.run.app/mcp/tools/website_monitor" \
  --http-method=POST \
  --headers="Content-Type=application/json,X-Bigas-Access-Key=YOUR_ACCESS_KEY" \
  --message-body="{}"
```

`0 8 * * *` = 08:00 every day. This is a CTO-resource tool (`bigas/resources/cto`); when a site is unreachable (HTTP error, timeout) or its SSL certificate expires in less than 14 days, an alert is posted to the configured Discord webhook (`DISCORD_WEBHOOK_URL_CTO`, falling back to `_PRODUCT` or `_MARKETING`).

### Chat activity cleanup with Cloud Scheduler

The chat activity feed (`activity_feed` in Firestore) grows with every Discord-mirrored notification, and chat messages accumulate in `messages`. `cleanup_old_activity` deletes activity events and chat messages older than 7 days, for every agent, in batches of up to 500. Each invocation stops after 20 batches per collection so the request stays inside the Cloud Run timeout; the next weekly run deletes anything that remains. `cleanup_old_reports` applies the same 20-batch cap when it deletes old chat messages. Recommended schedule: Monday 02:00 CET, before the work week starts. Deploy `firestore.indexes.json` (`messages` on `thread_id` + `created_at`, ascending and descending, and `tickets` on `board_id` + `updated_at`) so the last-hour load, the five-message fallback, and an idle board poll do not scan a whole collection.

```bash
gcloud scheduler jobs create http bigas-cleanup-chat-activity \
  --location=europe-west1 \
  --schedule="0 2 * * 1" \
  --time-zone="Europe/Stockholm" \
  --uri="https://YOUR-SERVICE-URL.a.run.app/mcp/tools/cleanup_old_activity" \
  --http-method=POST \
  --headers="Content-Type=application/json,X-Bigas-Access-Key=YOUR_ACCESS_KEY" \
  --message-body="{}"
```

---
