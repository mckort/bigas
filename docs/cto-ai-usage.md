# Bigas AI usage (Cursor + LLM logs)

List-price visibility for Bigas AI spend plus GCP invoice line items and Tavily:

1. **Per Cursor cloud agent** — Autofix (`Bigas autofix …` → feature `cto_autofix`) and board Implement (`Bigas implement …` → `cto_implement`) appear in usage totals. Discord still includes the estimate when `autofix_followup` finalizes.
2. **Per LLM call** — `get_llm_client()` wraps the provider client and emits `event: llm_usage` (chat, PR review, marketing, Jira, …).
3. **Historical / weekly** — modular `UsageProvider`s fetch the last N days without a local event store. Cloud Scheduler (`bigas-cto-ai-usage-weekly`, Sunday 16:00) posts numbers + LLM analysis to the **CFO** chat thread.

Estimates are **operational only**, not invoices. Gemini thinking is billed as output: when `total_tokens` is present, billed output is `total − prompt` (same rule as VC Field Assistant), so Pro PR-review is not undercounted. `gcp_billing` is the Cloud Billing export (invoice, ~1 day lag). Tavily is VCFA Firestore list-price, not GCP.

## Providers

Registered under domain `usage` (see `GET /mcp/providers`). **None are on by default.** List the names you want in `BIGAS_USAGE_PROVIDERS` (comma-separated). Omit it and the weekly report runs with no cost sources.

| Provider | Source | Also needs |
|---|---|---|
| `cursor` | Cursor Cloud Agents API (`List Agents` + `/usage`) | `CURSOR_API_KEY` |
| `llm_logs` | Cloud Logging lines with `event: llm_usage` | Home project + `vcfieldassistant` + `auralearn-491309` + `multiple-websites-491407` (override with `BIGAS_LLM_USAGE_PROJECTS`). Runtime SA (`bigas-run`) needs `roles/logging.viewer` on **each** scanned project. One failing project no longer drops the others. |
| `gcp_billing` | Cloud Billing export in BigQuery (`gcp_billing` dataset) | Same spend project filter as `llm_logs`. Runtime SA needs `bigquery.jobUser` on the home project + dataset read on each export host. Bigas/VCFA bill on **Firebase Payment** (`011097-9C6611-22F8ED`) → `bigas-503008.gcp_billing`. Shared VM / AuraLearn bill on **My Billing Account** (`015106-B9A502-8317B4`) → export to `multiple-websites-491407.gcp_billing` ([Billing export](https://console.cloud.google.com/billing/015106-B9A502-8317B4/export?project=multiple-websites-491407)). Bigas unions one export table per billing account under `BIGAS_GCP_BILLING_PROJECTS` (default: home + `multiple-websites-491407`; standard `gcp_billing_export_v1_*`, or the resource-level table only when the standard export is absent, so the two are not added together). A single `BIGAS_BILLING_ACCOUNT` filters only the home project's export, so an existing id such as `011097-9C6611-22F8ED` still includes Shared VM (`015106-B9A502-8317B4`). Two or more accounts filter every export project; include `015106-B9A502-8317B4` in that CSV or Shared VM tables are skipped. EU dataset backfills current + previous month. The export `cost` column is billing-account currency (SEK here); Bigas divides by `currency_conversion_rate` and reports USD. Gemini on the invoice is `gcp.gemini_invoice` — do not add it to `llm_logs`. Cockpit labels the LLM/Cursor/Tavily estimate **AI costs** (not “list price”); GCP invoice stays separate. |
| `tavily` | VCFA Firestore `aiUsageDaily` shards (`byProvider.tavily` / `tavily.*` features) | `BIGAS_TAVILY_USAGE_PROJECT` (default `vcfieldassistant`). Runtime SA needs `roles/datastore.viewer` on that project. |

To add another system, drop a `UsageProvider` subclass in `bigas/providers/usage/` and list its `name` in `BIGAS_USAGE_PROVIDERS`. See [architecture.md](architecture.md) (usage providers) and [module capabilities — Finance](reference/module-capabilities.md#4-finance).

Adding Claude (or any LLM) later usually needs **no new history provider** if calls go through `bigas.llm` (`get_llm_client`) and emit `event: llm_usage` structured logs. VC Field Assistant emits the same line from `recordLlmUsage`, with extra fields:

- `app` (`bigas` | `vcfieldassistant`)
- `gcp_project`
- `model_tier` (`judgment` = Pro / thesis-moats-landscape, `helper` = Flash)
- `analysis_pass` (e.g. `derived`, `competitor_proposal`)
- `empty_response` / `empty_fallback` / `thinking_budget`

`fetch_ai_usage` totals include `by_app`, `by_project`, `activity_by_project`, `by_model_tier`, `empty_response_events`, and `empty_fallback_events`. The weekly report also includes `gemini_reconciliation`: invoice vs `llm_logs` list-price, top invoice SKUs, logged features, and likely drivers (non-token SKUs such as context-cache storage, untracked SDK calls, or price-table drift). When the gap is ≥ $10/week, the CFO briefing ensures a `reconcile-gemini-gap` savings card stays on the board (`cfo-saving-id: reconcile-gemini-gap`). Ticket attachment vision and other paths must use `get_llm_client()` (or `LoggingLLMClient.complete_multimodal`) so multimodal Gemini calls emit `llm_usage`. The **CFO** chat agent reads these and proposes savings.

The cockpit **AI and cloud spend** tile opens `/cockpit/spend`: pie charts by board project and area, bar charts by feature/provider/app/model, and daily stacked time series (list-price distribution) plus list-price vs GCP invoice. `/api/cockpit/money` includes `ai.breakdown.projects`, `areas`, and `series.days` for that page (Discord/weekly text stays unchanged).

The cockpit **Agents** tile opens `/cockpit/agents`: per-project autonomy scorecard (readiness vs realized work after OKR approval, with agent breakdown), MCP analytics (calls by status/harness/tool, latency, missing capabilities) from `GET /api/cockpit/agents`, plus outside-agent status and internal agent cost/time from money.

The cockpit **Cards shipped** tile opens `/cockpit/shipped`: throughput for Done / Final approval cards (by project, human/AI/unassigned, assignee, reporter), daily series, releases in the window, and a filterable feed from `GET /api/cockpit/shipped`.

### Board project attribution (`by_project`)

Each event is mapped to a board key (or `SHARED_VM`):

1. GitHub `repo` / PR URL / autofix agent name → `BIGAS_JIRA_PROJECT_REPO_MAP` (infra repo `mckort/gcp-single-vm-webstack` → `SHARED_VM`)
2. Product features (Tavily, living analysis, deal memo, …) → VFA, including when the event was logged under the home Bigas GCP project
3. GCP project id → `BIGAS_USAGE_GCP_PROJECT_MAP` (defaults: `vcfieldassistant`→VFA, `bigas-503008`→BIG, `auralearn-491309`→AURA, `multiple-websites-491407`→SHARED_VM)
4. Else → **BIG** (shared PR review, chat, marketing, OKR, …)

Weekly CFO text lists cost + event counts per key. Cursor rows with missing token metering still count toward `activity_by_project`.

Optional: `BIGAS_USAGE_PROVIDERS` — comma-separated names to enable (`cursor,llm_logs,gcp_billing,tavily`). Unset = none.
`BIGAS_CTO_USAGE_LOG_FILTER` — extra Cloud Logging filter clause ANDed into the query.
`BIGAS_LLM_USAGE_PROJECTS` — comma-separated GCP project IDs (default: current project + `vcfieldassistant` + `auralearn-491309` + `multiple-websites-491407`). Portfolio extras (`vcfieldassistant`→VFA, `auralearn-491309`→AURA, `multiple-websites-491407`→SHARED_VM) are always appended so invoice/list-price lines are not dropped by an incomplete override.

The cockpit spend page shows **list-price by board project** and a separate **GCP invoice by board project** donut (plus raw `project.id` bars). Invoice is never added into the list-price total.
`BIGAS_USAGE_GCP_PROJECT_MAP` — optional `gcpProjectId:BOARD_KEY` CSV overlay for attribution.
`BIGAS_GCP_BILLING_DATASET` — BigQuery dataset for billing export (default `gcp_billing`).
`BIGAS_GCP_BILLING_PROJECTS` — CSV of GCP projects that host billing export datasets (default: current project + `multiple-websites-491407`). Runtime SA needs `roles/bigquery.dataViewer` on each. Omit `multiple-websites-491407` here when this install does not run the multi-site VM; the spend page then stays silent about Shared VM.
`BIGAS_BILLING_ACCOUNT` — optional billing account id. One value filters the home export only (Shared VM stays). A CSV of two or more filters every project in `BIGAS_GCP_BILLING_PROJECTS`; include `015106-B9A502-8317B4` or that host's tables are skipped.
`BIGAS_TAVILY_USAGE_PROJECT` — Firestore project for Tavily rollups (default `vcfieldassistant`).

List-price for Cursor uses `BIGAS_CTO_AUTOFIX_MODEL` (default `grok-4.7`) when the agent payload has no model id.

## Accounted books

The weekly CFO message appends a bookkeeping block when `ACCOUNTED_CFO_COMPANIES` is set (one `Name:<company uuid>` per line) and `ACCOUNTED_API_KEY` is present. Figures come from the Accounted REST API at `ACCOUNTED_API_BASE` (default `https://app.gnubok.se/api/v1`). That base is separate from `ACCOUNTED_MCP_URL`, which only overrides CFO chat MCP. On the 1st of a month the block covers the completed prior month, so a one-day window is not compared with a full month. Configured companies are fetched concurrently; list pages stay capped at five.

## Tools

### `POST /mcp/tools/fetch_ai_usage`

```json
{
  "days": 7,
  "provider": "all",
  "feature_prefix": "cto_",
  "post_to_discord": false
}
```

- `provider`: `all` | `cursor` | `llm_logs` | `gcp_billing` | `tavily`
- `feature_prefix`: optional filter. Omit or `""` for all features (Bigas chat/PR review **and** VCFA living analysis). Example: `cto_` or `llm.`.
- Returns totals (including `activity_by_feature` LLM call counts), per-provider / per-feature costs, top PRs (from Cursor agent names), and events (capped at 200 in the HTTP body). Weekly CFO reports use `totals.activity_by_feature`, not the truncated events list.

### `POST /mcp/tools/weekly_cto_ai_report`

```json
{
  "days": 7,
  "post_to_discord": true
}
```

Aggregates all active usage providers **without** a feature prefix (Cursor autofix + every `llm_usage` feature), asks an LLM for a usage analysis and a model-landscape check (current stack plus leading Gemini/Claude/GPT/Cursor alternatives), and posts to the **CFO** chat thread by default. The numbers block leads with an executive summary (list-price, GCP invoice or blocked status, week-over-week vs the prior equal window, top drivers, apps), then area buckets, top features with share/calls/$/call, and top PRs. The analysis uses fixed headings (`Drivers` / `Savings` / `Model`, ≤180 words). Delivery uses `post_long_to_discord` so **chat gets the full message once** while Discord is chunked under the 2k limit. The analysis may challenge keeping Pro on living-analysis judgment only if quality would hold or improve — performance must not get worse. Optional `DISCORD_WEBHOOK_URL_CFO`. Does not post to the CTO thread.

## Cloud Scheduler example

```bash
gcloud scheduler jobs create http cto-ai-usage-weekly \
  --location=europe-west1 \
  --schedule="0 16 * * 0" \
  --uri="https://YOUR_CLOUD_RUN_URL/mcp/tools/weekly_cto_ai_report" \
  --http-method=POST \
  --headers="Content-Type=application/json" \
  --message-body='{"days":7,"post_to_discord":true}' \
  --time-zone="Europe/Stockholm"
```

## Discord examples

Autofix completed:

```text
**CTO autofix completed**
PR: https://github.com/acme/app/pull/12
Fixes pushed to the PR branch.
Agent: https://cursor.com/agents/bc-…
Cursor usage: 36,170 tokens (in 6,320 / out 1,450 / cacheWrite 7,100 / cacheRead 21,300)
Estimated list-price: ~$0.4200 (composer-2.5)
```

Weekly:

```text
**CFO: AI + cloud usage (last 7 days)**
List-price (LLM + Cursor + Tavily): ≈$12.34 · Events: 120
GCP invoice: unavailable — enable [Standard usage cost export](https://console.cloud.google.com/billing/011097-9C6611-22F8ED/export?project=bigas-503008) to `bigas-503008.gcp_billing` (first rows can take a few hours).
vs prior 7d: $10.10 → $12.34 (+22%)
Top drivers: cto_pr_review 54% (≈$6.66) · llm.living_analysis 18% (≈$2.22) · …
Apps: bigas $9.10 · vcfieldassistant $3.24

By board project (repo/GCP map; BIG = shared ops; SHARED_VM = multi-site VM):
- VFA: ≈$3.24 · 40 events
- BIG: ≈$9.10 · 80 events
- AURA: n/a · 5 events

By area:
- Engineering (PR + autofix): ≈$8.00 (65%)
…

**CFO analysis**
### Drivers
…
### Savings
…
### Model
…
```

Posted via `post_long_to_discord` → full text once in the CFO chat thread; Discord receives newline-safe chunks.
## Limits

- Cursor list has no date filter — providers page newest-first until `createdAt` is before the window.
- Deleted Cursor agents disappear from history.
- `llm_logs` depends on Cloud Logging retention; `logger.info(json.dumps(...))` is parsed from `textPayload` or `jsonPayload`.
- Dollar amounts are list-price estimates (Composer standard tier rates for `composer-2.5` unless model id contains `fast`).
