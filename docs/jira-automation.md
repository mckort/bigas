# Jira status automation (BIG-1)

Automate AI work when humans move Jira issues into AI columns.

Endpoint: `POST /mcp/tools/jira_status_automation`

## Phases shipped

### Phase 1 — Research and describe (AI)
A Product agent inspects the card and repo with tools, then writes the description (keep human Brief) → **Description approval (manual)** → Discord **bigas-pm** and the Product Manager chat thread. If the tool loop cannot finish, Bigas falls back to the previous one-shot write.

### Phase 2 — Design and plan (AI)
A CTO agent inspects Research and the repo with tools, then writes **AI Plan (Bigas)** → **Design approval (manual)** → Discord **bigas-cto** and the CTO chat thread. If the tool loop cannot finish, Bigas falls back to the previous one-shot write.

### Phase 3 — In Progress (AI)
Launch Cursor cloud agent on the mapped GitHub repo (`autoCreatePR=true`) → comment agent URL on the issue → **wait on the same HTTP request** (Cloud Run CPU) until the agent is terminal or the poll budget expires → leave in **In Progress (AI)** → Discord **bigas-cto** and the CTO chat thread. If Cursor pushes the branch but cannot open the PR (typical GitHub App permission error), Bigas opens it with `GITHUB_TOKEN` (`{issue_key}:` title and `Jira: {issue_key}` in the body). When the inline monitor times out, Bigas still polls Cursor once more, keeps the agent URL on the ticket, and opens that fallback PR if a branch was pushed without a PR. Do not rely on a background thread — Cloud Run stops those when the request returns. The implement prompt tells the agent to remove dead/unused code created by its own change before it opens the PR (not a repo-wide cleanup). For versioned production projects (`PROJECT_BRANCH_MAPPING=KEY:staging`), the prompt’s required PR base is `staging-x.y.z` and includes a short **Versioned production** section so the agent understands feature → release branch → prepare deploy → production; it must verify `baseRefName` and `gh pr edit --base` when Cursor’s autoCreatePR lands on production.

Simple tickets may skip Phases 1–2. Drag from To Do with a title, short brief, and/or screenshot; Implement runs from that context (no AI Research / AI Plan required).

### Phase 4 — PR merged → Final approval
When the PR is **merged** (Bigas auto-merge, GitHub auto-merge after checks, or a human merge), Bigas finds the ticket key on the PR title or head branch (`VFA-14:` / `fix/VFA-14-…`) and moves the issue to **Final approval (manual)** → Discord **bigas-cto** and the Activity feed (not the CTO chat thread). Mentions in the PR body are ignored so a follow-up does not attach to an old ticket. Internal-board tickets are updated in the ticket store. An untagged ticket gets the board default, env fallback, or lowest unreleased version so prepare-deploy can match the cut. Ready-to-merge does **not** move the card.

### Epics — Goal Engine (not implement)
If the issue is an **Epic**, Phases 1–3 above are skipped. The same webhook runs the Proactive Goal Engine for that Epic and leaves it in the column it was dragged to:

| Column | Goal Engine phase |
|---|---|
| `Research and describe (AI)` | Create research/discovery child Tasks |
| `Design and plan (AI)` | Create Todo-ready child Tasks |
| `In Progress (AI)` | Progress report + next-cycle child Tasks |

Weekly Cloud Scheduler (`/api/agents/evaluate-goals`) repeats the same evaluation for Epics still in those statuses. Child Tasks/Bugs still use Phases 1–4 as usual.

## Env

| Variable | Purpose |
|---|---|
| `JIRA_AUTOMATION_WEBHOOK_SECRET` | Shared secret header |
| `BIGAS_JIRA_AUTOMATION_ALLOWED_PROJECTS` | Default `VFA,WAYW,BIG,REM,GPWW,GPW-PROD,FYDA,MYL,FRI,AURA,POF` |
| `BIGAS_JIRA_PROJECT_REPO_MAP` | `VFA:mckort/vcfieldassistant,WAYW:mckort/roadpal,BIG:mckort/bigas,REM:mckort/remotebrief,GPWW:Green-Promo-Wear-Global/greenpromowear-website,GPW-PROD:Green-Promo-Wear-Global/GPW,FYDA:mckort/fulfillyourdreamadventure,MYL:mckort/mylifesdeed,FRI:mckort/frimaninvestments,AURA:mckort/auralearn,POF:mckort/pass-or-fund` |
| `BIGAS_PROJECT_LOCAL_PATH_MAP` | Optional `FRI:/path/to/frimaninvestments,POF:/path/to/pass-or-fund` for your laptop checkout (GitHub remains the source of truth for cloud agents) |
| `BIGAS_JIRA_REPO_BASE_BRANCH_MAP` | Per-repo production branch, e.g. `mckort/fulfillyourdreamadventure:master,mckort/auralearn:master,mckort/vcfieldassistant:main`. Defaults include FYDA and AURA→`master`; others→`main`. |
| `PROJECT_BRANCH_MAPPING` | Branch Cursor actually starts from. Versioned production: `VFA:staging,AURA:staging,FYDA:staging`. Staging rehearsal: `GPW-PROD:develop`. Development on a `master` repo still needs an explicit entry (or *Go to production*). `DEFAULT:main` does not mean the repo default. |
| `BIGAS_JIRA_DEFAULT_BASE_BRANCH` | Fallback when repo is not in the map (default `main`) |
| `BIGAS_JIRA_STATUS_*_APPROVAL` | Manual gate status names |
| `BIGAS_JIRA_AI_DAILY_QUOTA` | Default `50` |
| `CURSOR_API_KEY` | Required for Implement |
| `GITHUB_TOKEN` | Repo context, Phase 4 PR lookup, and Implement fallback PR create when Cursor `autoCreatePR` fails |
| `DISCORD_WEBHOOK_URL_PRODUCT` / `_CTO` | Notifications |

## Jira Automation rules

One rule per AI status (same URL/headers/body; different “to” status):

1. `Research and describe (AI)`
2. `Design and plan (AI)`
3. `In Progress (AI)` (or exact board name `IN PROGRESS (AI)` — matching is case-insensitive)

```json
{
  "issue_key": "{{issue.key}}",
  "to_status": "{{issue.status.name}}",
  "from_status": "{{fieldChange.fromString}}",
  "idempotency_key": "{{issue.key}}:{{issue.status.name}}:{{fieldChange.fromString}}",
  "sync": true
}
```

Headers: `Content-Type: application/json`, `X-Bigas-Webhook-Secret`, and `X-Bigas-Access-Key` when restricted.

## Description + comments

```markdown
## Brief
## AI Research (Bigas)
## AI Plan (Bigas)
## AI Deliverable (Bigas)   # external_publish only
```

Human comments are included in Research / Design / Implement prompts. `[bigas-jira-ai]` system comments are ignored.

## Workstream prompts (label)

| Label | Workstream | Prompts |
|---|---|---|
| *(none / other)* | **product** (default) | Current product engineer Research / Design / Implement prompts |
| `marketing` (case-insensitive) | **marketing** | Website/content/SEO-oriented prompts (copy, pages, metadata, site patterns in-repo) |

Add the Jira label `marketing` on SEO/blog/landing-page issues. Leave unlabeled for normal product work.

## Delivery mode (repo PR vs external publish)

Research always classifies intent in a `### Delivery` section:

```text
delivery_mode: repo_pr
```

or

```text
delivery_mode: external_publish
channels: devto, hn, x
```

Research also syncs the board label `external-publish` when mode is external (removes it for `repo_pr`). **Label wins** if you flip it at Description approval.

| Mode | Design | Implement |
|---|---|---|
| `repo_pr` (default) | Product or marketing site plan | Cursor cloud agent + PR (unchanged) |
| `external_publish` | Content plan (channels, hook, outline) — no file list | LLM writes `## AI Deliverable (Bigas)`; **no Cursor**. Discord notify. If Dev.to / X credentials exist, Discord **Approve** links; otherwise move to Final approval for manual paste. HN is always copy/paste. |

Outside agents: MCP `draft_external_publish` is Propose; `publish_external_channel` is Act (held for approval at Operate). Both require the Bigas access key. Approving a pending draft also requires the HMAC `token` from that draft's review URL. Discord Approve links stay on `/api/external-publish/<draft_id>?token=...` and do not use the access key. When the last channel is published (or the draft is declined), the ticket moves to Final approval on the internal board, or on Jira Cloud when that issue is not on the board and Jira credentials are set.
