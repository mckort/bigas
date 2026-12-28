# Bigas architecture (for contributors)

This document preserves architecture, service design, and API implementation details for contributors. The main [README](../README.md) is kept short for users; use this doc when working on the codebase.

## System overview

```mermaid
flowchart TB
  subgraph clients [Clients and triggers]
    Browser[Browser chat SPA]
    MCP[MCP clients - Claude Cursor etc]
    Scheduler[Cloud Scheduler]
    Webhooks[Jira and GitHub webhooks]
  end

  subgraph platform [Bigas Flask app]
    ChatAPI["/api/* chat REST"]
    HTTPTools["/mcp/tools/* direct HTTP"]
    MCPRPC["/mcp Streamable HTTP JSON-RPC"]
    COS[Chief of Staff agent]
    Marketing[Marketing resource]
    Product[Product resource]
    CTO[CTO resource]
    DevOps[DevOps resource]
  end

  subgraph integrations [Integrations - all optional except LLM]
    MemStore["Firestore or in-memory chat store"]
    LLM[OpenAI or Gemini]
    GCS[GCS report storage]
    Discord[Discord webhooks]
    GA4[GA4 and ad platforms]
    JiraGH[Jira and GitHub APIs]
  end

  clients --> platform
  COS --> Marketing & Product & CTO & DevOps
  ChatAPI --> MemStore
  BoardAPI["/api/boards /api/tickets"]
  BoardAPI --> TicketStore["Firestore or in-memory tickets"]
  Marketing --> GA4 & GCS & Discord & LLM
  Product --> JiraGH & TicketStore & Discord & LLM
  CTO --> JiraGH & Discord & LLM
  DevOps --> JiraGH & Discord & LLM
```

**Modularity:** each resource under `bigas/resources/` is independent. Providers under `bigas/providers/` implement domain interfaces (`AdsProvider`, `AnalyticsProvider`, etc.) and load only when their env vars are set (`bigas/registry.py` → `GET /mcp/providers`).

## High-level architecture

Bigas is built as a **modular monolith** with a service-oriented architecture:

```text
+--------------------------+
|         Clients          |
|  - MCP client (HTTP RPC) |
|  - Manual User (curl)    |
|  - Google Cloud Scheduler|
+--------------------------+
             |
             v
+--------------------------+
|   Google Cloud Run       |
|  (Hosting Environment)   |
+--------------------------+
             |
             v
+-------------------------------------------------+
|  Bigas Platform (app.py - Flask App)            |
|                                                 |
| +---------------------------------------------+ |
| | /mcp — Streamable HTTP MCP (POST JSON-RPC)  | |
| | /mcp/tools/* — HTTP tool endpoints          | |
| | API Gateway / Router                        | |
| +---------------------------------------------+ |
|   |                      |                      |
|   | (/marketing/*)       | (/product/*)         |
|   v                      v                      |
| +----------------------+ +--------------------+ |
| | Marketing Resource   | | Product Resource   | |
| | (GA4, LLM,           | | (Jira, LLM,        | |
| |  Discord, Storage)   | |  Discord)          | |
| +----------------------+ +--------------------+ |
|                                                 |
+-------------------------------------------------+
```

## Paid ads analytics (Google Ads, Meta, LinkedIn, Reddit)

A multi-platform **Paid Ads Analytics Orchestrator** standardizes how ads data is fetched, stored, and summarized across Google Ads, Meta (Facebook/Instagram), LinkedIn Ads, and Reddit Ads.

```text
+------------------------------+
|   Triggers / Clients         |
|  - Cloud Scheduler           |
|  - Manual curl / MCP tools   |
+------------------------------+
              |
              v
+----------------------------------------------+
|  Marketing Ads Orchestrator (Flask)          |
|  - /mcp/tools/run_google_ads_portfolio_report|
|  - /mcp/tools/run_meta_portfolio_report      |
|  - /mcp/tools/run_linkedin_portfolio_report  |
|  - /mcp/tools/run_reddit_portfolio_report    |
|  - /mcp/tools/run_cross_platform_marketing_  |
|    analysis (all four → comparison)          |
|  - /mcp/tools/fetch_*_ad_analytics_report    |
|  - /mcp/tools/fetch_*_audience_report        |
|  - /mcp/tools/summarize_*_ad_analytics       |
+----------------------------------------------+
      |              |              |              |
      v              v              v              v
+-----------+  +-----------+  +---------------+  +------------------+
|GoogleAds |  | MetaAds   |  | LinkedInAds   |  | RedditAds        |
|Service   |  | Service   |  | Service       |  | Service          |
|(ADC +    |  | (Graph API|  | (OAuth +      |  | (OAuth +         |
| API)     |  | + token)  |  |  adAnalytics) |  |  Reports API v3) |
+-----------+  +-----------+  +---------------+  +------------------+
      \              |              /                    /
       \             |             /                    /
        \            |            /                    /
         v           v           v                    v
      +----------------------------------------------+
      | StorageService (Google Cloud Storage)        |
      |  - raw_ads/google_ads/...                     |
      |  - raw_ads/meta/...                           |
      |  - raw_ads/linkedin/...                       |
      |  - raw_ads/reddit/...                         |
      |  - *.enriched.json (normalized payloads)     |
      +----------------------------------------------+
                         |
                         v
      +----------------------------------------------+
      | LLM (OpenAI or Gemini via bigas.llm)         |
      | AD_SUMMARY_PROMPTS registry                    |
      |  - ("google_ads", "ad_analytics")             |
      |  - ("meta", "ad_analytics")                  |
      |  - ("linkedin", "ad_analytics")               |
      |  - ("linkedin", "creative_portfolio")        |
      |  - ("reddit",  "ad_analytics")               |
      |  - ("reddit",  "portfolio")                  |
      |  - ("cross_platform", "budget_analysis")     |
      +----------------------------------------------+
                         |
                         v
               +------------------------+
               | Discord (Marketing)    |
               | - Portfolio reports    |
               | - Segment insights     |
               | - Actionable recs      |
               +------------------------+
```

At a high level:

- **Platform services** (`GoogleAdsService`, `MetaAdsService`, `LinkedInAdsService`, `RedditAdsService`) hide API specifics, authentication, and rate limits. Google Ads uses ADC + `GOOGLE_ADS_DEVELOPER_TOKEN`; smoke-test with `GET /mcp/tools/google_ads_health_check` to list accessible customer IDs before setting `GOOGLE_ADS_CUSTOMER_ID`.
- **Standardized storage** uses `raw_ads/{platform}/{date}/...` for raw reports and matching `.enriched.json` files for normalized, LLM-ready payloads.
- The **Paid Ads Analytics Orchestrator** endpoints handle date ranges, **caching**, and coordinating multi-step jobs (discovery → fetch → enrich → summarize).
- **Summaries** are generated via a shared `AD_SUMMARY_PROMPTS` registry, so each platform + report type gets a consistent, opinionated analysis, including a dedicated prompt for cross-platform budget recommendations (portfolio overview, key segments, underperformers, concrete next steps).
- **Output** is posted to Discord for marketing stakeholders.

## MCP bridge (Streamable HTTP)

The `/mcp` endpoint in `app.py` implements Streamable HTTP MCP for Cursor, Claude, and Grok Bot / Cloud Agents:

- **POST /mcp** accepts JSON-RPC 2.0 requests: `initialize`, `notifications/initialized`, `tools/list`, and `tools/call`. The handler builds the combined tool manifest and, for `tools/call`, dispatches to the corresponding `/mcp/tools/*` route via the Flask test client. Tool responses are returned as MCP result content.
- **GET /mcp** returns `405 Method Not Allowed`. Optional GET SSE is omitted on purpose: a long-lived stream pinned gunicorn's single worker, and Cursor Cloud Agents do not support SSE.
- **GET /.well-known/mcp.json** is public.
- **GET /.well-known/oauth-protected-resource** and **GET /.well-known/oauth-authorization-server** advertise a same-host OAuth 2.1 authorization server (DCR + PKCE). Issuer, resource, and `resource_metadata` follow the request host only when `Host` matches `SERVER_URL`, `DEFAULT_MCP_SERVER_URL`, optional `MCP_PUBLIC_ALLOWED_HOSTS`, or a `*.run.app` Cloud Run hostname; otherwise discovery falls back to `SERVER_URL`. Cursor and cron keep sending the static access key.

Access control (`BIGAS_ACCESS_MODE`, `BIGAS_ACCESS_KEYS`) applies to POST `/mcp` and protected `/mcp/tools/*` routes. Defaults to restricted on Cloud Run and whenever `BIGAS_ENV` is not `local`; `deploy.sh` requires restricted mode and keys. Clients send `X-Bigas-Access-Key`, `Authorization: Bearer <access-key>`, or a Bearer token issued by `/oauth/token` — not URL query parameters. A 401 includes `WWW-Authenticate: Bearer` with a `resource_metadata` pointer.

### Caching (ads reports)

Reports are cached in GCS by a SHA-256 hash of request parameters. Use `"force_refresh": true` in the request body to bypass the cache. Raw and enriched blobs live under `raw_ads/{platform}/{date}/...`; summarize endpoints read from these stored blobs.

## Service layer

### Marketing analytics

- **`GA4Service`**: Google Analytics 4 API interactions and data extraction.
- **LLM-backed analysis**: Marketing (and product) features use the shared `bigas.llm` abstraction (OpenAI or Gemini; model via `LLM_MODEL` or per-feature env such as `BIGAS_CTO_PR_REVIEW_MODEL`). See `bigas/llm/README.md`.
- **`OpenAIService`**: Legacy wrapper for marketing analysis; in practice uses the same LLM abstraction.
- **`TemplateService`**: Template-driven analytics queries, including event analysis templates.
- **`TrendAnalysisService`**: Orchestrates trend analysis and underperforming-page identification.
- **`StorageService`**: Weekly report storage in Google Cloud Storage with enhanced metadata; also `raw_ads/{platform}/{date}/` for ads.
- **`WebScrapingService`**: Fetches and analyzes actual page content for concrete, page-specific CRO recommendations.

### Product

- **`CreateReleaseNotesService`**: Fetches Jira issues by Fix Version and generates customer-facing release notes + comms pack (blog, social drafts). Optional `create_github_release` creates a semver GitHub Release (`vX.Y.Z`) on the mapped product repo; `mark_released` marks the Fix Version released in Jira.
- **`HotfixService` (BIG-42)**: MCP tool `cherry_pick_hotfix` — finds a merged staging PR for a Jira issue and dispatches GitHub Actions `cherry_pick.yml` to cherry-pick onto `main` and open a hotfix PR. Works with Jira and the internal board (`PROJECT_BRANCH_MAPPING`, `BIGAS_PROJECT_ACTIVE_FIX_VERSION`).
- **Staging workflow (BIG-42):** `PROJECT_BRANCH_MAPPING` is a prefix (`VFA:staging` → `staging-0.2.3` when the ticket has that fix version). Implement creates the versioned branch from `main` if missing. Chat-opened PRs against `main` or unversioned `staging` are retargeted to `staging-x.y.z` (created from `main` with the review token if missing). If that branch cannot be created, CTO auto-merge refuses to squash onto `main`. Ticket keys are read from PR title or branch only, not body prose. `prepare deploy` merges that branch only. Soft board lock (`pr_locked`) happens when prepare starts so new tickets cannot join the cut during release-PR review; the GitHub ruleset is applied after the cut is on `main` (when the repository plan allows one). After a successful versioned deploy, newer `staging-*` branches are rebased onto `main` (`rebase_release.yml`; merge API + Cursor on conflict if the workflow is missing). `hotfix` label bypasses staging. Fix versions are assigned when implement starts, when a PR without a key auto-creates a board ticket (versioned feature branch, board default, or lowest unreleased), and again at Final approval if the ticket is still untagged. CTO auto-merge squash uses the PR title plus number so the ticket key lands on `main`.
- **`CreateJiraIssueService`**: MCP tool `create_ticket` (alias `create_jira_issue`) — creates Task/Bug/Feature/Improvement issues on the internal board, or via shared `JiraClient` when Jira is the source. Returns issue key + browse URL. Optional `marketing=true` adds the label `marketing`. Optional `parent_epic_key` links the issue to a known goal Epic; omit it to create a standalone ticket. Optional `status` sets the board column. **`reporter`** and **`assignee`** are structured actors (`{type, id, display_name}`): reporter is stamped from the chat session or gateway token on create; assignee is optional.
- **`UpdateTicketService`**: MCP tool `update_ticket` — sets the board column, replaces the description, assigns an actor, and/or updates labels (`labels`, `add_labels`, `remove_labels`). The internal board returns current `status`, `description`, `labels`, `title`, `summary`, `reporter`, and `assignee`. Jira returns `status`, `description`, `labels`, `title`, and `summary`, including fields this call did not change. Jira re-reads the issue, including labels, after the write.
- **`LookupJiraService`**: MCP tool `lookup_ticket` (alias `lookup_jira`) — read-only lookup of one or more issues (including parent Epic and labels) and/or open Epics in a project. Labels are returned for single and batch lookups. `issue_key` accepts a browse URL, comma-separated keys, or a range (`BIG-15 to BIG-18`). Multi-issue lookups skip the open-Epic dump unless `project_key` is passed, and omit description and comments unless requested. Agents use this for context, then decide whether a new Task belongs under an Epic or should be standalone.
- **`SearchJiraService`**: MCP tool `search_tickets` (alias `search_jira`) — read-only JQL search scoped to portfolio projects. Works on the **internal Bigas board** (subset JQL: project, type, status/statusCategory, text, labels, created/updated/resolved dates) and on Jira Cloud. Use when the user described a filter instead of issue keys. Every specialist and Chief of Staff can call `lookup_ticket`, `search_tickets`, `fetch_github_activity`, and `create_ticket` directly.
- **`TicketClaimService`** (`bigas/tickets/claims.py`): atomic card checkout via Firestore transactions on internal board tickets — `claim_ticket`, `release_ticket`, `heartbeat_ticket` MCP tools (Propose tier), `unclaimed_only` on `search_tickets`, and claim guards on AI column automation. Card roles: **Reporter** created the card; **Owner** (`assignee`, API alias `owner`) drives the pipeline without a lease; **Implementer** (`claimed_by`) holds the exclusive research/plan/implement lock. API `implementer` (and `claimed_by_label`) is set only while that lease is active; an expired `claimed_by` stays on the document until release or takeover. Internal automation takes the Implementer lock as `bigas-internal-worker` and never overwrites Owner; it overtakes leftover Outside Agent leases so Cursor still starts. Outside-agent `update_ticket` and `comment_ticket` set Owner if empty inside the same lock or transaction as the claim check, and do not claim; they return 409 if another Implementer holds the lock. A rejected update rolls back an Owner touch this call just made. Gateway claim tools resolve the caller from `X-Bigas-Actor` or the authenticated gateway agent.
- **`ProactiveGoalEngine` (BIG-12):** `POST /api/agents/evaluate-goals` — Cloud Scheduler webhook that always requires auth (`X-Bigas-Access-Key` / `Authorization: Bearer`, or legacy `CRON_SECRET`). Also invoked immediately when an **Epic** is dragged into an AI column (`jira_status_automation` skips Research/Design/Implement for Epics). Reads Jira Epics in Research / Plan / In Progress including the board names `Research and describe (AI)`, `Design and plan (AI)`, `In Progress (AI)` (`BIGAS_GOAL_EPIC_STATUSES`), gathers Jira + GitHub + GA4 context for In Progress goals, posts a Chief of Staff progress report to Discord/chat, delegates to specialist agents, and creates backlog Tasks via `CreateJiraIssueService` (spam prevention via open-issue list). See README “Proactive Goal Engine”.
- **Board research and design agents:** `Research and describe (AI)` runs a Product tool loop (`search_code`, `read_file`, `list_paths`, `web_search`, then `write_research`). `Design and plan (AI)` runs a CTO tool loop that ends in `write_plan`. Both fall back to the previous one-shot write when the model cannot call tools. Human approval columns are unchanged.
- **`ProgressUpdatesService`**: Jira issues moved to Done in a window → team progress “coach” message (e.g. to Discord).
- **Monday OKR pulse / plan:** `POST /mcp/tools/weekly_okr_pulse` (mechanical scoreboard; scheduler sets `propose_work: false`) and `POST /mcp/tools/weekly_okr_plan` (in-progress loop with `card_cap`). Monthly: `monthly_okr_impact_review` (Done-card verdicts + Firestore learnings) and `monthly_okr_research`. Browser: `/learnings` and `GET/PATCH /api/okr/learnings`. Canonical Cloud Scheduler table: [scheduler.md](scheduler.md).
- **Monday OKR pulse detail:** Pulse builds a mechanical scoreboard from `/objectives` (KR health, expected vs actual pace, stale currents, unlinked Done with sample size, pending `(manual)` gates). Plan/pulse loops may open To Do with a board-wide cap; human gates via `existing_key`; skips Done / already-shipped work; never auto-starts. Opt-in LLM comment (`include_comment: true`) cannot replace counts. Posts to Chief of Staff chat (`DISCORD_WEBHOOK_URL_CHIEF`, fallback product). Chat sessions for Chief, Product, and Marketing inject the same scoreboard as required reading (`bigas/okr/priming.py`).
- **OKR off-pace alerts (BIG-226):** During the in-progress loop (`bigas/okr/engine.py`), measurable KRs get a linear run-rate forecast (`bigas/okr/forecast.py`). The run-rate is skipped until the cycle has started, so a new or future cycle is not flagged. When the projection misses the target and ≤30 days or ≤25% of the cycle remains, Bigas posts an advisory alert (required copy + 1–3 strategic options from `bigas/okr/options.py`) as an Objective comment, in the Monday pulse body, and to `DISCORD_WEBHOOK_URL_PRODUCT` (bigas-pm). Dedup stamps live on KR rows and use the evaluation clock; only those stamps are written back onto the existing KR rows. Objective targets are never auto-changed.
- **Cockpit Goals strip:** when Objectives is enabled (`BIGAS_MODULES` includes `product`, or legacy `BIGAS_FEATURES` includes `objectives`), `GET /api/cockpit` adds a `goals` array (`bigas/okr/strip.py`) — one card per active Objective with primary KR, pace, secondary KRs, top linked cards, and human-blocking work. The React cockpit renders it above **This week** (`frontend/src/components/cockpit/GoalsStrip.jsx`).
- **Cockpit Cards shipped:** the This week tile opens `/cockpit/shipped` (`ShippedDashboard.jsx`). `GET /api/cockpit/shipped` (`bigas/cockpit_shipped_dashboard.py`) rolls up Done / Final approval cards for the last N days (by project, human/AI/unassigned, assignee, reporter, status), daily series, releases in the window, and a filterable feed — same pattern as `/cockpit/spend` and `/cockpit/agents`.
- **Cockpit Agents autonomy:** `/cockpit/agents` includes `autonomy` from `bigas/cockpit_autonomy.py` — readiness (% of post-OKR pipeline steps the project can run without a human) and realized (% of scored events agents drove), per board project with a by-agent breakdown. OKR approval stays a manual gate outside the 100% target. The highlighted pilot is `BIGAS_AUTONOMY_PILOT` when set; daily plan readiness follows `BIGAS_DAILY_AUTONOMY_PLAN`. Gateway run receipts are read newest-first in pages until they fall outside the window or a page cap is hit. Hitting the cap sets `autonomy.truncated` so the Agents page warns that Observed work by AI and Autonomy may be low.
- **Module manifests and `BIGAS_MODULES`:** each area ships a `bigas/modules/<name>/module.yaml` (blueprints, tools, agents, `requires`). `create_app()` registers only enabled modules (plus dependencies). `GET /api/auth/config` returns `modules` for the SPA; MCP manifest and chat agents follow the same filter (`bigas/modules/bootstrap.py`, `bigas/features.py`).
- **Cockpit heartbeats:** `bigas/heartbeats.py` defines OKR/eval scheduler job ids; module `schedules:` in `bigas/modules/*/module.yaml` drive both the built-in scheduler (`BIGAS_SCHEDULER=internal`, `bigas/scheduler/`) and external cron. The in-process scheduler waits until the loopback port accepts connections, then catches up missed minutes inside the last hour. Handlers record runs in `heartbeats` via `bigas/heartbeats_store.py`. `GET /api/cockpit/heartbeats` (any signed-in chat user) merges those rows with gateway agents that have `heartbeat_interval_sec`. Turning a job on or off (`POST /api/cockpit/heartbeats/<job_id>/toggle`) stays admin-only when `CHAT_ADMIN_EMAILS` is set. Missed runs surface in the cockpit **Needs you** payload (`kind: heartbeat`). Cron expressions that restrict both day-of-month and day-of-week match if either field matches.
- **`XPostsService`**: last N days of git activity → LLM-filtered X draft stored in GCS (`x_drafts/`) → Discord Approve/Decline. Publishing uses the X notification provider (`bigas/providers/notifications/x.py`).

### CTO

- PR review flow: GitHub PR diff → CTO tool loop (`read_file` / `search_code`, then `write_review`) → single comment posted/updated on the PR via GitHub API (marker-based updates to avoid spam). If the model cannot call tools, Bigas falls back to the previous one-shot review. The shared system prompt stays generic; repo-specific false-positive rules are appended only for the target repository. See `docs/cto-pr-review.md`.
- **Automated MCP QA (BIG-5):** `POST /mcp/tools/run_qa` accepts a diff and target MCP URL. A QA agent lists tools, calls the ones the diff affects, and evaluates each result. Destructive and slow tools stay blocked. If the model cannot call tools, Bigas falls back to plan → execute → evaluate. Excellent runs post a brief summary to `DISCORD_WEBHOOK_URL_QA`. Improvements are stored under `qa_drafts/` in GCS with signed Approve/Decline links at `/api/qa-proposals/*` (same HMAC pattern as X posts). Approve creates a Jira issue in `JIRA_CTO_PROJECT_KEY`; new-feature suggestions create issues in `JIRA_PM_PROJECT_KEY` and notify `DISCORD_WEBHOOK_URL_PRODUCT`. Optional trigger: `.github/workflows/qa_agent.yml` when `BIGAS_QA_ENABLED=true`.

### DevOps (BIG-7)

- **Pre-flight risk check:** `POST /mcp/tools/check_deployment_risk` compares git refs (latest `deploy-backend-*` / `deploy-web-*` / `deploy-app-*` tags → default branch by default; never silent `main → main` when no prod version exists) and flags database migrations, dependency lockfiles, and deploy/infrastructure config changes. Medium/high results also include an AI `risk_rationale` (plus per-file match reasons) so confirm prompts explain *why* risk is elevated, not only that a path looked like secrets. DevOps chat runs a pipeline that posts pre-check → deploy → post-check progress in the thread.
- **Deploy trigger:** `POST /mcp/tools/trigger_deployment` dispatches GitHub Actions workflows configured in `BIGAS_DEPLOY_WORKFLOW_MAP`. VFA uses `deploy-backend.yml` + `deploy-web.yml` on the product repo. BIG dispatches `deploy.yml` on `mckort/bigas` (Cloud Run). AURA dispatches `deploy.yml` and `eas-preview-ios.yml` on `mckort/auralearn` (Cloud Run, default branch `master`). `eas-preview-ios.yml` only queues an iOS preview build when `mobile/` changed. GPWW/FYDA/REM/MYL/FRI/POF dispatch `deploy.yml` on `BIGAS_DEPLOY_REPO_MAP` (the VM infra repo, default `mckort/gcp-single-vm-webstack` for FRI and POF in code) on the infra default branch and pass `site` plus product `ref` so only that app is pulled at the requested branch. POF passes `site=pass-or-fund`. Requires `GITHUB_TOKEN` with Actions write access and `workflow_dispatch` on target workflows.
- **Cockpit Next deploy baseline:** after a clean Bigas deploy of the production branch, that SHA is stored (`bigas/deploy_baseline_store.py`) and `GET /api/cockpit?part=freshness` compares it to the production branch. Staging, preview, and versioned refs are not stored. A cross-repo deploy stores the product repo's ref, not the dispatch workflow SHA. Preview workflows whose name contains `eas-preview` are not the baseline. A deploy started in GitHub Actions does not move the stored SHA until Bigas finishes another production deploy. A stored SHA that cannot be compared, or that belongs to a different repo, falls back to listing workflow runs. Versioned production cards use this deploy compare first, so commits already on `main`/`master` still show under Next deploy after Prepare deploy or a direct push. They list `staging-<version>` commits only when production already matches the last deploy.
- **Status & health:** `POST /mcp/tools/get_deployment_status` polls a workflow run by ID; `POST /mcp/tools/check_website_health` performs an HTTP GET against the live site URL.
- **Cloudflare edge:** `get_cloudflare_crawler_policy`, `check_crawler_access`, and `update_cloudflare_crawler_policy` read or change Bot Management AI crawler settings for portfolio sites (`cloudflare.zone_id` in `bigas.portfolio.yaml`; `CLOUDFLARE_API_TOKEN` on the server). Updates use the gateway approval queue for outside agents.
- **Self-healing CI/CD (BIG-10):** `POST /mcp/tools/github_workflow_run` accepts GitHub `workflow_run` webhooks (completed + failure only). Ignores branches named `bigas-hotfix/*`. Background job fetches failed job logs via `fetch_github_action_logs` (run log zip when under `BIGAS_CI_LOG_ZIP_MAX_BYTES`, else per-job logs), loads commit diff, and runs a DevOps tool loop (`read_file`, `search_code`, then `create_github_pr` or `skip_fix`). If the model cannot call tools, Bigas falls back to the previous one-shot JSON action. Poll async jobs via `POST /mcp/tools/self_healing_ci_job`. Controlled by `ENABLE_SELF_HEALING_CI` (default on). Webhook auth via `GITHUB_WEBHOOK_SECRET` or `JIRA_AUTOMATION_WEBHOOK_SECRET` (`X-Hub-Signature-256` or `X-Bigas-Webhook-Secret`).
- **Chat deploy pipeline:** `bigas/resources/devops/pipeline.py` posts progress messages into the thread and returns `messages` in the chat API response so the UI can render intermediate steps without a full reload. After post-check, pipeline progress messages are marked `metadata.status=complete`. If a workflow fails (not cancelled/skipped), the pipeline fetches failed job logs, posts a diagnosis, and launches a CTO Cursor cloud agent (`fix_failed_deployment` / `launch_failed_deploy_fix`) to open a fix PR. Deploy confirmation state (`pending_deploy` on the thread) is cleared when the user sends an unrelated message. Post-deploy polling is **client-driven**: the thread stores `pending_deploy_poll` after trigger, and the chat UI calls `POST /api/chat/threads/{thread_id}/deploy-poll` every ~20s until GitHub Actions runs finish and health checks are posted (survives Cloud Run scale-to-zero).
- **Prepare deploy (versioned):** `bigas/resources/devops/prepare.py` handles `prepare deploy PROJECT VERSION` and the composer shortcut (`GET /api/chat/projects`). It soft-locks the cut for new PRs (`pr_locked`, no GitHub ruleset yet) as soon as prepare starts, compares the versioned feature branch (`staging-0.2.3`) to production, always posts why a release PR is or is not opened, opens or reuses a PR (cut ticket keys in title/body/squash commit), runs CTO review + autofix, and merges onto `main`. Once the cut is on `main`, it applies `lock_released_feature_branch` (idempotent for `pr_locked`) without closing the board release. When the inline review has leftover Minor, prepare launches up to two nits-only autofix rounds; leftover nits after those rounds or the five-round cap are accepted and the release PR can merge. If Actions later refreshes the marked comment to a fully clean review, `/deploy-poll` can still merge from `wait_actions_review`. Then it reports board tickets on that release (Done and Final approval are in the cut), reconciles those keys against commits from prod deploy tags → `main`, posts what `yes` will deploy, and runs `check_deployment_risk`. If the merge was skipped, cut tickets are missing from the prod→`main` git range, and there are no shipping commits (prod equals `main`), it stops instead of asking to deploy. When `main` is ahead of prod it still asks, with the usual missing-from-git warning. Otherwise it always asks before deploying `main` (even when risk is low and the cut matches git), and calls out leftover open tickets, cut tickets missing from git, or extra commits without a ticket on that version. A **yes** after prepare always starts that cut's deploy (leftover `pending_release_notes` from an earlier version are cleared and cannot steal the confirm). Progress posts Actions run links, then each workflow as it finishes, then post-check. Social/blog drafts are offered only after workflows are green and site health is ok, using the cut version from the poll. A successful versioned deploy closes the board release with `create_next_if_missing=False` (carry-forward only leftover open cards — Final approval stays on the cut), posts `create_release_notes`, and can store an X Approve/Decline draft from the generated copy. `pending_prepare_poll` and `pending_release_notes` live on the thread; the same `/deploy-poll` endpoint advances the PR wait.
- **Staging environments:** Customer-specific staging rehearsal (for example GPW) lives in the `gpw_staging` private plugin (`BIGAS_PLUGINS_PATH`). It handles `prepare staging`, `update staging`, `teardown staging`, and staging-backed `prepare deploy <PROJECT>` for portfolio staging specs (override or extend with `BIGAS_STAGING_ENV_MAP`). This is separate from versioned `prepare deploy PROJECT VERSION`. Core exposes `bigas.plugins.gpw` so chat and cockpit degrade gracefully when the plugin is absent. See [extending.md](extending.md).
- **Chat agent:** DevOps specialist in `bigas/chat/db.py` with tools routed via `bigas/agents/chief_of_staff.py`.

### Provider registry

- Concrete providers live under `bigas/providers/**` and implement the relevant base classes (see `bigas/providers/*/base.py`).
- `bigas/registry.py` discovers active providers at startup and exposes them via `GET /mcp/providers`.
- New providers can usually be added by adding a module under `bigas/providers/...` and setting the required env vars. See [CONTRIBUTING.md](../CONTRIBUTING.md), [extending.md](extending.md), and the archived [DESIGN_SPEC.md](archive/DESIGN_SPEC.md).

## Data flow (marketing)

1. **Weekly reports**: Generated with GA4 data and stored in GCS.
2. **Page performance analysis**: Underperforming pages (conversions and events) → URLs extracted from GA4.
3. **Web scraping**: Actual page content (titles, CTAs, H1 tags) fetched for concrete recommendations.
4. **AI marketing analysis**: Executive summary and structured recommendations (e.g. 7 questions) via the configured LLM.
5. **Discord**: Structured reports with summaries and recommendations.
6. **Metadata**: Timestamps and report structure stored for organization and cleanup.
7. **Cleanup**: `POST /mcp/tools/cleanup_old_reports` removes stale data to manage storage costs. The job cleans up:
   - Weekly analytics reports (`weekly_reports/`, default 30 days)
   - Raw ads API data (`raw_ads/`, default 30 days)
   - X post drafts (`x_drafts/`, default 48 hours TTL)
   - **Social post queue** (`bigas_social_posts` / `bigas_social_schedules` in Firestore, or in-memory locally): version-controlled catalogs in `data/social_post_catalogs/`, UI at `/social-posts`, cockpit summary at `GET /api/cockpit/marketing`, publish via `POST /mcp/tools/post_scheduled_social` (scheduler auth). Publish claims each due row as `publishing` before the X call so overlapping scheduler runs do not double-post, and skips rows whose `scheduled_at` is missing or invalid. Image attachments are PNG, JPEG, or a single GIF (X does not accept WebP, or a GIF mixed with other media). Optional alt text is sent as media metadata when the post publishes. Images cannot be added or removed while a post is `publishing` or `posted`. A non-dry-run publish also deletes posted, failed, cancelled, and publishing rows whose status change is older than 7 days. Listing the queue and the cockpit summary do not delete rows, and a dry run does not either. Weekly **approve-and-post** drafts (`generate_weekly_x_post`) stay separate from this queue.
   - QA proposal drafts (`qa_drafts/`, default 72 hours TTL)
   - Eval reports (`eval/`, default 90 days)
   - Ticket attachments (`ticket_attachments/`, default 90 days)
   - Chat attachments (`chat_attachments/`, default 90 days)
   - Old chat messages (Firestore `messages`, default 7 days, at most 20 batches per run; the next scheduled run deletes any remainder)

## Secret Manager (optional)

On Cloud Run, `deploy.sh` mounts manifest secrets with `--set-secrets NAME=NAME:latest` when that secret already has a latest version in Secret Manager. A name that has a value in the deploy env but no Secret Manager version stays a plain env var, so a missing secret cannot block traffic. Sync values and per-secret IAM with `python scripts/sync_env_to_secret_manager.py` before deploy when you want those names mounted as secrets. When `SECRET_MANAGER=true` on other hosts, the app loads env vars listed in `SECRET_MANAGER_SECRET_NAMES` from Google Secret Manager at startup (one secret per name; payload = plain value). Bootstrap vars (e.g. `GOOGLE_PROJECT_ID`, `GOOGLE_SERVICE_ACCOUNT_EMAIL`) stay in `.env`. To trim unused version storage (dry-run by default), run `python scripts/prune_secret_versions.py --project PROJECT_ID`; pass `--execute` only after reviewing the planned destroys.

Env declarations live in `bigas/modules/*/module.yaml`. `python scripts/gen_env.py` regenerates `env.example`, `docs/reference/env.md`, and `scripts/deploy_vars.sh` (sourced by `deploy.sh` for Cloud Run env var names and secret lists). CI runs `python scripts/gen_env.py --check` so manifests and generated files stay aligned.

## Chat web interface (BIG-6)

The chat UI is a React SPA (`frontend/`) served from `frontend/dist` at `/`. Flask exposes REST endpoints under `/api/*` in `bigas/resources/chat/endpoints.py`.

```text
+-------------+     Firebase Auth (prod)     +------------------+
|  Browser    | --------------------------> |  /api/auth/*     |
|  React SPA  |     poll messages/feed      |  /api/chat/*     |
+-------------+ --------------------------> |  /api/feed       |
             |                               +------------------+
             |                                        |
             v                                        v
                                    +----------------------------+
                                    | Firestore or in-memory     |
                                    | (users, threads, messages, |
                                    |  agent_configs, activity)  |
                                    +----------------------------+
                                             ^
                                             | mirror
                                    +----------------------------+
                                    | discord_webhook.py         |
                                    | (existing Discord posts)   |
                                    +----------------------------+
```

- **Chief of Staff** (`bigas/agents/chief_of_staff.py`): uses `get_llm_client(feature="chat")` with native function calling (Gemini and OpenAI). Falls back to a JSON action loop if the provider rejects tools. Up to 10 tool rounds (`MAX_AGENT_TOOL_ROUNDS`). The user sees only the final answer; tool dumps are not posted as the reply.
  
  **Reasoning-based approach**: All agents have access to all tools. The model reasons about which tools to use and when to involve specialists based on the task context, rather than hardcoded routing rules. Specialists are involved via `consult_specialist` when their domain expertise would genuinely improve the outcome. System prompts emphasize step-by-step reasoning and principled decision-making over rigid rules.
- **Async callbacks**: sub-agents (or background jobs) POST to `/api/chat/callback` with `thread_id` to append results; the UI polls `GET /api/chat/threads/<id>/messages`.
- **Unread indicators**: the SPA polls `GET /api/chat/threads` every ~20s. Threads store `last_message_role` and `last_incoming_at` (set only for non-user messages). The UI compares that to a per-agent `lastOpenedAt` in `localStorage` (synced across tabs via `BroadcastChannel`) and shows a dot until the agent is opened. User messages do not set `last_incoming_at`, so typing in one tab does not mark another tab unread.
- **Discord → chat**: `post_to_discord` / `post_long_to_discord` in `discord_webhook.py` mirror each notification to the matching specialist thread (and the activity feed) via `mirror_discord_message`. Mapping is by `chat_agent_id` or webhook env (`_PRODUCT` → Product Manager, `_CTO`/`_QA` → CTO, `_MARKETING` → Marketing Analyst, `_DEVOPS` → DevOps, `_CHIEF` → Chief of Staff). Long Discord posts become one chat message (not one per chunk). Discord “on its way…” pings are not mirrored to chat. `mirror_thread=False` keeps the activity-feed card without posting into the specialist thread (used for CTO PR review, autofix, Ready to merge, Final approval, and auto-merge cards). `CHAT_ENABLED=false` skips thread posts.
- **Firestore read cache** (`bigas/firestore_cache.py`, `cfo-saving-id: optimize-firestore-reads`): per-process TTL caching for hot document reads on the agent gateway (`bigas/gateway/store.py`) and internal board (`bigas/tickets/store.py` — ticket, board, and list queries). Writes invalidate affected keys; gateway service keeps a short in-memory layer for token resolution.
- **Gateway run receipts** (`bigas/gateway/receipts.py`): MCP tool calls from outside agents are grouped into runs (card claim → outcome such as PR/status/`claim released`, or ad-hoc). Idle runs time out after 15 minutes unless an operate approval is pending. Summaries persist in `gateway_agent_runs` for one year; per-tool audit rows stay on `gateway_audit` for 7 days. Cockpit and card APIs expose `GET /api/agent-runs` and `GET /api/tickets/by-key/<key>/agent-runs`. Firestore lists order by `started_at` descending; the composite indexes for `agent_id`, `card_id`, `status`, `outcome`, and the combined filters are in `firestore.indexes.json`.
- **Gateway audit log** (`bigas/gateway/audit_api.py`): Cockpit lists `gateway_audit` with cursor pagination. One agent is that agent's subcollection; every agent is one collection-group query. Both order by `ts` then `id` and keep reading until the page is full, the log ends, or five batches (1,500 rows) have been scanned. A short page can still include `next_cursor` on the last row scanned so the client continues. A malformed cursor is HTTP 400. Those indexes are in `firestore.indexes.json`.
- **Storage**: `bigas/storage/` provides `DocumentStore` + `FileStore` with SQLite/local disk (default via `BIGAS_STORAGE=sqlite` and `BIGAS_DATA_DIR`), Firestore/GCS (`BIGAS_STORAGE=firestore`), or memory (tests). `bigas/storage_mode.py` resolves the backend; tickets, chat, and gateway read/write through `get_storage().documents` unless Firestore legacy store classes are selected. Unrecognized modes raise `StorageInitializationError`; Firestore without credentials fails at startup (no silent fallback). `scripts/storage_sync.py` copies documents and files between Firestore/GCS and SQLite/disk. Firestore keeps `gateway_audit` in per-agent subcollections (`gateway_agents/{agent_id}/gateway_audit`); the sync reads those into SQLite's top-level `gateway_audit` collection and writes them back under the agent subcollection. SQLite on Cloud Run (`K_SERVICE` set) is doctor-warned as single-instance only. `/api/cockpit` exposes `storage_backend`. The chat screen loads the last hour. `GET ?latest=5` loads the five newest messages when that hour is empty. The model still receives the last 10 turns. In-memory activity is capped at 500 events. The weekly `POST /mcp/tools/cleanup_old_activity` job deletes activity events and chat messages older than 7 days (every agent), at most 20 batches per collection per run. Deploy the composite indexes in `firestore.indexes.json` (`messages` on `thread_id` + `created_at`, both directions) so those reads stay bounded.
- **Auth**: `bigas/chat/auth.py` plus `bigas/auth/*` when `CHAT_AUTH_MODE=local`. Modes: `dev` (shared dev token, local machine only), `local` (scrypt password hashes in document storage, server-side sessions in `auth_sessions`, signed HttpOnly cookies, CSRF on cookie-backed writes, login rate limits), or `firebase` (Firebase JWT). `CHAT_ADMIN_EMAILS` is required at startup in Firebase and local modes; local mode also requires `BIGAS_SESSION_SECRET`. Leave `CHAT_AUTH_MODE` empty to auto-detect (`dev` on a local machine, `firebase` when Firebase is configured). Bootstrap passwords with `python -m bigas auth set-password <email>`. Chat access in Firebase mode is limited to `CHAT_ALLOWED_EMAILS` (set `*` for open chat; otherwise falls back to `CHAT_ADMIN_EMAILS` when unset). Local mode only allows emails in `CHAT_ADMIN_EMAILS`, including `GET /api/auth/session`. The session cookie is `Secure` on Cloud Run, when `BIGAS_ENV` is not local/test, and on HTTPS requests (`X-Forwarded-Proto`). Login rate limits use `request.remote_addr` after `ProxyFix` (trusted hop only). The browser SPA does not persist the session token. A daily `POST /tasks/auth/prune-expired` job deletes expired `auth_sessions` and stale `auth_rate_limits` rows. Agent config updates require an email listed in `CHAT_ADMIN_EMAILS`.
- **Starter prompts (BIG-14)**: when the last hour of a thread is empty, the chat UI shows clickable example prompts (e.g. summarize PRs, draft a tweet, GA4 traffic). If older messages still exist, that empty state also offers “Get 5 latest messages”. Clicking a prompt sends it immediately.

## Email ingest (BIG-9)

Chief of Staff inbox triage via IMAP polling (Migadu-compatible):

```text
Cloud Scheduler (nightly) --> POST /api/v1/providers/email/sync
                                      |
                                      v
                            bigas/providers/email/imap.py
                            (fetch UNSEEN, mark read / move)
                                      |
                                      v
                            bigas/agents/email_processor.py
                            (spam filter + action proposals;
                             chat shows original body)
                                      |
                                      v
                            Chief of Staff chat thread (Firestore)
                                      |
                                      v
                            React chat UI — literal mail, editable draft, Send
                            POST /api/v1/chat/proposals/<id>/approve|reject
                            (draft_reply sends via SMTP)
```

- **Provider**: `ImapEmailProvider` under `bigas/providers/email/`; registered in `bigas/registry.py` when `BIGAS_EMAIL_IMAP_*` env vars are set.
- **Sync endpoint**: `bigas/resources/email/endpoints.py` — secured by `BIGAS_ACCESS_KEYS` when access mode is restricted (same pattern as `/mcp/tools/*`).
- **Proposals**: assistant messages carry `metadata.type=action_proposal` with `actions[]` (`delegate`, `tool`, or `draft_reply`). `draft_reply` is sent via SMTP after the human edits and clicks Send; other approvals execute via `execute_proposal_action()`. Rejections update metadata only.
- **Target thread**: `BIGAS_EMAIL_SYNC_USER_EMAIL` / `CHAT_ADMIN_EMAILS` → user's most recent Chief thread (`get_or_create_chief_thread`).

## Outbound marketing email (BIG-111, optional)

When `ENABLE_OUTBOUND_EMAIL=true`, founders configure **per-board SMTP** (Gmail App Password or custom SMTP) and run personalized outreach from Settings → **Marketing email outreach**. The Marketing Analyst can draft copy via MCP (`draft_marketing_email`, `preview_marketing_email`, `list_board_recipients`); **bulk send is human-confirmed in the UI** only.

```text
Settings UI / REST  -->  bigas/resources/email/outbound_endpoints.py
MCP (Marketing)     -->  /mcp/tools/draft_marketing_email (no direct send tool)
                              |
                              v
                    bigas/resources/email/outbound_store.py
                    (board settings, CSV recipients, drafts, campaigns)
                              |
                              v
                    bigas/providers/email/smtp_provider.py
                    (STARTTLS/SSL, RFC headers, paced background send)
```

- **Credentials**: SMTP password stored encrypted/obfuscated at rest (`BOARD_EMAIL_SECRET` or first `BIGAS_ACCESS_KEYS` entry).
- **Templates**: plain text with `{{first_name}}` / `{first_name}` substitution (`bigas/providers/email/templates.py`).
- **Pacing**: `OUTBOUND_EMAIL_SEND_DELAY_SECONDS` between recipients; per-recipient status on the campaign record.

## AI Model Evaluation Engine (BIG-57)

Modular eval under `bigas/eval/` discovers flagship models, runs YAML **eval packs**, scores outputs with LLM-as-a-judge, and stores artifacts in Bigas GCS only.

```text
Cloud Scheduler / CLI
        |
        v
POST /tasks/eval/<pack_id>  (auth: X-Bigas-Access-Key or CRON_SECRET)
        |
        v
EvalRunner → PackEvaluator.run(fixture, model)
        |              |
        |              +--> pack prompts (inline, or optional prompt_from)
        |              +--> optional research.provider: web (fixture URL + Tavily)
        |              +--> Bigas LLM complete (OpenAI / Gemini / Anthropic)
        v
LLMJudge → ranking.json + report.html → GCS + signed link in PM chat + Discord
```

- **Packs** (`eval/*.pack.yaml` plus optional `plugins/*/packs/`): fixtures, steps, optional web research, judge rubric, optional `baseline_model`. Core ships `okr-goal-loop`; instance packs (for example `vfa-living-analysis`) load from plugins.
- **Scoring**: two different-family judges (mean + per-judge scores), weighted subscores, then mechanical penalty. Reports list judges and rubric at the top.
- **Discovery** (`discover.py`): current flagship reasoning models from official overview pages (Anthropic, OpenAI, Gemini). At most two per provider; Tavily only if a page fetch fails. The pack/env production baseline is always included.
- **Registry** (`registry.py`): catalogs for id confirmation, pricing estimates, champion/eliminated state in `model_eval_state.json`.
- **Readable reports**: `GET /eval/reports/<use_case>/<run_id>?token=` (HMAC) renders stored HTML; `ranking.json` stays machine-readable.
- **Isolation**: fixtures reject `workspaceId` / `companyId`; no writes to product customer workspaces.
- **Scheduling**: module manifest rows such as `POST /tasks/eval/okr-goal-loop` (monthly) plus optional plugin schedules (for example VFA living analysis on `bigas.me`).
