# Outside agents (agent gateway)

Let Grok Bot, a script, or any other MCP client use Bigas with limits you choose. Your own Cursor Desktop and Claude keep working exactly as before — with the **owner access key**, not an Outside Agents token.

## Owner Cursor vs Outside Agents

| Client | Credential | Claims show as |
|---|---|---|
| Your Cursor Desktop / Claude (full access) | `BIGAS_ACCESS_KEYS` / cockpit **Access** | `Owner` |
| Board → In Progress (AI) cloud implement | internal | `Bigas implement` |
| Grok Bot / limited MCP (`grok-growth`, …) | `bga_…` from **Outside agents → Connect** | that agent id (e.g. `Grok Growth`) |

Do **not** put an Outside Agents `bga_` token into your owner Cursor `mcp.json`. That makes every `claim_ticket` look like Grok Bot while a cloud implement may still be running.

While Bigas implement holds an active claim and the card is still In Progress (AI) with an agent URL and no pull request, Outside Agents cannot claim that card. The owner can force-release that claim. After a force-release, an expired claim, or a finished run that releases the claim (including a run that ends without a pull request), Outside Agents can claim the card.

## Quick start (about 3 minutes)

1. Turn it on where Bigas runs and redeploy:

   ```bash
   BIGAS_AGENT_GATEWAY=on
   BIGAS_ACCESS_MODE=restricted     # required; Bigas refuses to start the gateway in open mode
   BIGAS_ACCESS_KEYS=...            # your own key, unchanged
   ```

   GitHub Actions deploy reads secret `BIGAS_DEPLOY_ENV`. After changing the local
   env profile, re-sync that secret (`./scripts/setup-github-actions-deploy.sh` or
   `gh secret set BIGAS_DEPLOY_ENV < .env`) before the next deploy. Deploy refuses
   to run if `BIGAS_AGENT_GATEWAY` is missing, so a stale secret cannot silently
   turn Outside agents off.

2. In the cockpit, find **Outside agents** and press **Connect**. Name the agent (`grok-growth` for Grok Bot), pick a level, press **Connect**.
3. Copy the token into **that** client's secrets (Grok API, Grok Build, Claude Code limited session, or a dedicated Cursor MCP entry for the bot). Do not replace your owner Cursor access key. Then ask the agent to call `gateway_whoami`.
4. Open the agent in Outside agents to raise a limit (for example proposals per day) without changing the level defaults for everyone. **Save limits** is permanent; **Raise for 24 hours** bumps the effective max for 24 hours from save, then falls back to the permanent override (or level default) without changing that baseline.

Prefer the terminal? `python -m bigas.gateway connect grok-growth --level propose` prints the same.

To inspect whether the gateway module is enabled and configured before connecting a client, run `python -m bigas setup status --json` or `python -m bigas doctor --module gateway --json` (see README).

## Levels

Pick one level per agent. Start low; you can change the level later without a new token.

| Level | The agent can | Needs you for | Limits |
|---|---|---|---|
| **Look** | Read reports, analytics, tickets, deploy status | nothing | 300 calls/hour and 10 approval requests/day |
| **Propose** | Look, plus create/move cards, open PRs, launch Cursor implement through merge, draft X/email/Dev.to | nothing for reviewable work; never live-publishes or deploys | + 20 proposals/day (defaults; editable per agent) |
| **Operate** | Propose, plus deploy / release / hotfix **directly** on Operate projects, including versioned `prepare_deploy` / `confirm_deploy` when Deploy / sites is Write | Live publish per **External communication** matrix (Off / Needs you / Auto); email never Auto; Cloudflare crawler changes still Needs you | same defaults; editable per agent |

Levels are cumulative. Per-project mode can raise a single product to Operate while the agent stays Propose globally (for example `MYL=operate`).

Every tool has a tier: **Look**, **Propose**, **Act** or **Never** (`bigas/gateway/tiers.py`). A new tool that is not classified counts as **Act**, so it waits for you until someone gives it a tier. **Never** tools (cleanup jobs, OAuth code exchange, webhooks) are off for every outside agent.

Some tools are also tagged **irreversible** or **financial** in the same file (`IRREVERSIBLE_TOOLS`, `FINANCIAL_TOOLS`). Most never run directly: when the project's level allows that tier and the service is on Write, the call waits for your approval with policy code `approval_required_safety_tier`. **Exception:** on a project where the agent has **Operate** and the matching service is **Write**, `trigger_deployment`, `fix_failed_deployment`, `create_release_notes`, `ship_project_release`, `mark_project_release_released`, and `cherry_pick_hotfix` run immediately (no `apr_*` approval) via `policy.operate_act_runs_direct`. `prepare_deploy`, `get_deploy_risk_report`, `confirm_deploy`, and `cancel_deploy` run the same way when Deploy / sites is Write (`policy.operate_release_deploy_runs_direct`). Live `publish_external_channel` / Discord side-posts / email recipient tools follow the outbound matrix instead of a blanket irreversible hold. The policy uses each call's resolved project (not only the agent's global level), so an agent at global Propose with `MYL=operate` can deploy MYL directly. A Look or Propose project still cannot trigger deploys; Deploy left on Read cannot run `trigger_deployment`. Each approval request counts toward **10 approval requests per day**, plus the hourly call cap. `gateway_whoami` lists which visible tools carry each tag and whether deploy runs directly. Owner credentials still run everything directly.

Every tool in the gateway catalog (`bigas/gateway/services.py`) has an explicit tier in `TOOL_TIERS` (no prefix fallback for catalog tools). Unlisted manifest-only tools still default to **Act**.

| Irreversible (safety hold) | Tier | Notes |
|---|---|---|
| `fix_failed_deployment` | Propose | Retries a failed deploy (**direct** on Operate + Deploy Write) |
| `cherry_pick_hotfix` | Act | Production hotfix path (**direct** on Operate + Releases Write) |
| `create_release_notes` | Act | Can publish a GitHub release (**direct** on Operate + Releases Write). Prefer `mark_project_release_released` to close a cut without notes |
| `ship_project_release` | Act | Create `vX.Y.Z` + deploy that tag when the cut is not on prod yet (**direct** on Operate + Releases Write) |
| `mark_project_release_released` | Act | Close board + GitHub when prod already has the cut (**direct** on Operate + Releases Write) |
| `trigger_deployment` | Act | Production or staging deploy (**direct** on Operate + Deploy Write) |
| `prepare_deploy` | Act | Versioned prepare: release PR staging-x.y.z → main, review, merge, risk-check (Operate + Deploy Write; not visible to Look/Propose; runs directly) |
| `get_deploy_risk_report` | Look | Risk report for the current prepared deploy after `prepare_deploy` (Operate + Deploy Write only) |
| `confirm_deploy` | Act | Ship the prepared release to production (Operate + Deploy Write; runs directly) |
| `cancel_deploy` | Act | Abort prepare / close release PR without deploying (Operate + Deploy Write; runs directly) |
| `update_cloudflare_crawler_policy` | Act | Cloudflare AI crawler / managed robots.txt for a portfolio site (always Needs you) |

`publish_external_channel` is Act but **not** in `IRREVERSIBLE_TOOLS`; the outbound matrix gates it (Off / Needs you / Auto). A channel that is not a connected outbound target is denied (`outbound_channel_unsupported`) instead of falling through to a generic Act hold.

### Versioned ship (board + GitHub)

Deploy of `main` alone does **not** close a board cut. Outside agents own the close step:

1. After a green post-check (`get_deployment_status` + `check_website_health`), call `lookup_board_releases`.
2. If `needs_mark_released` lists a version (pr-locked, not released), call `mark_project_release_released` with that `project_key` + `fix_version`. Confirm GitHub `vX.Y.Z` in the reply.
3. When the cut is **not** on prod yet: `ship_project_release` → poll deploy + health → if still in `needs_mark_released`, `mark_project_release_released`.
4. `create_release_notes` is for notes/comms; do not use it as a substitute for the checklist above unless you intentionally want note generation with both flags true.

| Financial (safety hold) | Tier | Notes |
|---|---|---|
| _(none today)_ | — | Ads services expose read tools only (`write_available=False`). Any new ad spend, billing, or budget write tool must be added to `FINANCIAL_TOOLS`. |

Propose tools such as `create_github_pr` and `create_ticket` are **not** irreversible: they create reviewable GitHub or board state.

`autofix_pr` is **scoped auto** (`pipeline_prs`): at Propose on a portfolio project with GitHub on Write, it runs directly when the pull request was opened by the Bigas pipeline (board card in **In Progress (AI)** or later, or GitHub label `bigas-pipeline`), targets a base branch listed in `autofix_auto_bases` for that repo (portfolio YAML; default `develop` and `staging-*`), autofix loop/cooldown guards have not tripped, and `force` is not set. Any other case waits for owner approval (`approval_required_autofix`). `force=true` always needs approval.

Opening a pull request (`create_github_pr`) is not in that set. It stays a Propose action: Propose agents open it directly, and it counts toward proposals per day. `tools/list` follows the level and service matrix; `trigger_deployment` appears when the agent has at least one **Operate** project and **Deploy / sites** on Write (including a per-project Operate override). **`prepare_deploy`**, **`get_deploy_risk_report`**, **`confirm_deploy`**, and **`cancel_deploy`** use the same Operate + Deploy Write gate and are omitted entirely for Look and Propose agents (including per-project Propose overrides). Other safety-tagged tools from a higher tier stay hidden unless that agent's `allow_tools` names them.

### Versioned prepare → deploy (production mode)

For portfolio projects that ship from `staging-x.y.z` onto `main`, Operate agents with **Deploy / sites** on **Write** can run the full release cycle without Cockpit **Needs you**:

| Tool | What it does |
|---|---|
| `prepare_deploy` | Runs prepare deploy for `project_key` (optional `version`): release PR, review/merge onto `main`, production risk check; returns `awaiting_confirm` with the report when ready, or `in_progress` while review/merge continues (call again or wait). |
| `get_deploy_risk_report` | Polls in-flight prepare work when needed; returns `ready` with `risk_level` and `risk_report`, or `pending` while the risk check is still running (optional `release_pr_number` when several are open). Low risk includes `recommended_action: confirm_deploy`. |
| `confirm_deploy` | Triggers production deploy for the prepared release (same as replying **yes** in DevOps chat). |
| `cancel_deploy` | Clears the prepared confirm or closes an in-flight release PR without deploying (`reason` and `version` optional; `release_pr_number` closes that PR without using the default release). |

Look and Propose agents cannot list or call these tools; the gateway returns **deny**, not an approval queue.

## Per-project and per-service access

Look, Propose and Operate are still **presets**, but the gateway enforces a matrix you edit in the cockpit (**Outside agents** → open an agent):

| Axis | Modes | What it controls |
|---|---|---|
| **Projects** | Off · Look · Propose · Operate | Tickets, GitHub, deploys, GA4, Cursor implement (Propose+), and other project-scoped tools for that portfolio key (`bigas/gateway/services.py` extracts `project_key`, issue keys, repos, and sites from each call). |
| **Services** | Off · Read · Write | GA4, ads platforms, board, GitHub, deploy, Cloudflare edge, X drafts, and the rest of the catalog. **Cursor implement is not a separate service** — it follows Propose/Operate on the project. |
| **External communication** | Off · Needs you · Auto (per Operate project × channel) | Live X, Discord, Dev.to, email, Instagram. Default **Off**. Email never Auto. Instagram shows until a publish tool exists. Drafts stay Propose without this matrix. |

### Cloudflare managed robots.txt (portfolio sites)

For sites on Cloudflare (for example MYL / `mylifesdeed.com`), outside agents can:

| Tool | Tier | Notes |
|---|---|---|
| `get_cloudflare_crawler_policy` | Look | Reads Bot Management AI policy via Cloudflare API when `CLOUDFLARE_API_TOKEN` is set |
| `check_crawler_access` | Look | Fetches live `/robots.txt` for a portfolio site and probes common AI user agents |
| `update_cloudflare_crawler_policy` | Act | Changes AI crawler blocking after **Needs you** approval (Operate + Cloudflare service on Write) |

Per project, add `cloudflare.zone_id` in `bigas.portfolio.yaml` (or `BIGAS_CLOUDFLARE_ZONE_MAP`). The API token stays on the Bigas server as `CLOUDFLARE_API_TOKEN` and is never returned to MCP clients. If the token or zone mapping is missing, read tools return a structured `not_configured` response with owner setup steps.

- **Connect:** after picking a level, choose projects (default **none**) and optionally expand **Customize services**. On Operate, that editor also sets **External communication**; those choices are stored on the new agent.
- **New agents** start with no projects until you pick them. **Legacy agents** without a stored project list are treated as “all projects at the current level” once, with a cockpit prompt to confirm and save.
- A project-scoped call must name a project, issue, repo, or site. An empty argument object is refused. A call that names several projects is limited to the strictest of those levels, and each project must allow the tool's tier. Live publish uses the same rule on the outbound matrix: any non-Operate project or **Off** channel denies, any **Needs you** holds, and **Auto** applies only when every named project is Auto.
- `get_job_status` and `get_job_result` are global gateway tools. They poll any async job and do not need a project or Google Analytics.
- **`gateway_whoami`** returns `allowed_projects`, `services`, and `tools_summary` so the agent can see its effective surface.
- **`post_to_discord: true`** follows the Discord row of **External communication** for every project in the call. **Off** or a non-Operate project denies the call. **Needs you** holds it. **Auto** on every project does not skip the tool's own tier: safety holds and proposal caps still apply. The flag is not silently stripped. `publish_external_channel` with an unknown channel (or one that is not connected, such as Instagram) is denied. `dev.to` is accepted as Dev.to.
- **Accounted** stays Off with copy that the gateway does not proxy books yet.
- **Cursor implement** — derived from **Propose or Operate** on the ticket’s project when the **development** module is active, `CURSOR_API_KEY` is set, and the optional monthly Cursor run cap (`monthly_cursor_runs_limit`) is not exceeded. Not owner-tunable in Services. `gateway_whoami` reports the **effective** mode (Write may show as Off when any prerequisite is missing). Moving a card into **In Progress (AI)** via `update_ticket` (or `run_up_next` auto-advance) uses that rule; the mapped GitHub repo for that portfolio key must exist in `bigas.portfolio.yaml`.

### X queued posts (`/social-posts`)

Outside agents with **X (Twitter)** on **Write** and **Propose** or **Operate** on a project can queue and edit scheduled X posts without the owner access key:

| Tool | Tier | Notes |
|---|---|---|
| `list_social_posts` | Look | Lists `x` posts for `allowed_projects` only (optional `project_key`; `limit` 1–200, default 50). |
| `create_social_post` / `schedule_social_post` | Propose | New row in `scheduled` or `paused`; does not publish live. |
| `update_social_post` | Propose | Edit `text` / `scheduled_at` or set `scheduled`, `paused`, `cancelled` on `x` rows already scheduled or paused. |

`scheduled_at` on create, and on outside-agent updates, must be an ISO-8601 timestamp. Outside agents cannot override `account` (the project handle is used) or list, queue, or edit a `channel` other than `x`.

`seed_social_posts` and `post_scheduled_social` stay owner-only (catalog seed and cron publish). Live `publish_external_channel` is Act and follows the outbound matrix for that channel.

## Approvals

When an outside agent calls a tool that needs you — an Act tool on an Operate project, or an irreversible or financial tool whose project level and service Write mode allow it — Bigas stores the call exactly as sent and answers the agent at once with an `approval_id`. You see the request at the top of **Needs you**, with the agent's reason (agents can add an `_intent` argument), what it will send, and **Approve and run** or **Deny**. Discord gets a short message if `DISCORD_WEBHOOK_URL_GATEWAY` (or the Chief of Staff or Product webhook) is set.

- Approve runs the stored call, not a new one. If it was changed after it was made, Bigas refuses to run it.
- Pause, level and limits are checked again when you approve.
- Requests expire after 24 hours (2 hours for deploys and hotfixes).
- The agent checks with `get_approval_status` and sees the result, or your note if you denied it.

## Cockpit heartbeats (optional monitoring)

On **Outside agents** → open an agent, set **What it does** (`role`) and **Expected poll (hours)** (`heartbeat_interval_sec`). Any authenticated gateway call updates `last_used_at` (throttled). With an interval set, the agent appears in cockpit **Heartbeats** and **Needs you** warns when `last_used_at` is older than **2×** the interval. Leave the interval blank to keep existing agents unchanged.

## What the agent sees

- `tools/list` shows only the tools its level and services allow, plus three gateway tools: `gateway_whoami`, `get_approval_status`, `list_my_approvals`. `trigger_deployment` is listed when Deploy / sites is on Write and at least one allowed project is **Operate**. Other safety-tagged tools from a higher tier are included only when `allow_tools` names them.
- A refused call says why in one sentence (for example: "create_ticket is a Propose tool and grok-growth has Look access. The owner can raise it to Propose in the cockpit.").
- Agent tokens work only on `POST /mcp`, in the `Authorization` header. They are refused on `/mcp/tools/*`, the cockpit API and in the URL.
- MCP `initialize` returns **`instructions`**: a short working agreement (also repeated in `gateway_whoami` tips). Outside agents should **claim** a card, **answer open questions** they can decide (or escalate only true owner decisions), and **progress** Research → Design → Implement (Cursor) → review/autofix until ready to merge. Final approval stays manual. Prefer `run_up_next` to start a queue. Use portfolio board keys only (never invent `SHARED` / `SHARED_VM`). Pass `project_key`, an issue key, or `repo` on project-scoped tools. Deploy helpers need their required fields (`repo`+`run_id`, `url`); do not call GitHub webhook endpoints as tools. After a green versioned deploy, call `lookup_board_releases` and close any `needs_mark_released` cuts with `mark_project_release_released` (or `ship_project_release` when the cut is not on prod yet).

## Your own clients

Your access key (Cursor, Cloud Scheduler) and Claude logins through OAuth are owner credentials. They run every tool directly, nothing is held, no limits apply, and they keep working when outside agents are paused.

## Stop everything

**Pause all** in the Outside agents section (or `python -m bigas.gateway pause-all`) refuses every outside-agent call and cancels waiting requests. Pause one agent from its page, or **Remove** it to delete it and its token. **New token** replaces a leaked token; the old one stops working at once.

## Command line

```bash
python -m bigas.gateway connect NAME --level look|propose|operate
python -m bigas.gateway list
python -m bigas.gateway explain NAME          # what it runs directly and what needs you
python -m bigas.gateway level NAME operate
python -m bigas.gateway limit NAME proposals_per_day 40   # omit the number to clear the override
python -m bigas.gateway limit NAME proposals_per_day 200 --for 24h   # temporary raise; permanent override unchanged
python -m bigas.gateway budget NAME --calls 500           # monthly caps; see Monthly budgets
python -m bigas.gateway pause NAME | resume NAME | remove NAME | new-token NAME
python -m bigas.gateway pause-all | resume-all
python -m bigas.gateway approvals | approve ID | deny ID --note "why"
```

## Storage and retention

Firestore collections `gateway_agents` (with a `gateway_audit` subcollection per agent), `gateway_tokens` (SHA-256 of tokens only), `gateway_approvals`, `gateway_counters`, `gateway_settings`. Audit activity older than 7 days is deleted. Let Firestore delete old rows with TTL policies:

Every outside-agent MCP tool call and policy outcome is written to that agent's `gateway_audit` rows: manifest tools, gateway meta-tools (`gateway_whoami`, `get_approval_status`, `list_my_approvals`), holds, denials, approvals, and approve-time policy re-check failures. Each row stores agent id and name, access level, tool, tier, policy decision, codes, HTTP status when a tool ran, execution outcome (`success`, `failure`, `pending_approval`, `aborted`, or `pending` while a mutating call is in flight), duration, and argument **keys** only (not values). **Propose** and **Act** tools that are allowed to run reserve an audit row (`code` `pre_exec`, `exec_status` `pending`) before dispatch; if that write fails, the tool does not run. When the call finishes, that row is updated to `exec_status` `success` or `failure` and `code` `ok` or `error`. A dispatch exception completes the row as a failure (`status` 500) instead of leaving it `pending`. **Look** tools keep best-effort logging so a Firestore blip does not block reads. Cockpit **Activity** and `recent_activity` list the same store; optional `since` / `until` timestamps filter by time range.

Signed-in owners can browse the full log in Cockpit **Needs you → Audit log** (same rows, filters, and detail drawer). The HTTP API is `GET /api/gateway/audit` with cursor pagination (`next_cursor` as `ts:id`, full timestamp precision), optional filters `agent_id`, `decision`, `exec_status`, `project_key`, `service`, `since`, and `until`. A page reads one agent's `gateway_audit` subcollection, or the `gateway_audit` collection group when the request covers every agent. The query orders by `ts` then `id` and starts after the cursor. It scans until the page is full, the log ends, or the request has read five batches (1,500 rows). A filter is not stuck on newer non-matching rows: if the page is still short when that budget runs out, `next_cursor` points at the last row scanned so the next request continues. A `cursor` whose timestamp is not a finite number is HTTP 400. Deploy the `gateway_audit` indexes in `firestore.indexes.json` (`ts` and `id` descending, collection and collection group scope) with the other composite indexes.

```bash
gcloud firestore fields ttls update expire_at --collection-group=gateway_audit --enable-ttl
gcloud firestore fields ttls update expire_at --collection-group=gateway_counters --enable-ttl
gcloud firestore fields ttls update expire_at --collection-group=gateway_agent_runs --enable-ttl
```

## Monthly budgets (optional)

Off by default. In the cockpit (**Outside agents** → open an agent) set optional caps:

- **Monthly tool calls** — hard stop across every MCP call that runs (including `gateway_whoami`). A held operate request counts when you approve it and it runs, not when the agent asks.
- **Operate-tier calls** — separate cap for tools that wait for your approval. Counted on that same approved run.
- **Spend** — when a tool reports cost (SEK or USD).

At **80%** of any active cap, Bigas posts once per month to **bigas-pm** (`DISCORD_WEBHOOK_URL_PRODUCT`, or the gateway webhook). At **100%**, that agent auto-pauses (same as pause one agent); the next call gets `budget_exhausted`. The pause lifts when that month ends and usage is back under the cap. You can also **Resume** from the cockpit or raise the cap.

Your own Cursor and Claude (owner credentials) are counted together for stats, including Bigas list-price USD from tools they run, but **never** blocked.

**Bigas-side cost:** When a gateway caller (an outside agent, or you on an owner credential) runs a Bigas MCP tool that calls an LLM in-process, list-price USD is attributed to that caller (`bigas_usd` / spend cap). Owner calls share one stats row and are never paused. USD is converted into the agent’s budget currency with `BIGAS_BUDGET_USD_SEK` (default `10`) when the currency is SEK. This is **not** the agent’s own Grok/Cursor/Claude bill, and it does **not** include async Cursor cloud Implement/Autofix runs started after the tool returns.

Call counts and spend are always visible in Cockpit, with or without a cap. When no spend cap is set, the spend column shows the amount used. Cockpit **Agents, 7 days** shows outside-agent budgets and run receipts. Choosing an agent in that budget table filters the receipts below it.

Optional **Cursor implementation cap:** `POST /api/gateway/settings/cursor-cap` with `monthly_cursor_runs_limit` limits **In Progress (AI)** card runs per month (off when unset).

CLI:

```bash
python -m bigas.gateway budget grok-growth --calls 500 --operate-calls 20 --spend 200 --currency SEK
python -m bigas.gateway budget grok-growth --resume
```

`fetch_ai_usage` includes a `gateway_agents` block when the gateway is on (for the CFO view).

## Run receipts

Each outside-agent execution becomes a **run receipt** you can review in the cockpit (**Agent runs**) and on the card.

| Field | Meaning |
|---|---|
| Agent | Who ran (name and access level) |
| Card | Issue key when the run is tied to board work |
| Tools | Count and breakdown of MCP tools called on the run |
| Approvals | Requested, granted, and denied operate-tier holds |
| Cost | Sum of spend recorded on gateway calls for the run; **unknown** when nothing was reported |
| Outcome | For example `PR opened`, `PR reviewed`, `card moved`, `claim released`, `deploy done`, `failed`, `timed out` |

**When a run starts and ends**

- **Card work:** from a card-scoped tool (claim, status move, …) until an allowed move off an in-progress column succeeds, a PR is opened or reviewed, `release_ticket` succeeds (`claim released`), deploy finishes, or work fails. A move that is waiting on approval does not close the run.
- **Idle timeout:** any in-progress run (card or ad-hoc) with no tool activity for 15 minutes closes as `timed out`, except while an operate approval is still pending.
- **Scheduled `run_up_next`:** one isolated run per execution.

Raw tool audit rows expire after **7 days**. Compact receipts live in `gateway_agent_runs` for **one year** (Firestore TTL on `expire_at` when deployed). Run lists order by `started_at` descending. Deploy the `gateway_agent_runs` composite indexes in `firestore.indexes.json` (each of `agent_id`, `card_id`, `status`, and `outcome`, plus the combined cockpit filters, with `started_at` descending) or those filtered lists fail once the collection is large enough to need the index.

API: `GET /api/agent-runs` (filters: `agent`, `card_id`, `outcome`), `GET /api/agent-runs/<run_id>`, `GET /api/tickets/by-key/<key>/agent-runs`.

## Card roles: Reporter, Owner, Implementer

| Role | Field | Meaning |
|---|---|---|
| **Reporter** | `reporter` | Who created the card |
| **Owner** | `assignee` (API also returns `owner`) | Who drives the pipeline — comments, answers open questions, moves columns. No claim lease. |
| **Implementer** | `claimed_by` (API also returns `implementer`) | Who holds the exclusive work lease during research / plan / implement |

Before exclusive AI work, outside agents should call **`claim_ticket`** (Propose tier). Bigas sets `claimed_by`, `claimed_at`, and `claim_expires_at` in one Firestore transaction (or in-memory lock in tests) and **does not change Owner**. It returns **409** if another agent still holds an active lease. Call **`heartbeat_ticket`** on long runs and **`release_ticket`** when that step finishes. Use **`search_tickets`** with `unclaimed_only: true` to find cards with no active Implementer.

**Writes without claim:** If an Outside Agent calls **`update_ticket`** or **`comment_ticket`**, Bigas does not take a claim. When Owner is empty, it sets Owner to that agent. If another Implementer already holds an active claim, the write is refused with **409**. A missing card is **404**. Owner credentials are unchanged. On **`create_ticket`**, an Outside Agent that omits `owner` / `assignee` is set as Owner (no claim lease).

When Up next pauses at Description/Design approval on open questions, that is not “wait forever for a human”: the Owner agent should answer what it can (comment + clear/resolve the questions, no claim), escalate only product/spend/irreversible board-owner decisions via Needs you / `_intent`, then advance so the card continues toward Implement and a ready-to-merge PR.

Internal AI column triggers (Research, Design, Implement) claim as `bigas-internal-worker` without changing Owner. Leftover Outside Agent leases are **overtaken** so Cursor still starts. Board-owner credential leases still block that takeover. When `bigas-internal-worker` already holds the lease, the same worker refreshes it (`claim_refresh`) instead of conflicting. The board shows an Implementer badge; the ticket detail modal includes **Force release** for the board owner.

Default lease: **2 hours** (`BIGAS_TICKET_CLAIM_TTL_SECONDS`, default 7200). Expired claims can be taken over; the event is stored on the card's `claim_audit` trail.

**Ticket MCP tools (labels and readability):** `create_ticket` accepts optional `labels` (merged with `marketing=true`). `update_ticket` accepts `labels` (replace), `add_labels`, and `remove_labels`. `lookup_ticket` returns description, labels, claim state, and recent comments; single-key lookups include description and comments by default, and MCP `content[].text` is formatted for text-only clients. `comment_ticket` (Propose tier) posts a card comment so agents can answer open questions at Description/Design approval.

## MCP analytics and telemetry

Every JSON-RPC call on `POST /mcp` can emit a structured analytics event (on by default). Use this to see which harness is calling (from MCP `initialize` `clientInfo` or the HTTP `User-Agent`), per-tool latency, success vs error, and **missing capability** attempts when an agent calls a tool or method Bigas does not expose.

| Field | Meaning |
|---|---|
| `client_harness` | `name`, `version`, and `user_agent` for the outside client |
| `tool_name` | Manifest or gateway tool, or the unknown name an agent tried |
| `latency_ms` | Wall time for `tools/call` |
| `status` | `success`, `error`, or `missing_capability` |
| `error_code` | JSON-RPC code or HTTP status on failure, when one is available |
| `error_message` | Failure text when the call failed |
| `arguments` | Sanitized tool args when `BIGAS_MCP_ANALYTICS_LOG_ARGS=sanitized` (default) |

Sensitive values are never stored. Header names containing `authorization`, `cookie`, `auth`, `token`, `key`, or `secret` are replaced with `[REDACTED]`, as are argument keys matching `token`, `password`, `secret`, `api_key`, `authorization`, or a standalone `auth` segment (`auth_token`, not `author`). Telemetry failures are swallowed so MCP responses are unchanged.

**Configuration** (see `env.example`):

- `BIGAS_MCP_ANALYTICS_ENABLED` — default **on**; set `off` to disable emission.
- `BIGAS_MCP_ANALYTICS_LOG_ARGS` — `sanitized` (default) or `off` / `none` to omit arguments.
- `BIGAS_MCP_ANALYTICS_PERSIST` — when unset and Firestore is available, events are also written to `mcp_analytics_events` with a 30-day `expire_at` (enable a Firestore TTL on that field). Each `timestamp` is a fixed-width UTC string ending in `Z` (microseconds included) so the dashboard range query stays in lexicographic order. Set `off` to log to stdout only.

Events are written as JSON on the logger `bigas.mcp.analytics` (visible in Cloud Logging). When persist is on, the cockpit **Agents** page (`/cockpit/agents`, from the This week tile) rolls them up via `GET /api/cockpit/agents` (tool calls, latency, errors, missing capabilities, harness). They complement per-agent `gateway_audit` rows, which stay policy-focused and key-only for arguments.

## Verify an external agent (automated E2E)

The repo includes a deterministic harness that pretends to be an outside MCP client (not Bigas's own chat agents). It turns the gateway on in-process, mints a **Propose** agent token, seeds a goal-linked board task (`parent_kr_id`), and walks this tool sequence over `POST /mcp`:

1. `gateway_whoami` — confirm level and that ticket tools are allowed.
2. `lookup_ticket` — read the task and its `parent_kr_id`.
3. `search_tickets` — find the same task with JQL.
4. `update_ticket` — move the card to **Done**.

The test scans every JSON-RPC payload for common credential patterns (`ghp_`, `sk-`, GCP service account JSON, private keys) and asserts none appear. It also checks that **Operate**-tier tools are refused for a Propose token.

```bash
pytest tests/e2e/test_agent_mcp_goal_task.py -v
```

Goal-linked work uses the normal board MCP tools; there is no separate OKR tool namespace.

## Fork to add custom tools and integrations

Upstream Bigas ships a curated MCP catalog for marketing, product, CTO, DevOps, chat, and outbound email. When you need **proprietary or company-specific** tools — internal warehouses, private billing APIs, custom CRM connectors, niche SaaS, or runners that must never live in a public repo — **fork the repository**, add tools in your fork, and point outside agents at your deployment.

**[Fork mckort/bigas on GitHub](https://github.com/mckort/bigas/fork)** (same link as the README “Fork & Run Locally” badge), then clone your fork and run Bigas locally or on Cloud Run as usual.

### Why fork instead of configuring upstream

- Custom tools are **Python code** beside the gateway, not a runtime plugin loader.
- Secrets and internal URLs stay in **your** fork and env, not in open source.
- You keep **Look / Propose / Operate** policy, approvals, and per-project gates for every new tool you add.

### How tools are wired today

Outside agents call tools through **`POST /mcp`** (JSON-RPC `tools/list` and `tools/call`). The tool catalog comes from resource blueprints, not from a separate plugin registry:

1. Each area exposes Flask routes on a blueprint with `url_prefix='/mcp/tools'` (for example `bigas/resources/product/endpoints.py`, and the matching `marketing`, `cto`, `devops`, `chat`, and `email/outbound_endpoints` modules).
2. The same file exports **`get_manifest()`**, whose `tools` list names each tool, its `path`, `method`, and JSON Schema–style **`parameters`**.
3. **`combined_manifest()`** in `app.py` (served at `GET /mcp/manifest`) merges those manifests and feeds the MCP gateway.

`bigas/tools.py` defines a `@register_tool` decorator and `_TOOL_REGISTRY`, but **`combined_manifest()` does not read that registry today**. Implement custom tools with a blueprint route plus a matching `get_manifest()` entry.

### Step-by-step: add a custom tool

1. **Pick an area** — reuse `product`, `devops`, `cto`, or `marketing` when the tool fits; or add a new `bigas/resources/<your_area>/endpoints.py` blueprint.
2. **Add the route** on that blueprint (path is relative to `/mcp/tools`):

   ```python
   @product_bp.route("/query_internal_warehouse", methods=["POST"])
   def query_internal_warehouse():
       payload = request.get_json(silent=True) or {}
       sku = (payload.get("sku") or "").strip()
       if not sku:
           return jsonify({"error": "sku is required"}), 400
       # Call your internal API or database here.
       return jsonify({"sku": sku, "on_hand": 42})
   ```

3. **Add the manifest entry** in the same file’s `get_manifest()` (extend the existing `tools` list):

   ```python
   {
       "name": "query_internal_warehouse",
       "description": "Query proprietary inventory for a SKU.",
       "path": "/mcp/tools/query_internal_warehouse",
       "method": "POST",
       "parameters": {
           "type": "object",
           "properties": {
               "sku": {"type": "string", "description": "Internal SKU"},
           },
           "required": ["sku"],
       },
   }
   ```

4. **Set gateway policy** in `bigas/gateway/tiers.py`:
   - Add `"query_internal_warehouse": LOOK` (or `PROPOSE` / `ACT`) to **`TOOL_TIERS`**.
   - If the tool deploys, deletes production data, publishes externally, or **spends money**, also add its name to **`IRREVERSIBLE_TOOLS`** or **`FINANCIAL_TOOLS`** so Operate still waits for **Needs you**.
   - Unlisted tools default to **Act** (held until classified).

5. **Register a new service** when you add a new domain: extend **`CATALOG`** in `bigas/gateway/services.py` (read vs write tool sets and `write_available`). Put the tool in the right service’s `read_tools` or `write_tools` list.

6. **Register a new blueprint** (only when you created a new area): `app.register_blueprint(...)` in `app.py` and import its `get_manifest()` inside **`combined_manifest()`** so `tools/list` sees your tool.

### Verify locally

- Confirm the tool appears: `curl -s http://127.0.0.1:8080/mcp/manifest | jq '.tools[] | select(.name=="query_internal_warehouse")'`
- Run the gateway E2E harness (in-process mock MCP client):

  ```bash
  pytest tests/e2e/test_agent_mcp_goal_task.py -v
  ```

- Add a focused unit test near the resource module if the tool has non-trivial logic.

### Keep your fork close to upstream

Point `upstream` at the canonical repo and merge or rebase regularly so you pick up gateway fixes, cockpit changes, and security updates:

```bash
git remote add upstream https://github.com/mckort/bigas.git   # once
git fetch upstream
git checkout main
git merge upstream/main    # or: git rebase upstream/main
```

Resolve conflicts in your custom files; re-run tests after each sync.

### Contributing back

If a tool is **generic** and useful to other solo founders (standard Linear, Notion, Stripe, or similar integrations with no private endpoints), consider opening a pull request to [mckort/bigas](https://github.com/mckort/bigas) instead of maintaining it only in your fork. See [CONTRIBUTING.md](../CONTRIBUTING.md) for provider patterns (upstream may evolve separately from your fork-only tools).

## Not in this version

Per-argument rules (for example "only this repo"), approve-for-24-hours grants, and proxying other MCP servers (Accounted, GitHub) through the same levels. Advanced: an agent's tool list can be narrowed with `allow_tools` / `deny_tools` through `PATCH /api/gateway/agents/<id>`.
