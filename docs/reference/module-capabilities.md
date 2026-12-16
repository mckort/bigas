## Add capabilities based on your needs

Quickstart is chat plus Bigas's **own board** at `/board` and Objectives at `/objectives`. You do not need Jira — or any other SaaS — to start. Everything below is optional. Add **one** step, restart (`docker compose up`), try the prompt, then the next. Re-run `python scripts/setup.py` or paste the keys into `.env`.

**The board:** `/board` is the default work surface (set automatically when Jira env vars are unset). Connect Jira later only if you already run Jira and want Bigas to drive that board instead (`JIRA_*` plus `USE_INTERNAL_BOARD=false`). Same columns, same drag-to-AI loop, either way.

### 1. Development workflow

**Value:** Cards on `/board` become pull requests. The CTO reviews diffs, can loop autofix, and can open a hotfix when CI fails. You stay the merge gate.

**Need:**

- `GITHUB_TOKEN` — repo read/write (PR comments; implement fallback)
- `CURSOR_API_KEY` — drag a card to **In Progress (AI)** and get a PR
- In the product repo: run [`scripts/connect_repo.py`](../setup/connect-github-repo.md), which adds [`docs/pr-review.caller.yml`](../pr-review.caller.yml) and sets `BIGAS_URL` + `BIGAS_API_KEY`

**Optional:** `DISCORD_WEBHOOK_URL_CTO`. Map a board project to a repo with `BIGAS_JIRA_PROJECT_REPO_MAP` when you have more than one repo (the name is historical — it works for the internal board too). Examples: [Friman investments (FRI)](../friman-investments-board.md), [AuraLearn (AURA)](../auralearn-board.md), [Pass or Fund (POF)](../pass-or-fund-board.md).

**Try:** open a PR, or on `/board` write a short Brief and drag to **In Progress (AI)**. In the CTO thread: *"Summarize my open PRs and flag blockers."*

Details: [Jira card to merged PR](../walkthroughs/jira-card-to-merged-pr.md), [PR to ready to merge](../walkthroughs/pr-to-ready-to-merge.md).

**Later:** DevOps — `BIGAS_DEPLOY_WORKFLOW_MAP` so chat can trigger the same GitHub Actions deploy you already run by hand.

**Cloudflare (optional):** For sites whose `robots.txt` is managed at the edge, set `cloudflare.zone_id` on the project in `bigas.portfolio.yaml` and `CLOUDFLARE_API_TOKEN` on Bigas. Outside agents use `get_cloudflare_crawler_policy`, `check_crawler_access`, and `update_cloudflare_crawler_policy` through the gateway ([agent-gateway.md](../agent-gateway.md)).

### 2. CPO — product direction

**Value:** The quarter has a scoreboard. You name the Objective; Key Results hold the numbers; board cards link to a KR. The Product Manager researches, plans, writes progress updates and release notes. Agents do not start work because a KR is red — you still drag.

**Need:** step 1 (so planned work can ship). `/objectives` and `/board` already work after quickstart — **no extra key, and no Jira**, for the native board.

**Optional:**

- `DISCORD_WEBHOOK_URL_PRODUCT` — research, progress, release notes
- `BIGAS_PROJECT_ACTIVE_FIX_VERSION` — auto-assign a version on implement (internal board)
- Jira (`JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, `JIRA_PROJECT_KEY`) — **only if you already use Jira** and want that board instead of `/board`

**Try:** open `/objectives`, write the quarter in plain language, drag to **Research and describe (AI)**. In the Product thread: *"What should we ship this week to move the KRs?"*

Details: [quarterly Objective to shipped work](../walkthroughs/quarterly-objective-to-shipped-work.md).

### 3. Marketing

**Value:** A weekly read on the site — traffic, pages that are dying, and (if you add ads) spend across Google, Meta, LinkedIn, and Reddit — in the Marketing Analyst thread instead of four dashboards.

**Need:**

- `GA4_PROPERTY_ID`
- `GOOGLE_PROJECT_ID`
- `GOOGLE_SERVICE_ACCOUNT_EMAIL` with **Marketer** on that GA4 property

**Optional:** `DISCORD_WEBHOOK_URL_MARKETING`. Ad platforms for cross-platform spend (see below). `TARGET_KEYWORDS` for SEO. `X_ACCOUNTS` + credentials for approve/decline drafts.

**Google Ads (optional):** set `GOOGLE_ADS_DEVELOPER_TOKEN` and `GOOGLE_ADS_CUSTOMER_ID`. Auth is ADC — the Cloud Run service account (or your local `gcloud` user) must be invited into the Ads account or MCC. If you query a client account under a manager, also set `GOOGLE_ADS_LOGIN_CUSTOMER_ID`. Smoke-test with `GET /mcp/tools/google_ads_health_check` (lists accessible customer IDs). Then ask Marketing: *"Run a Google Ads portfolio report"* or *"Show Google Ads recommendations"*.

**Try:** in the Marketing thread: *"How did the site do last week?"* Then: *"Run a cross-platform marketing analysis"* once ads are connected.

Details: [GA4 setup](ga4-setup.md).

### 4. Finance

**Value:** One weekly briefing of AI and cloud spend — list-price vs invoice, week-over-week, top drivers — from the CFO. You see whether Cursor, the LLM, and GCP are worth it before the bill surprises you.

**Need:** `BIGAS_USAGE_PROVIDERS` listing the sources you actually have. After step 1 the cheap start is `cursor` (same `CURSOR_API_KEY`).

**Then add, when you have them:**

- `llm_logs` — Cloud Logging `event: llm_usage` (needs GCP)
- `gcp_billing` — BigQuery billing export
- `tavily` — if that product is in the portfolio

**Optional:** `DISCORD_WEBHOOK_URL_CFO` (the report always lands in the CFO thread).

**Try:** in the CFO thread: *"What did we spend on AI last week?"*

Details: [docs/cto-ai-usage.md](../cto-ai-usage.md).

### 5. Model evaluation

**Value:** Rank flagship models (OpenAI, Anthropic, Gemini) on YAML eval packs. Core ships the OKR goal-loop pack; instance-specific packs (for example VC Field Assistant) load from private [plugins](../extending.md). Results go to the Product Manager thread and Discord.

**Need:** the same LLM keys you already use (`OPENAI_API_KEY` / `GEMINI_API_KEY` / `ANTHROPIC_API_KEY`). Optional `TAVILY_API_KEY` (or `EVAL_TAVILY_API_KEY`) if a pack step searches the web.

**How:** drop a YAML file in `eval/*.pack.yaml`. Bigas runs the models. A pack may fetch a public URL and optionally web-search on a step — that is Bigas-side research, not an API in your product. The VFA pack scores the **prompt suite + Bigas web research**, not VFA's full citation backend.

**Try:** `python scripts/run_eval.py --pack okr-goal-loop --dry-run`

Details: [eval/README.md](../../eval/README.md), [API and scheduler — model eval](api-and-scheduler.md#ai-model-evaluation-engine-cloud-scheduler).

---
