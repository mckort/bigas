<div align="center">
  <img src="assets/images/bigas-ready-to-serve.png" width="160" alt="Bigas logo"/>
  <h1>Bigas</h1>
  <p><strong>Open-source virtual HQ for solo founders.</strong><br/>
  AI turns board cards into reviewed pull requests and releases. Outside agents work inside limits you set.</p>

  <a href="LICENSE"><img src="https://img.shields.io/github/license/mckort/bigas" alt="License: AGPL-3.0"/></a>
  <a href="https://github.com/mckort/bigas/stargazers"><img src="https://img.shields.io/github/stars/mckort/bigas?style=social" alt="GitHub stars"/></a>
  <img src="https://img.shields.io/github/last-commit/mckort/bigas" alt="Last commit"/>
  <a href="https://youtu.be/8PfE5r0wRM8"><img src="https://img.shields.io/badge/demo-watch%20the%20walkthrough-73cdfb?logo=youtube" alt="Demo video"/></a>
  <a href="https://x.com/bigasmyaiteam"><img src="https://img.shields.io/badge/follow-@bigasmyaiteam-black?logo=x" alt="Follow on X"/></a>
  <br/><br/>
  <a href="https://github.com/mckort/bigas/fork"><img src="https://img.shields.io/badge/Fork%20%26%20Run%20Locally-Start%20building-73cdfb?style=for-the-badge&logo=github&logoColor=black" alt="Fork & Run Locally"/></a>
</div>

**Bigas** (Latin for *team*) gives a solo founder one place to run several products: drop a card on the built-in board (or mark it **Up next** so the queue starts research), the AI researches, plans and opens a reviewed pull request, and you approve each step and ship — straight from `main` while you build, as versioned releases once you have users. Live instance: **[bigas.me](https://bigas.me)** · [Product walkthrough video](https://youtu.be/8PfE5r0wRM8)

## Try it in 5 minutes (only an LLM key)

```bash
git clone https://github.com/mckort/bigas.git && cd bigas
python scripts/setup.py          # wizard writes .env (Gemini or OpenAI key)
docker compose up --build        # open http://localhost:8080, dev token: bigas-dev-token
```

No Google Cloud, Firebase or Discord needed to try it. Details: [MVP Quickstart](#mvp-quickstart-under-5-minutes).

## Let your agent in, safely

Turn on the agent gateway (`BIGAS_AGENT_GATEWAY=on` with `BIGAS_ACCESS_MODE=restricted`) and give each outside agent — Grok, Claude Code, Cursor, a script — its own token and one level:

| Level | The agent can | Needs you for |
|---|---|---|
| **Look** | Read reports, analytics, tickets, deploy status | nothing |
| **Propose** | Look, plus claim/release/heartbeat tickets, create tickets, PRs, drafts, PR reviews | nothing (all reviewable or reversible) |
| **Operate** | Propose, plus ask to deploy, release, cherry-pick | each of those, one by one, in **Needs you** |

Then cap **projects** (Off / Look / Propose / Operate) and **services** (Off / Read / Write) in the cockpit — for example Operate on one product and Off on another, or GA4 Read with ads Off. A call that names several projects is limited to the strictest of them.

Every tool has a tier; a tool that is not classified yet waits for your approval. Approvals run the exact call that was stored, expire after 24 hours (2 hours for deploys and hotfixes), and **Pause all** stops every outside agent at once. The cockpit lists **agent runs** — one receipt per execution with tools, approvals, cost (when reported), and outcome (PR opened, card moved, failed, …). Full details: [docs/agent-gateway.md](docs/agent-gateway.md).

```bash
python -m bigas.gateway connect grok-growth --level propose   # prints the token and client setup
```

### Connect an MCP client

Bigas speaks MCP over Streamable HTTP at `POST /mcp`. Agent tokens go in the `Authorization` header.

**Cursor** (`~/.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "bigas": {
      "type": "http",
      "url": "https://YOUR-BIGAS/mcp",
      "headers": { "Authorization": "Bearer <agent-token>" }
    }
  }
}
```

**Claude Code:**

```bash
claude mcp add --transport http bigas https://YOUR-BIGAS/mcp --header "Authorization: Bearer <agent-token>"
```

**Grok Bot:** add a remote MCP server named `bigas` with URL `https://YOUR-BIGAS/mcp` and header `Authorization: Bearer <agent-token>`.

**Claude.ai / Claude Desktop** (owner sign-in): add a custom connector pointing at `https://YOUR-BIGAS/mcp` and leave the OAuth Client ID empty — Bigas supports Dynamic Client Registration. See [MCP endpoint](#mcp-endpoint).

Then ask your agent: *"Call gateway_whoami on bigas."* It answers with its level, what it may run directly, and what needs your approval.

**Verify the gateway locally** (deterministic mock MCP client, in-process — no docker):

```bash
pytest tests/e2e/test_agent_mcp_goal_task.py -v
```

See [docs/agent-gateway.md](docs/agent-gateway.md#verify-an-external-agent-automated-e2e) for what the scenario covers.

---

## Table of contents

- [Try it in 5 minutes](#try-it-in-5-minutes-only-an-llm-key)
- [Let your agent in, safely](#let-your-agent-in-safely)
- [What is Bigas?](#what-is-bigas)
- [Getting started: from first card to production](#getting-started-from-first-card-to-production)
- [MVP Quickstart (under 5 minutes)](#mvp-quickstart-under-5-minutes)
- [Set up with an AI agent](#set-up-with-an-ai-agent)
- [Connect a GitHub repo](#connect-a-github-repo)
- [Keep it focused: optional areas](#keep-it-focused-optional-areas)
- [Tutorial: set up a virtual AI team in 5 minutes](docs/tutorial-set-up-a-virtual-ai-team.md)
- [Add capabilities based on your needs](#add-capabilities-based-on-your-needs)
- [Why Google Cloud Run?](#why-google-cloud-run)
- [Tutorial: deploy your first Bigas server](#tutorial-deploy-your-first-bigas-server)
- [Environment variables](#environment-variables)
- [GA4 setup](#ga4-setup)
- [Walkthrough: from quarterly Objective to shipped work](#walkthrough-from-quarterly-objective-to-shipped-work)
- [Walkthrough: from Jira card to merged PR](#walkthrough-from-jira-card-to-merged-pr)
- [Walkthrough: from PR to ready to merge](#walkthrough-from-pr-to-ready-to-merge)
- [Walkthrough: from chat to production deploy](#walkthrough-from-chat-to-production-deploy)
- [MCP endpoint](#mcp-endpoint)
- [Chat web interface](#chat-web-interface)
- [API reference](#api-reference)
- [Automating reports with Cloud Scheduler](#automating-reports-with-cloud-scheduler)
- [Architecture](#architecture)
- [Local development](#local-development)
- [Security](#security)
- [Contributing](#contributing)
- [License](#license)

---

## What is Bigas?

**Bigas** (Latin for *team*) is an open-source virtual HQ for a solo founder or small team. You approve and ship from one **cockpit**, put work on a built-in **board** where AI researches, plans and implements each card as a pull request, and talk to a virtual staff in **chat** — product, engineering, DevOps, finance and (optionally) marketing — without hiring anyone.

A running instance is at [bigas.me](https://bigas.me). The site is a short overview; this README is the full product and setup guide.

Four surfaces, one loop ([Getting started](#getting-started-from-first-card-to-production) walks through it):

| Surface | Where | Role |
|---|---|---|
| **Cockpit** | `/` (also `/cockpit`) | The start page when you are signed in. When the **objectives** area is on, a **Goals** strip at the top summarizes each active Objective (headline KR, pace, linked work). **This week** is the summary (including a **Social posts queue** tile when content is scheduled). **AI working** shows cards in AI columns and running deploy pipelines. **Ship** has one card per deploy target. **Needs you** is one card per project for manual approvals and deploys waiting for your yes (swipe on a phone). **Heartbeats** lists Cloud Scheduler jobs and monitored outside agents (last run, next run, soft disable). **Weekly** holds the PM update, X posts, and CFO report. The page paints from `GET /api/cockpit?part=shell`, fills Needs you from `GET /api/cockpit?part=needs`, and fills Next deploy from `GET /api/cockpit?part=freshness`. Next deploy follows the last production deploy Bigas finished; a deploy started in GitHub Actions shows up after the next Bigas deploy. |
| **Social posts** | `/social-posts` | Per-project queued X copy (project key + handle), edit text and schedule, and attach up to four PNG or JPEG images or a single GIF (optional alt text). Linked from the cockpit. Catalogs live under `data/social_post_catalogs/`. MCP: `seed_social_posts`, `list_social_posts`, `update_social_post`. Cron: `POST /mcp/tools/post_scheduled_social`. |
| **Board** | `/board` | The built-in, Jira-like work surface: tickets, columns, releases, and a human-gated AI workflow (research → plan → implement → reviewed PR). Jira is optional — connect it only if you already run a Jira board you want to keep. |
| **Objectives** (optional) | `/objectives` | The quarter's scoreboard. You name the aim; Key Results hold the numbers; board cards link to a KR so shipping work and moving a metric are the same story. |
| **Chat** | `/chat` | Chief of Staff by default, or any specialist directly. Agents reason, use tools, and take action (file a card, review a PR, draft copy) instead of handing you a checklist. |

![Cockpit dashboard: this week’s numbers, a Ship card per project, and AI work in progress](assets/images/cockpit.png)

Objectives is optional: switch it off with [`BIGAS_FEATURES`](#keep-it-focused-optional-areas). Screenshots of [Objectives](#walkthrough-from-quarterly-objective-to-shipped-work), the [board](#walkthrough-from-jira-card-to-merged-pr), and [chat](#walkthrough-from-chat-to-production-deploy) are in those walkthroughs.

It currently ships six specialists:

| Specialist | What it does |
|---|---|
| **Chief of Staff** | Default chat agent: reasons through requests step by step, coordinates with specialists when their expertise adds value, takes action rather than asking you to do it |
| **Senior Marketing Analyst** | Optional (`BIGAS_FEATURES`). Deep expertise in GA4 analytics, paid ads (Google/Meta/LinkedIn/Reddit), trends and cross-platform insights; reasons about marketing questions and creates tracked follow-up work |
| **Product Manager** | Expertise in product planning, board/Jira workflows, release notes, and stakeholder communication; reasons about product decisions and prioritization |
| **CTO** | Technical expertise in code review, architecture, deployment debugging, and engineering operations; reasons through technical problems and takes action |
| **CFO** | Expertise in AI and GCP cost, usage analysis, and efficiency; reasons from numbers first (`fetch_ai_usage`, weekly `weekly_cto_ai_report`) and can file tracked follow-up work |
| **DevOps** | Expertise in deployments (GitHub Actions), site health, incident response, and CI/CD; reasons about operational safety before taking action |

All agents use a **reasoning-based approach**: they think step by step about what you're trying to accomplish, decide which tools or specialists would help, and take action. No rigid rules about who owns what — specialists are involved when their expertise genuinely improves the outcome.

Humans decide. Agents execute the work you put in front of them. Cards do not auto-advance, and agents do not start work because a Key Result is off track — you still drag.

Two design decisions shape everything else in this document:

1. **It's opinionated, out of the box.** Bigas assumes Google Cloud (Cloud Run, GA4, GCS, Cloud Scheduler, Firebase Auth, Firestore), Discord, and GitHub, so a new deployment has almost nothing to decide — just fill in `.env` and run `./deploy.sh`. Nothing here is required to use *those specific* products elsewhere: the Flask app is a normal container that runs anywhere Docker runs, and the [provider architecture](#architecture) lets you swap or add data sources without touching existing code.
2. **It's modular.** Marketing, Product, CTO, and DevOps are independent resource packages. CFO is a chat specialist on top of the usage/cost providers (`BIGAS_USAGE_PROVIDERS`). Ads/finance/analytics/notification integrations are *providers* discovered at startup — enable one by setting its env vars, add a new one (e.g. TikTok Ads, QuickBooks, Slack) by dropping in a file, no core changes required. See [Architecture](#architecture) and [CONTRIBUTING.md](CONTRIBUTING.md).

The same specialists and tools are also reachable over HTTP, from any MCP client (Claude, Cursor, etc.), or on a schedule via Cloud Scheduler. Results can land in Discord as well as the matching chat thread. MCP is supported; it is not the product. Chat needs only an LLM key. The board and Objectives are built in.

When chat is enabled, open the app URL in a browser. Firebase Auth and Firestore are only for persistent production chat — run without them via in-memory storage locally, or set `CHAT_ENABLED=false` for Discord/HTTP/MCP only.

---

## Getting started: from first card to production

Bigas is built around one loop: **a card on the built-in board becomes a reviewed pull request, and the pull request reaches production.** Every project runs that loop in one of two modes: **development** first, **production** once real users depend on it. You switch a project with one button.

### The board loop (both modes)

The board at `/board` is Jira-like and built in. No Jira account needed. Each GitHub repo is one board project with a short key (`ACME` → cards `ACME-1`, `ACME-2`). AI columns run on their own; manual columns wait for you, and those cards show up under **Needs you** in the cockpit.

| Column | Who | What happens |
|---|---|---|
| To Do | You | Write a title and a short brief. A screenshot helps. |
| Research and describe (AI) | AI | Product researches and writes the description. |
| Description approval (manual) | You | Approve, or send back with a comment. |
| Design and plan (AI) | AI | CTO writes the implementation plan. |
| Design approval (manual) | You | Approve, or send back with a comment. |
| In Progress (AI) | AI | A Cursor agent implements it and opens a pull request. Bigas reviews it and autofixes findings until it is ready to merge. You merge (or set `BIGAS_CTO_AUTO_MERGE=true` and Bigas merges clean PRs). |
| Final approval (manual) | You | The PR is merged. Check it, then mark it done (or **Mark all done** in the cockpit). |
| Done | | |

Small cards can go straight from To Do to In Progress (AI). Nothing moves without you: AI columns start when you drag a card in, and every manual column waits.

### Development and production

| | **Development** | **Production** |
|---|---|---|
| For | New projects, prototypes, internal tools | Projects with users |
| Pull requests merge into | The production branch (`main`/`master`) | A release branch per version: `staging-0.1.0`, `staging-0.2.0`, … |
| Versions | None | Board **Releases** (`0.1.0`, …); each card belongs to one |
| You ship with | **Deploy** on the Ship card: deploys the production branch as it is | **Prepare deploy**: reviews the version's cut, merges the release branch to `main` through a PR, asks for your yes, deploys, tags `v0.1.0`, rolls leftover cards to the next version |
| `main` | Where pull requests merge | Where Prepare deploy merges the release branch. New work stays on `staging-x.y.z` |
| Hotfixes | Just another card | Label a card `hotfix`: its PR goes straight to `main`. A fix already merged on a release branch: `@bigas hotfix KEY-123` cherry-picks it onto `main` |
| Extra repo workflows | `pr-review.yml` | `pr-review.yml`, `cherry_pick.yml`, `rebase_release.yml` |

Each Ship card in the cockpit shows the project's mode. **Go to production** on a development project previews and then does the switch:

1. opens one PR in the repo adding the release workflows (you merge it);
2. creates version `0.1.0` on the board, or uses the open version;
3. creates `staging-0.1.0` from the production branch;
4. sends new AI work for the project to that branch, the same way as `PROJECT_BRANCH_MAPPING=KEY:staging`. It's stored in the app, so there's no redeploy.

**Prepare deploy** then reviews that cut and merges `staging-0.1.0` to `main` through a pull request. **Release mode → Back to development** undoes step 4. The other changes stay.

A third mode exists for apps that need a full rehearsal: a **staging environment** built from production plus a database copy, then deployed. It is configured per project in `BIGAS_STAGING_ENV_MAP` ([how](docs/agent-setup.md#4-release-models)).

### Step by step

| Step | You do | You need |
|---|---|---|
| 1. Run locally | [MVP Quickstart](#mvp-quickstart-under-5-minutes): open `/board` and `/chat` | One LLM key |
| 2. Deploy | [Deploy to Cloud Run](#tutorial-deploy-your-first-bigas-server). GitHub has to reach Bigas for reviews and deploys | Google Cloud project, Firebase for sign-in |
| 3. Connect a repo | [`scripts/connect_repo.py`](#connect-a-github-repo), or ask a coding agent: [Set up with an AI agent](#set-up-with-an-ai-agent) | `GITHUB_TOKEN`, `CURSOR_API_KEY`, `BIGAS_ACCESS_KEYS`; a deploy workflow in the repo for the Ship card |
| 4. Work in development | Cards → PRs → merged to `main`; **Deploy** on the Ship card | |
| 5. Go to production | **Go to production** on the Ship card; merge the PR it opens | The same GitHub token as development |
| 6. Ship versions | Cards land on `staging-x.y.z`; **Prepare deploy** when the version is ready | |

Run `python scripts/bigas_doctor.py` at any step. It checks the instance and every connected repo, and gives a fix for each problem.

**Around the loop:** the cockpit (`/`) collects what needs you, what the AI is doing, every Ship card and the week's numbers. Chat (`/chat`) has Chief of Staff plus Product, CTO, CFO and DevOps. Objectives, Marketing and email outreach are optional ([`BIGAS_FEATURES`](#keep-it-focused-optional-areas)). Jira is optional too: connect it only if you already run a Jira board you want to keep.

---

## MVP Quickstart (under 5 minutes)

Try Bigas locally with **only an LLM API key** — no Google Cloud, Firebase, or Discord required.

**Blog-style walkthrough (fork → local MVP):** [docs/tutorial-set-up-a-virtual-ai-team.md](docs/tutorial-set-up-a-virtual-ai-team.md)

```bash
git clone https://github.com/mckort/bigas.git
cd bigas
python scripts/setup.py          # interactive wizard → writes .env
docker compose up --build        # or: pip install -r requirements.txt && python run_core.py
```

Open **http://localhost:8080**, sign in with any email and dev token **`bigas-dev-token`**. You land on the cockpit; chat is at `/chat`.

The setup wizard configures:

| Setting | Value | Why |
|---|---|---|
| `CHAT_STORAGE_MODE` | `memory` | No Firestore — chat history stays in-process |
| `CHAT_AUTH_MODE` | `dev` | No Firebase — use the dev token above |
| `CHAT_ENABLED` | `true` | Web app: cockpit at `/`, chat at `/chat` |
| LLM key | Gemini or OpenAI | Required — powers all agents |

Optional integrations are offered during setup; skip them to explore the cockpit, chat and `/board` first. The **native Kanban board is the default** — Jira is never required. Re-run `python scripts/setup.py` anytime, or add keys by hand, following [Add capabilities based on your needs](#add-capabilities-based-on-your-needs).

**Without Docker:** after `python scripts/setup.py`, build the frontend once (`cd frontend && npm install && npm run build && cd ..`), then `python run_core.py`.

For production on Google Cloud Run, see [Tutorial: deploy your first Bigas server](#tutorial-deploy-your-first-bigas-server).

---

## Set up with an AI agent

The fastest setup is to let a coding agent do it. Clone each product repo as a subfolder of one parent folder (scratch folders that are not git repos are fine next to them), open the Bigas clone in Claude Code, Cursor or Codex, and say:

> Set up Bigas. My repos are cloned under `~/Code`.

The agent reads [AGENTS.md](AGENTS.md) and follows [docs/agent-setup.md](docs/agent-setup.md). It drafts `bigas.portfolio.yaml` from that folder (GitHub remote, branch, deploy workflow), shows you the file so you can fix keys and drop repos, then plans every project in one pass. You paste secrets yourself. Cloud Run is a script too: billing, `gcloud auth login`, and the Firebase web app stay yours.

| Script | What it does |
|---|---|
| `python scripts/setup.py --noninteractive` | Writes a local `.env` from an LLM key already in the environment. No prompts |
| `python scripts/discover_portfolio.py` | Drafts `bigas.portfolio.yaml` from a folder of clones. Default folder: the parent of this repo |
| `bigas.portfolio.example.yaml` | Checked-in schema sample (synthetic keys). Copy to `bigas.portfolio.yaml` or set `BIGAS_PORTFOLIO_CONFIG` on Cloud Run |
| `python scripts/apply_portfolio.py` | Plans, then with `--apply` connects every project in that file |
| `python scripts/connect_repo.py` | The same plan or apply for one repo |
| `python scripts/setup_cloud.py --project PROJECT_ID` | Plans the Cloud Run plumbing. `--apply` creates it. `--deploy` runs `./deploy.sh` |
| `python scripts/bigas_doctor.py` | Checks the instance and every connected repo. `--json` for agents, `--offline` for config only. Exit 1 on failure; every problem comes with a fix |
| `python -m bigas setup status --json` | Machine-readable install state: active modules, storage/auth backends, missing env keys, next recommended step |
| `python -m bigas modules list` | Lists Fas 2 modules from `bigas/modules/*/module.yaml` and whether each is active in `BIGAS_MODULES` |
| `python -m bigas modules enable <name>` / `disable <name>` | Updates `BIGAS_MODULES` and appends comment-annotated placeholders for new keys (never prints secret values). Unset or `all` enables every module; `none` or an empty value enables none |
| `python -m bigas doctor --module <name> --json` | Same checks as the doctor script, filtered to one module |

You can run the same scripts by hand. An example portfolio is [docs/portfolio.example.yaml](docs/portfolio.example.yaml). The playbook doubles as a checklist.

---

## Connect a GitHub repo

Each product repo becomes a board project with a short key (`ACME` → cards `ACME-1`, `ACME-2`). Connecting it means some settings on Bigas and some in the repo:

```bash
python scripts/connect_repo.py --key ACME --repo acme/shop --name "Acme Shop" --deploy deploy.yml --webhook          # plan
python scripts/connect_repo.py --key ACME --repo acme/shop --name "Acme Shop" --deploy deploy.yml --webhook --apply  # do it
python scripts/bigas_doctor.py                                                                                      # verify
```

| Where | What | Gives you |
|---|---|---|
| Bigas `.env` | `JIRA_PROJECT_KEY(S)`, `BIGAS_JIRA_PROJECT_REPO_MAP`, `BIGAS_JIRA_REPO_BASE_BRANCH_MAP`, `BIGAS_PROJECT_NAME_MAP` | An ACME board whose AI columns open PRs on `acme/shop` |
| Bigas `.env` | `BIGAS_DEPLOY_WORKFLOW_MAP` (`--deploy`) | An ACME card under **Ship** and deploys from chat |
| Bigas `.env` | `PROJECT_BRANCH_MAPPING` | The branch Cursor starts from. `--branch master` writes `KEY:master`. `--versioned staging` writes `KEY:staging` (or use **Go to production** on the Ship card later). `DEFAULT:main` does not mean the repo's default branch |
| Repo | Actions variable `BIGAS_URL`, secret `BIGAS_API_KEY` | Workflows can call Bigas |
| Repo (a pull request on `bigas-setup`) | `.github/workflows/pr-review.yml`, plus `cherry_pick.yml` and `rebase_release.yml` with `--versioned` | Review → autofix → merge → Final approval on every PR |
| Repo (`--webhook`) | `workflow_run` webhook | Self-healing CI when an Actions run fails |

New projects start in [development](#development-and-production). Switch to production later with **Go to production** on the project's Ship card. The full checklist for one more project, with what each mode needs, is in [docs/agent-setup.md](docs/agent-setup.md#add-a-project-checklist).

Every new project needs its own `PROJECT_BRANCH_MAPPING` entry when its GitHub default branch is not `main`. Look the branch up (`gh repo view owner/repo --json defaultBranchRef`) and pass it as `--branch`. `connect_repo.py` then writes `KEY:master` (or whatever that branch is). `DEFAULT:main` only covers projects that are not named in the map. Leaving a `master` repo unnamed sends implement at `main`, which that repo does not have, so dragging a card to **In Progress (AI)** never starts an agent. AuraLearn is `AURA:master`. Fulfil Your Dream Adventure is `FYDA:master`.

Merge the setup pull request, restart Bigas (or `./deploy.sh`), and run the doctor. The repo needs a public Bigas URL (`BIGAS_PUBLIC_URL`), so connect repos after [deploying to Cloud Run](#tutorial-deploy-your-first-bigas-server). Release models, the staging-rehearsal setup and troubleshooting: [docs/agent-setup.md](docs/agent-setup.md).

---

## Keep it focused: optional areas

The core loop is always on: cockpit, board, chat with Product, CTO, CFO and DevOps, deploys and the weekly update. Three areas are optional:

| Area | What it adds |
|---|---|
| `marketing` | Marketing Analyst agent, GA4 and paid-ads reports (Google, Meta, LinkedIn, Reddit) |
| `objectives` | `/objectives` (OKRs) and the Monday OKR pulse |
| `outreach` | Board email outreach (also needs `ENABLE_OUTBOUND_EMAIL=true`) |

`BIGAS_FEATURES` unset keeps all three on in the UI. `BIGAS_FEATURES=none` hides all three optional areas in chat and the cockpit; routes stay registered until you use `BIGAS_MODULES`.

`BIGAS_MODULES` (preferred) limits what the server loads: blueprints, MCP tools, agents and Cloud Scheduler job endpoints. Unset or `all` matches existing deployments. Example: `BIGAS_MODULES=core,finance` runs the core loop plus the CFO agent and finance tools; marketing routes return 404. List manifests with `python -m bigas.modules.registry --validate`.

---

## Add capabilities based on your needs

Quickstart is chat plus Bigas's **own board** at `/board` and Objectives at `/objectives`. You do not need Jira — or any other SaaS — to start. Everything below is optional. Add **one** step, restart (`docker compose up`), try the prompt, then the next. Re-run `python scripts/setup.py` or paste the keys into `.env`.

**The board:** `/board` is the default work surface (set automatically when Jira env vars are unset). Connect Jira later only if you already run Jira and want Bigas to drive that board instead (`JIRA_*` plus `USE_INTERNAL_BOARD=false`). Same columns, same drag-to-AI loop, either way.

### 1. Development workflow

**Value:** Cards on `/board` become pull requests. The CTO reviews diffs, can loop autofix, and can open a hotfix when CI fails. You stay the merge gate.

**Need:**

- `GITHUB_TOKEN` — repo read/write (PR comments; implement fallback)
- `CURSOR_API_KEY` — drag a card to **In Progress (AI)** and get a PR
- In the product repo: run [`scripts/connect_repo.py`](#connect-a-github-repo), which adds [`docs/pr-review.caller.yml`](docs/pr-review.caller.yml) and sets `BIGAS_URL` + `BIGAS_API_KEY`

**Optional:** `DISCORD_WEBHOOK_URL_CTO`. Map a board project to a repo with `BIGAS_JIRA_PROJECT_REPO_MAP` when you have more than one repo (the name is historical — it works for the internal board too). Examples: [Friman investments (FRI)](docs/friman-investments-board.md), [AuraLearn (AURA)](docs/auralearn-board.md), [Pass or Fund (POF)](docs/pass-or-fund-board.md).

**Try:** open a PR, or on `/board` write a short Brief and drag to **In Progress (AI)**. In the CTO thread: *"Summarize my open PRs and flag blockers."*

Details: [from board card to merged PR](#walkthrough-from-jira-card-to-merged-pr), [from PR to ready to merge](#walkthrough-from-pr-to-ready-to-merge).

**Later:** DevOps — `BIGAS_DEPLOY_WORKFLOW_MAP` so chat can trigger the same GitHub Actions deploy you already run by hand.

### 2. CPO — product direction

**Value:** The quarter has a scoreboard. You name the Objective; Key Results hold the numbers; board cards link to a KR. The Product Manager researches, plans, writes progress updates and release notes. Agents do not start work because a KR is red — you still drag.

**Need:** step 1 (so planned work can ship). `/objectives` and `/board` already work after quickstart — **no extra key, and no Jira**, for the native board.

**Optional:**

- `DISCORD_WEBHOOK_URL_PRODUCT` — research, progress, release notes
- `BIGAS_PROJECT_ACTIVE_FIX_VERSION` — auto-assign a version on implement (internal board)
- Jira (`JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, `JIRA_PROJECT_KEY`) — **only if you already use Jira** and want that board instead of `/board`

**Try:** open `/objectives`, write the quarter in plain language, drag to **Research and describe (AI)**. In the Product thread: *"What should we ship this week to move the KRs?"*

Details: [from quarterly Objective to shipped work](#walkthrough-from-quarterly-objective-to-shipped-work).

### 3. Marketing

**Value:** A weekly read on the site — traffic, pages that are dying, and (if you add ads) spend across Google, Meta, LinkedIn, and Reddit — in the Marketing Analyst thread instead of four dashboards.

**Need:**

- `GA4_PROPERTY_ID`
- `GOOGLE_PROJECT_ID`
- `GOOGLE_SERVICE_ACCOUNT_EMAIL` with **Marketer** on that GA4 property

**Optional:** `DISCORD_WEBHOOK_URL_MARKETING`. Ad platforms for cross-platform spend (see below). `TARGET_KEYWORDS` for SEO. `X_ACCOUNTS` + credentials for approve/decline drafts.

**Google Ads (optional):** set `GOOGLE_ADS_DEVELOPER_TOKEN` and `GOOGLE_ADS_CUSTOMER_ID`. Auth is ADC — the Cloud Run service account (or your local `gcloud` user) must be invited into the Ads account or MCC. If you query a client account under a manager, also set `GOOGLE_ADS_LOGIN_CUSTOMER_ID`. Smoke-test with `GET /mcp/tools/google_ads_health_check` (lists accessible customer IDs). Then ask Marketing: *"Run a Google Ads portfolio report"* or *"Show Google Ads recommendations"*.

**Try:** in the Marketing thread: *"How did the site do last week?"* Then: *"Run a cross-platform marketing analysis"* once ads are connected.

Details: [GA4 setup](#ga4-setup).

### 4. Finance

**Value:** One weekly briefing of AI and cloud spend — list-price vs invoice, week-over-week, top drivers — from the CFO. You see whether Cursor, the LLM, and GCP are worth it before the bill surprises you.

**Need:** `BIGAS_USAGE_PROVIDERS` listing the sources you actually have. After step 1 the cheap start is `cursor` (same `CURSOR_API_KEY`).

**Then add, when you have them:**

- `llm_logs` — Cloud Logging `event: llm_usage` (needs GCP)
- `gcp_billing` — BigQuery billing export
- `tavily` — if that product is in the portfolio

**Optional:** `DISCORD_WEBHOOK_URL_CFO` (the report always lands in the CFO thread).

**Try:** in the CFO thread: *"What did we spend on AI last week?"*

Details: [docs/cto-ai-usage.md](docs/cto-ai-usage.md).

### 5. Model evaluation

**Value:** Rank flagship models (OpenAI, Anthropic, Gemini) on a real product prompt pack. First pack is VC Field Assistant living analysis. Results go to the Product Manager thread and Discord.

**Need:** the same LLM keys you already use (`OPENAI_API_KEY` / `GEMINI_API_KEY` / `ANTHROPIC_API_KEY`). Optional `TAVILY_API_KEY` (or `EVAL_TAVILY_API_KEY`) if a pack step searches the web.

**How:** drop a YAML file in `eval/*.pack.yaml`. Bigas runs the models. A pack may fetch a public URL and optionally web-search on a step — that is Bigas-side research, not an API in your product. The VFA pack scores the **prompt suite + Bigas web research**, not VFA's full citation backend.

**Try:** `python scripts/run_eval.py --pack vfa-living-analysis --dry-run`

Details: [eval/README.md](eval/README.md), [AI Model Evaluation Engine](#ai-model-evaluation-engine-cloud-scheduler).

---

## Why Google Cloud Run?

Bigas is built to sit mostly idle and burst occasionally: a weekly analytics report, a Jira card being dragged across a board a few times a day, an occasional PR review. That usage pattern is exactly what **Cloud Run** is priced for:

- **Scale to zero.** `deploy.sh` doesn't set `--min-instances`, so Cloud Run defaults to zero — you pay nothing while no request is in flight. There's no server running 24/7 waiting for the next Jira webhook.
- **Pay only for actual request time**, billed per-request in fractions of a second of CPU/memory, not per hour of a reserved VM. A founder running weekly reports and a handful of Jira/PR events a day typically stays inside Cloud Run's free tier or a few dollars a month.
- **One container image, one `gcloud run deploy`.** No cluster, no VM patching, no load balancer to configure — `deploy.sh` builds the image, pushes it to Artifact Registry, and deploys it in one shot.
- **Fits natively with the rest of the stack**: Cloud Scheduler triggers HTTP endpoints on a cron, Secret Manager can feed env vars at startup (`SECRET_MANAGER=true`), and GCS stores reports — all billed the same pay-per-use way.

None of this is required — the Flask app runs equally well on Fly.io, Render, a VPS, or your laptop via `python run_core.py`. Persistent chat history needs Firestore; locally you can use in-memory storage, or disable chat with `CHAT_ENABLED=false`. Everything else can stay stateless. Cloud Run is simply the path this project is opinionated and tested toward, because for the "one founder, spiky traffic" use case it tends to be the cheapest place to run it.

---

## Tutorial: deploy your first Bigas server

An agent (or you) can run the same steps with `python scripts/setup_cloud.py --project acme-bigas` (add `--apply` to create them, `--apply --deploy` to run `./deploy.sh`). Billing, `gcloud auth login`, and the Firebase web app stay manual. The rest of this section is the long form.

This walks through a real first deploy, end to end, using `acme-bigas` as a stand-in for your Google Cloud project ID — swap it for your own throughout.

### 1. Prerequisites

- [`gcloud` CLI](https://cloud.google.com/sdk/docs/install) installed and authenticated (`gcloud auth login`)
- Docker installed and running locally (`deploy.sh` builds the image on your machine and pushes it)
- A Google Cloud project (`gcloud projects create acme-bigas` if you don't have one yet)

### 2. Enable the APIs and create the plumbing

```bash
gcloud config set project acme-bigas

# APIs Bigas needs
gcloud services enable run.googleapis.com \
  analyticsdata.googleapis.com \
  artifactregistry.googleapis.com \
  storage.googleapis.com \
  secretmanager.googleapis.com \
  firestore.googleapis.com \
  identitytoolkit.googleapis.com

# Artifact Registry repo that deploy.sh pushes images to (region must match deploy.sh: europe-north1)
gcloud artifacts repositories create bigas-repo \
  --repository-format=docker --location=europe-north1
gcloud auth configure-docker europe-north1-docker.pkg.dev

# Runtime service account
gcloud iam service-accounts create bigas-runner \
  --display-name="Bigas Cloud Run runtime"

# Minimal roles — see the table below for why each is needed
gcloud projects add-iam-policy-binding acme-bigas \
  --member="serviceAccount:bigas-runner@acme-bigas.iam.gserviceaccount.com" \
  --role="roles/analyticsdata.reader"
gcloud projects add-iam-policy-binding acme-bigas \
  --member="serviceAccount:bigas-runner@acme-bigas.iam.gserviceaccount.com" \
  --role="roles/storage.objectAdmin"
gcloud projects add-iam-policy-binding acme-bigas \
  --member="serviceAccount:bigas-runner@acme-bigas.iam.gserviceaccount.com" \
  --role="roles/datastore.user"
```

| Role | Why the runtime service account needs it |
|---|---|
| `roles/analyticsdata.reader` | Read from the GA4 Data API |
| `roles/storage.objectAdmin` | Read/write/delete reports in the GCS bucket |
| `roles/datastore.user` | Read/write chat history in Firestore (needed when `CHAT_STORAGE_MODE=firestore`) |
| `roles/secretmanager.secretAccessor` | On each Secret Manager secret the Cloud Run service mounts (`deploy.sh` uses `--set-secrets NAME=NAME:latest`). `python scripts/sync_env_to_secret_manager.py` grants this to `bigas-runner` per secret. Optional `SECRET_MANAGER=true` at app startup is for non–Cloud Run hosts only. |

You (or your CI account) also need permission to *deploy* — typically `roles/run.admin` and `roles/iam.serviceAccountUser` on `bigas-runner`, granted to your own user or CI service account.

### 3. Configure environment variables

```bash
git clone https://github.com/mckort/bigas.git
cd bigas
cp env.example .env.acme-bigas
ln -sfn .env.acme-bigas .env
```

Edit `.env` and fill in, at minimum:

```bash
GOOGLE_PROJECT_ID=acme-bigas
GOOGLE_SERVICE_ACCOUNT_EMAIL=bigas-runner@acme-bigas.iam.gserviceaccount.com
GA4_PROPERTY_ID=123456789
GEMINI_API_KEY=your_gemini_api_key           # or OPENAI_API_KEY
DOCKER_REPO=bigas-repo
IMAGE_NAME=bigas
IMAGE_TAG=latest
```

See [Environment variables](#environment-variables) for the full list — Discord, Jira, GitHub, and ads platforms are all optional and only needed for the specialists you want to use.

### 4. Deploy

```bash
./deploy.sh
```

This builds the Docker image, pushes it to Artifact Registry, and runs `gcloud run deploy`. On success it prints your service URL.

### 5. Run your first report

```bash
curl -X POST https://your-service-url.a.run.app/mcp/tools/weekly_analytics_report
```

If `DISCORD_WEBHOOK_URL_MARKETING` is set, the report is posted to your Discord marketing channel. Try a second one to see the LLM answer an ad-hoc question against your live GA4 data:

```bash
curl -X POST https://your-service-url.a.run.app/mcp/tools/ask_analytics_question \
  -H "Content-Type: application/json" \
  -d '{"question": "Which country had the most active users last week?", "project_key": "GPWW"}'
```

From here: wire up [Jira automation](#walkthrough-from-jira-card-to-merged-pr) for the Product/CTO specialists, or [Cloud Scheduler](#automating-reports-with-cloud-scheduler) to run reports on a cadence instead of by hand.

---

## Environment variables

**Required (core):**

| Variable | Description |
|---|---|
| `GA4_PROPERTY_ID` | Default Google Analytics 4 property ID (Admin → Property Details). Used when no project is named. |
| `GOOGLE_PROJECT_ID` | Google Cloud project ID |
| `GOOGLE_SERVICE_ACCOUNT_EMAIL` | Service account email |

**LLM (at least one provider required):**

| Variable | Description |
|---|---|
| `GEMINI_API_KEY` | Gemini API key — **default LLM**; used when `LLM_MODEL` is unset or starts with `gemini-` |
| `OPENAI_API_KEY` | OpenAI API key — alternative; used when `LLM_MODEL` starts with `gpt-` |
| `ANTHROPIC_API_KEY` | Anthropic API key — used by model eval for Claude candidates. Add the name to `SECRET_MANAGER_SECRET_NAMES` |
| `LLM_MODEL` | Global default model; defaults to `gemini-3.1-pro-preview` if unset |

**Optional:**

| Variable | Description |
|---|---|
| `DISCORD_WEBHOOK_URL_MARKETING` | Discord webhook for marketing reports |
| `DISCORD_WEBHOOK_URL_PRODUCT` | Discord webhook for release notes, progress updates, and Jira AI research notifications |
| `DISCORD_WEBHOOK_URL_CTO` | Discord webhook for PR review / engineering notifications |
| `DISCORD_WEBHOOK_URL_CFO` | Discord webhook for the weekly AI/cloud cost briefing (optional; the report always lands in the CFO chat thread) |
| `STORAGE_BUCKET_NAME` | GCS bucket for report storage (default: `bigas-analytics-reports`) |
| `TARGET_KEYWORDS` | Colon-separated keywords for SEO analysis (e.g. `sustainable_swag:eco_friendly_clothing`) |
| `JIRA_BASE_URL` | Jira instance URL (optional — omit to use the native Kanban board at `/board`) |
| `JIRA_EMAIL` | Jira account email |
| `JIRA_API_TOKEN` | Jira API token |
| `JIRA_PROJECT_KEY` | Jira project key(s), comma-separated for the whole portfolio (e.g. `VFA,WAYW,BIG,REM,GPWW,GPW-PROD,FYDA,MYL,FRI,AURA,POF`). Per-request override via `project_key` / `project_keys`. With `SECRET_MANAGER=true`, update this secret — Cloud Run env is overwritten at startup. GPW-PROD is the store (`store.greenpromowear.com`); GPWW is the marketing site. POF is Pass or Fund (`passorfund.com`). |
| `JIRA_PROJECT_KEYS` | Same as `JIRA_PROJECT_KEY`; read first when both are set. Also lists the built-in board projects |
| `BIGAS_JIRA_AUTOMATION_ALLOWED_PROJECTS` | Projects whose cards may run AI steps. Unset: every project in `JIRA_PROJECT_KEY(S)` |
| `BIGAS_PROJECT_NAME_MAP` | Display names, e.g. `ACME:Acme Shop` (cockpit, chat) |
| `BIGAS_STAGING_ENV_MAP` | JSON staging-rehearsal environments. Format: [docs/agent-setup.md](docs/agent-setup.md#4-release-models) |
| `BIGAS_MODULES` | Modules to enable: `all` (default), `core`, or a comma list (`core,finance`, `core,development,product,marketing`, …). Disables routes and MCP tools for modules that are off. |
| `BIGAS_SCHEDULER` | `internal` (default locally/Docker — runs manifest `schedules:` in-process), `external` (default on Cloud Run — use Cloud Scheduler or cron), or `off`. See [docs/scheduler.md](docs/scheduler.md). |
| `BIGAS_SCHEDULER_TIMEZONE` | IANA timezone for internal manifest cron (default `Europe/Stockholm`). |
| `BIGAS_FEATURES` | **Deprecated.** Optional UI areas when `BIGAS_MODULES` is unset: `marketing`, `objectives`, `outreach`, `none` or `all`. See [Keep it focused](#keep-it-focused-optional-areas) |
| `BIGAS_PUBLIC_URL` | Public Bigas URL. Only read by `scripts/connect_repo.py` and `scripts/bigas_doctor.py` |
| `BIGAS_WORKFLOW_SOURCE` | Reusable `pr-review.yml` pin as `you/bigas@<full-commit-sha>` (written by `scripts/setup.py` / `connect_repo.py` from your clone). Bump connected repos with `python scripts/bump_workflows.py` |
| `USE_INTERNAL_BOARD` | `true` (default, even if `JIRA_*` is set) uses the native `/board`; set `false` to drive external Jira |
| `BIGAS_GA4_PROPERTY_MAP` | Optional `KEY:propertyId` map (comma-separated), e.g. `GPWW:473559548`. Chat/`ask_analytics_question` uses this per site. Unmapped projects return an error instead of querying another brand. |
| `JIRA_AUTOMATION_WEBHOOK_SECRET` | Shared secret for `jira_status_automation` (header `X-Bigas-Webhook-Secret`). Full setup: [docs/jira-automation.md](docs/jira-automation.md) |
| `PROJECT_BRANCH_MAPPING` | Branch Cursor implement and fallback PRs start from, one entry per project, e.g. `VFA:staging,GPW-PROD:develop,FYDA:master,AURA:master,DEFAULT:main`. Name every project whose GitHub default is not `main` (`KEY:master`). `DEFAULT:main` is only for projects you did not name. A `hotfix` label targets that repo's production branch instead. |
| `BIGAS_PROJECT_ACTIVE_FIX_VERSION` | Fallback only. Prefer **Releases** on `/board` (BIG-43). Used when a project has no default unreleased board version, e.g. `VFA:0.9.0,BIG:1.0.0` |
| `GITHUB_TOKEN` | GitHub token — PR review, Jira AI repo context, DevOps workflow dispatch (needs Actions write), and self-healing CI PR creation |
| `GITHUB_WEBHOOK_SECRET` | Shared secret for GitHub `workflow_run` webhooks (`X-Hub-Signature-256`). Falls back to `JIRA_AUTOMATION_WEBHOOK_SECRET` if unset |
| `ENABLE_SELF_HEALING_CI` | When `true` (default), process failed GitHub Actions runs and open hotfix PRs. Set `false` to disable |
| `BIGAS_CI_LOG_ZIP_MAX_BYTES` | Max workflow run log zip size to download (default 52428800 = 50 MB). Larger zips fall back to per-job log API |
| `BIGAS_DEPLOY_WORKFLOW_MAP` | Optional `PROJECT:file.yml,file.yml` map (pipe between projects), e.g. `VFA:deploy-backend.yml,deploy-web.yml\|BIG:deploy.yml`. Workflows are dispatched on the product repo unless `BIGAS_DEPLOY_REPO_MAP` overrides it. Unset = VFA + BIG defaults |
| `BIGAS_DEPLOY_REPO_MAP` | Optional `KEY:owner/repo` CSV. When set, `trigger_deployment` dispatches workflows on that repo instead of `BIGAS_JIRA_PROJECT_REPO_MAP`. Risk checks still compare the product repo. Used for VM sites (`mckort/gcp-single-vm-webstack`). |
| `X_ACCOUNTS` | Comma-separated X handles for weekly community posts (optional). Credentials via `X_CREDENTIALS_JSON` (recommended for Secret Manager) or `X_API_KEY` / `X_ACCESS_TOKEN_<ACCOUNT>` |
| `X_ACCOUNT_PROJECT_MAP` | Optional `handle:PROJECT` CSV mapping X accounts to Jira keys (e.g. `bigasmyaiteam:BIG,vcfieldassistan:VFA`). Unset: match handles to portfolio aliases. Only mapped products get a draft. |
| `X_POST_SIGNING_SECRET` | HMAC secret for Approve/Skip links. Falls back to `JIRA_AUTOMATION_WEBHOOK_SECRET` |
| `SERVER_URL` | Public Cloud Run URL (tests + Discord X-post approval links). `deploy.sh` injects it; not a secret |
| `MONITOR_URLS` | Comma-separated list of URLs to monitor (e.g. `https://site1.com,https://site2.com`) |
| `LINKEDIN_AD_ACCOUNT_URN` | Default LinkedIn ad account URN |
| `REDDIT_AD_ACCOUNT_ID` | Default Reddit ad account ID |
| `CHAT_ENABLED` | Enable web chat UI and API (default: `true`) |
| `GA4_MEASUREMENT_ID` | Optional GA4 **measurement ID** (`G-…`) for the Bigas web app. When set, chat and board send the `weekly_active_founder` event (once per ISO week per browser) so OKRs can track product engagement instead of raw sessions. Exposed to the SPA via `GET /api/auth/config`. |
| `CHAT_AUTH_MODE` | `dev` (local token), `local` (owner password + session cookie on VPS), or `firebase` (Firebase Auth JWT). Dev tokens are never accepted outside dev mode. |
| `BIGAS_SESSION_SECRET` | **Required** when `CHAT_AUTH_MODE=local`. Signs owner session cookies (`python -c "import secrets; print(secrets.token_urlsafe(32))"`). |
| `CHAT_STORAGE_MODE` | `memory` (local) or `firestore` (production) |
| `CHAT_DEV_TOKEN` | Required when `CHAT_AUTH_MODE=dev` (no in-app default). `scripts/setup.py` writes `bigas-dev-token` for local `.env`. |
| `CHAT_ALLOWED_EMAILS` | Comma-separated emails allowed to use chat in Firebase mode. Set to `*` to allow any Firebase user while keeping `CHAT_ADMIN_EMAILS` for admin-only actions. Falls back to `CHAT_ADMIN_EMAILS` if unset. `CHAT_ADMIN_EMAILS` is required in Firebase mode, so open access needs `CHAT_ALLOWED_EMAILS=*`. |
| `CHAT_ADMIN_EMAILS` | **Required** when `CHAT_AUTH_MODE=firebase` or `local` (app refuses to start without it). Comma-separated owner/admin emails; also gates global agent config updates. Defaults to `dev@bigas.local` in dev auth mode only. |
| `FIREBASE_PROJECT_ID` | Firebase/GCP project for Auth + Firestore (often the same as `GOOGLE_PROJECT_ID`; Cloud Run also sets `GOOGLE_CLOUD_PROJECT`) |
| `BIGAS_AGENT_GATEWAY` | `on` to give outside agents (Grok, scripts) limited access with approvals. Off by default; needs `BIGAS_ACCESS_MODE=restricted`. [docs/agent-gateway.md](docs/agent-gateway.md) |
| `DISCORD_WEBHOOK_URL_GATEWAY` | Optional. Discord webhook for agent approval requests (defaults to the Chief of Staff, then Product webhook) |
| `MCP_OAUTH_TOKEN_SECRET` | HMAC secret for Claude MCP OAuth access tokens (defaults to first `BIGAS_ACCESS_KEYS` entry; required outside `CHAT_AUTH_MODE=dev` if keys are only in Flask config) |
| `MCP_OAUTH_ALLOWED_HTTPS_REDIRECTS` | Comma-separated extra HTTPS redirect URIs for MCP dynamic client registration (in addition to Claude callbacks) |
| `FIREBASE_WEB_API_KEY` | Firebase **web** API key (public client key; also exposed via `GET /api/auth/config`) |
| `VITE_FIREBASE_API_KEY` | Same web API key — required at `./deploy.sh` Docker build time |
| `VITE_FIREBASE_AUTH_DOMAIN` | e.g. `your-project.firebaseapp.com`. **Required** in production (`/api/auth/config` has no fallback without the `VITE_` prefix) |
| `VITE_FIREBASE_PROJECT_ID` | Same as `FIREBASE_PROJECT_ID`; Docker build-arg |
| `BIGAS_CHAT_MODEL` | LLM model for chat / Chief of Staff (defaults to `LLM_MODEL`) |
| `BIGAS_EMAIL_IMAP_SERVER` | IMAP host for Chief of Staff inbox (e.g. `imap.migadu.com` for Migadu). In production, load via Secret Manager. |
| `BIGAS_EMAIL_USERNAME` | IMAP login (e.g. `cos@bigas.me`). In production, load via Secret Manager. |
| `BIGAS_EMAIL_PASSWORD` | IMAP password. Store in Secret Manager; do not put it in Cloud Run env. |
| `BIGAS_EMAIL_SMTP_SERVER` | SMTP host for sending COS replies (default `smtp.migadu.com`) |
| `BIGAS_EMAIL_SMTP_PORT` | SMTP port (default `465`) |
| `BIGAS_EMAIL_SYNC_USER_EMAIL` | Chat user email that receives overnight email triage (defaults to first `CHAT_ADMIN_EMAILS`) |
| `BIGAS_EMAIL_MAX_BODY_CHARS` | Max plain-text email body passed to the COS LLM (default `8000`) |
| `ENABLE_OUTBOUND_EMAIL` | When `true`, enables per-board SMTP outreach (Settings → Marketing email outreach) and Marketing Analyst MCP tools (`draft_marketing_email`, etc.) |
| `OUTBOUND_EMAIL_SEND_DELAY_SECONDS` | Pause between bulk sends (default `1.5`) to reduce provider throttling |
| `BOARD_EMAIL_SECRET` | Optional secret for encrypting board SMTP passwords at rest (defaults to first access key) |

Per-feature model overrides: `BIGAS_MARKETING_LLM_MODEL`, `BIGAS_RELEASE_NOTES_MODEL`, `BIGAS_PROGRESS_UPDATES_MODEL`, `BIGAS_CTO_PR_REVIEW_MODEL`, `BIGAS_CFO_AI_USAGE_MODEL`, `BIGAS_JIRA_RESEARCH_MODEL`, `BIGAS_CHAT_MODEL`. See `env.example`, the generated reference [`docs/reference/env.md`](docs/reference/env.md), and `bigas/llm/README.md`.

---

## GA4 setup

1. Go to **Google Analytics → Admin → Property Access Management**
2. Add your service account email with the **Marketer** role
3. Copy your **Property ID** (Admin → Property Details) into `GA4_PROPERTY_ID` (default / fallback) and, for multiple sites, `BIGAS_GA4_PROPERTY_MAP=GPWW:123456789,VFA:987654321`

> If you get a 403 error, wait a few minutes for permissions to propagate.

---

## Walkthrough: from quarterly Objective to shipped work

This is the flow that makes Bigas a **goal-oriented engine**: you name what winning the quarter looks like, Key Results hold the numbers, and humans and AI agents work the same board until those numbers move.

![Objectives scoreboard with Key Results, expected pace, and this-week / watch lists](assets/images/objectives.png)

**Objective** is its own issue type. **Epic stays Epic** — a delivery container, not a stand-in for the quarter's aim. Jira import keeps that split: Epic → Epic, Objective → Objective.

1. Open `/objectives` (or the project board) and write the Objective in plain language.
2. Drag it to **Research and describe (AI)**. Bigas loads that board's brand. A short tool loop looks up evidence (GA4, website, repo, open work) and proposes 2–4 Key Results as measurable from→to improvements. No canned metric kit. Numbers that are not in the evidence are marked unmeasured. The card moves to **Description approval (manual)**.
3. After you approve, drag to **Design and plan (AI)**. The same loop reads live status, updates KR `current` values, and opens concrete work items toward each KR — not a ticket named after the KR, and not a “wire weekly snapshot” card. Planning stops proposing new cards when linked open work hits `BIGAS_OKR_MAX_OPEN_CARDS` (default 5) and asks you to finish existing work first. The Objective moves to **Design approval (manual)**.
4. **Open on board** filters the board to that Objective; **Show on board** filters to one KR. You still drag cards. AI columns still research, plan, and implement — they do not auto-start because a KR is off track.
5. Monday's `weekly_okr_pulse` restates the mechanical scoreboard (including stale open cards past `BIGAS_OKR_STALE_CARD_DAYS`, with advisory comments on those tickets), then runs the tool loop on every Objective still in **In Progress (AI)**. It refreshes Key Result `current` values from GA4 plus optional **store** (GPW projects only), **Stripe**, and **Accounted** evidence (see `GPW_STORE_*`, `STRIPE_API_KEY`, `ACCOUNTED_*` in `env.example`), reasons **1–3 next steps per at-risk KR** (via the OKR plan model), and may open **To Do** cards for AI-doable gaps. Human gates are referenced by ticket key instead of cloning. It skips work that is already Done (including near-duplicate titles) or already live in site/repo evidence. It never auto-starts cards and never moves an Objective to Final approval or Done until every Key Result has reached its target. You can still edit `current` by hand. The dashboard shows on track / at risk / off track against expected pace. Every Chief, Product, and Marketing chat session is primed with that scoreboard (stale currents, unlinked Done, pending manual gates).

Humans decide. Agents execute the work you put in front of them. The Objective is the shared scoreboard.

6. When a KR-linked task reaches **Done**, set `okr_metric` (or link `parent_kr_id` so the KR metric is used) and optional `predicted_effect`. After `BIGAS_OKR_IMPACT_REVIEW_DAYS` (default 21), the monthly job or `POST /api/okr/impact-review/run` compares GA4 before/after the done date and posts **keep/kill/unclear** on the card. Learnings persist on the Objective and on **`/learnings`** (cross-project); research and plan read them first. Missing metrics → **unclear**, never invented.

---

## Walkthrough: from Jira card to merged PR

This is the flow that makes the **Product Manager** and **CTO** specialists work together: dragging a card triggers AI research, then AI design, then an AI-implemented pull request — with a human approval gate between every AI step. The default board is Bigas's own Kanban at `/board`. Jira is optional: same columns and the same drag if you already have a Jira project (`JIRA_*`, `USE_INTERNAL_BOARD=false`).

![Kanban board with To Do, AI research/plan columns, and KR-linked cards](assets/images/board.png)

Say you write a card with just a **Brief** — a couple of sentences on what you want and why — and drag it into the first AI column.

**Tasks / Bugs / Stories** use this implement-a-PR loop:

1. **`Research and describe (AI)`** — Bigas reads the Brief, researches the codebase/context, and writes an **AI Research** section onto the issue (your Brief is left untouched). When **objectives** are enabled and the project has active Objectives with Key Results, Bigas may conservatively auto-link an unlinked card to exactly one KR (confidence ≥ `OKR_AUTO_LINK_THRESHOLD`, default 0.8) and note the link in the research text; manual KR links or clears are never overwritten. The card moves itself to **Description approval (manual)** and posts to your `bigas-pm` Discord channel and the Product Manager chat. You read the research, edit if needed, and drag the card forward yourself.
2. **`Design and plan (AI)`** — Bigas reads Brief + Research + repo context and writes an **AI Plan**: the concrete implementation approach. Moves to **Design approval (manual)**, posts to `bigas-cto` and the CTO chat. Again, a human reviews and approves by dragging the card.
3. **`In Progress (AI)`** — Bigas launches a Cursor cloud agent against the repo mapped to this Jira project, waits on that request until the agent finishes (Cloud Run CPU), and opens a pull request. If Cursor cannot auto-create the PR after pushing the branch, Bigas opens it with `GITHUB_TOKEN`. The PR link is commented on the issue; you get pinged in `bigas-cto` and the CTO chat. **Simple tickets can skip steps 1–2:** a title, short brief, and/or screenshot is enough — drag straight from To Do to this column and Cursor implements the smallest matching change.
4. Once the CTO specialist's autofix loop reports the PR is **ready to merge**, Discord pings you. The card stays in **In Progress (AI)** until the PR is **merged** (Bigas auto-merge, GitHub auto-merge after checks, or a human merge). Then Bigas finds the ticket key from the PR title or branch and moves the card to **Final approval (manual)**. How that review/autofix loop works: [from PR to ready to merge](#walkthrough-from-pr-to-ready-to-merge).

**Epics** take a different path (Goal Engine). Dragging an Epic into those same AI columns does **not** launch a Cursor implement agent. Instead Bigas creates child Tasks linked to the Epic, then (once the Epic is In Progress) posts a weekly progress report. Details: [Proactive Goal Engine](#proactive-goal-engine-cloud-scheduler). Quarterly aims are **Objectives**, not Epics — see [from quarterly Objective to shipped work](#walkthrough-from-quarterly-objective-to-shipped-work).

Every AI step lands in a column with **"(manual)"** in the name — cards do not advance without a human drag. Merging the PR stays manual unless you enable `BIGAS_CTO_AUTO_MERGE` (see [cto-autofix.md](docs/cto-autofix.md)).

**From chat:** agents read your ask, call tools for facts, then answer — they do not paste a raw lookup as the reply. Any specialist or Chief of Staff can look up tickets/Epics with `lookup_ticket` (one key, several keys, or a range like `BIG-15 to BIG-18`) and create a Task, Feature, Bug, or Improvement with `create_ticket` (Marketing sets `marketing=true`). Use **Improvement** for polish, UX, copy, and other upgrades to existing behavior; **Feature** stays for new user-facing product work. Parent is optional: link an Epic only when the new work belongs under that goal; otherwise create a standalone ticket. When discussing a ticket, the reply includes the ticket title as a Markdown link and a **Move to next column** button as a footer. Clicking it advances the issue one workflow step (same as dragging on the board) and logs the move in the chat **Activity** sidebar.

**Prompt workstream:** by default Bigas uses **product** Research/Design/Implement prompts. Add the Jira label `marketing` on website/SEO/content issues to switch to marketing-oriented prompts (audience, copy, SEO, site files in the repo).

Under the hood, each column is wired the same way: a **Jira Automation** rule (not the admin "Webhook listener") does a **Send web request** to `jira_status_automation` whenever an issue enters that status. One rule per AI status, same URL and headers, different trigger:

```bash
curl -X POST https://your-service-url.a.run.app/mcp/tools/jira_status_automation \
  -H "Content-Type: application/json" \
  -H "X-Bigas-Webhook-Secret: $JIRA_AUTOMATION_WEBHOOK_SECRET" \
  -d '{
    "issue_key": "PROJ-123",
    "to_status": "Design and plan (AI)",
    "sync": true
  }'
```

For the exact column names, the project → repo mapping, the Jira Automation rule JSON, and the daily AI-run quota, see **[docs/jira-automation.md](docs/jira-automation.md)**.

### Board releases on the internal board (BIG-43)

Production versions live on **`/board` → Releases** (per project: VFA, BIG, …), not in Cloud Run env. Create `0.9.0` there when you start collecting work for that cut. The board starts empty — nothing is backfilled.

**Versioning** is `X.Y.Z`: `X` is a major, `Y` is the product release, `Z` is bugfix only. Several unreleased versions can exist at once. Mark one **default** if new Implement work should get it automatically; otherwise leave the ticket version empty and pick it on the card.

Each card shows its release. The ticket field is a dropdown of project versions.

**Closing a version** happens when you **Ship** it on the board (GitHub release + deploy; the board closes after that deploy is green), when you **Mark released** (close the board cut without deploying — use this if prod already has the cut), when a **successful prod deploy** runs on that semver tag (`v0.9.0` / `release_version=0.9.0`), or when a **prepare deploy** of that version finishes green on `main`. A normal deploy of `main` without a version still does **not** close a cut (VFA deploys often; that would kill the active release).

On close Bigas:

1. Creates GitHub Release `vX.Y.Z` on the mapped product repo if it is missing (`GITHUB_TOKEN` + `BIGAS_JIRA_PROJECT_REPO_MAP`).
2. Marks the board release as released.
3. Moves **open** tickets still on that exact version to the **next product minor** (`0.9.0` / `0.9.1` → `0.10.0`; after `1.0.0` → `1.1.0`). Creates that minor if needed. Done and Final approval tickets stay on the shipped version.
4. Posts the moved keys to the **DevOps** chat thread.

Deleting a release on the board (including a released one) only removes the board record. **GitHub is the source of truth** for shipped tags.

`BIGAS_PROJECT_ACTIVE_FIX_VERSION` is a fallback when the board has no default unreleased version (Jira Cloud still uses its own Fix Versions).

### Staging branch, fix versions, and hotfixes (BIG-42)

Some products (e.g. VC Field Assistant) accumulate features on **versioned staging branches** while **`main`** stays production-ready. `PROJECT_BRANCH_MAPPING=VFA:staging` is a prefix: a ticket on board release `0.2.3` opens its PR against **`staging-0.2.3`**. The first ticket on a new version creates that branch from **`main`**. `prepare deploy VFA 0.2.3` merges only `staging-0.2.3` → `main`, so later work on `0.3.0` stays off the cut. As soon as prepare starts (before the release-PR review), Bigas **soft-locks the cut for new PRs** with `pr_locked` on the board release so `lookup_board_releases` moves `pr_base` / `forbidden_pr_bases` to the next version; only review fixes for tickets already in the cut may still land. After that merge lands on `main` (or the branch is already on `main`), Bigas adds a GitHub ruleset on `staging-0.2.3` when the repository plan allows one. The board cut stays unreleased until deploy succeeds. After that deploy is green, Bigas rebases newer `staging-*` branches onto the new `main` (`rebase_release.yml`). Conflicts open a `bigas-rebase/*` PR and launch Cursor to resolve them.

| Setting | Purpose |
|---|---|
| `PROJECT_BRANCH_MAPPING=VFA:staging,GPW-PROD:develop,FYDA:master,AURA:master,DEFAULT:main` | Cursor implement + fallback PRs target `staging-{version}` for VFA, `develop` for the GPW store, and `master` for FYDA and AuraLearn. Unnamed projects use `DEFAULT` (`main`), not each repo's GitHub default |
| Board **Releases** (or Jira Fix Version) | Ticket version selects the staging branch (`staging-0.2.3`). Default unreleased version, or `BIGAS_PROJECT_ACTIVE_FIX_VERSION` as fallback |
| `hotfix` Jira/board label | Routes that issue's PR straight to `main`, skipping staging |
| `@bigas hotfix VFA-123` / `POST cherry_pick_hotfix` | Cherry-picks a merged staging PR onto `main` and opens a hotfix PR |
| `create_release_notes` + `create_github_release: true` + `mark_released: true` | Semver GitHub Release plus mark the version released (board carry-forward + Jira when configured) |

Copy [`.github/workflows/cherry_pick.yml`](.github/workflows/cherry_pick.yml) and [`.github/workflows/rebase_release.yml`](.github/workflows/rebase_release.yml) into product repos that use staging. Bigas dispatches those workflows via `workflow_dispatch`. The oldest open cut still copies unversioned `staging` when that branch is ahead of `main` (one-time migration); newer versions always start from `main`.

Two more Product tools round out the flow once you're shipping regularly:

```bash
# Fix Version → release notes + blog draft + social copy (X, LinkedIn, Facebook, Instagram)
curl -X POST https://your-service-url.a.run.app/mcp/tools/create_release_notes \
  -H "Content-Type: application/json" \
  -d '{"fix_version": "1.2.0", "create_github_release": true, "mark_released": true, "project_key": "VFA"}'

# Cherry-pick one staging fix to main (after merge on staging)
curl -X POST https://your-service-url.a.run.app/mcp/tools/cherry_pick_hotfix \
  -H "Content-Type: application/json" \
  -d '{"issue_key": "VFA-123"}'
```

`progress_updates` does the same for issues moved to Done in the last N days, posting a team progress summary to Discord and — when chat is enabled — the Product Manager thread.

```bash
# Last week's git activity → X draft → Discord Approve / Decline
curl -X POST https://your-service-url.a.run.app/mcp/tools/generate_weekly_x_post \
  -H "Content-Type: application/json" \
  -d '{"days": 7}'
```

The LLM drops minor bug fixes. If there is something worth posting, Bigas stores the draft in GCS and sends a Discord link to the **marketing** channel. **Approve** publishes to the configured X accounts; **Decline** deletes the draft (you can still copy the Discord text and post by hand). GET on the link only shows a preview so Discord unfurls cannot publish.

---

## Walkthrough: from PR to ready to merge

This is the **CTO** specialist: a GitHub Action in the *product* repo calls Bigas on every PR open/push. Bigas posts one review comment, optionally loops a Cursor cloud agent until the review is clean, then pings Discord. When the PR is merged, the linked ticket moves to Final approval.

Call [.github/workflows/pr-review.yml](.github/workflows/pr-review.yml) from the product repo (copy [docs/pr-review.caller.yml](docs/pr-review.caller.yml) — do not duplicate the implementation). Set Actions variable `BIGAS_URL` and secret `BIGAS_API_KEY`. Autofix is on by default (`BIGAS_AUTO_FIX` defaults to `true`). Bigas needs `GITHUB_TOKEN` (and `CURSOR_API_KEY` for autofix). On the next PR:

1. **Review** — `review_and_comment_pr` reads the PR diff, posts or updates a **single** GitHub comment (marker-based, so re-runs do not spam), and notifies `bigas-cto` on Discord.
2. **Clean review** — if Blockers, Important, **and** Minor are empty, Discord says **ready to merge**. Leftover Minor after two nits-only autofix rounds, or at the five-round cap, is also treated as ready. Optional: `BIGAS_CTO_AUTO_MERGE=true` squash-merges from the Actions loop (or enables GitHub auto-merge if checks are still pending). A chat/MCP review does not merge. Squash always uses the **current PR title plus number** (`VFA-59: … (#198)`), so a repo default that prefers the first branch commit cannot drop the ticket key. When the PR is merged (auto-merge or someone else merges), the linked card moves to **Final approval (manual)**. PRs without a key get a board ticket first; that ticket is stamped with the versioned feature branch, the board default, or the lowest unreleased version.
3. **Autofix** — on by default (`BIGAS_AUTO_FIX` defaults to `true`; set `false` to skip). If the review has Blockers/Important, or leftover Minor, `autofix_pr` launches a Cursor cloud agent on the same branch; Actions polls `autofix_followup` until the agent finishes, then Bigas re-reviews (including when the agent finishes without a new commit, so stale findings can be dismissed). Up to five `[bigas-autofix]` rounds; leftover Minor also gets up to two `[bigas-autofix] [nits-only]` rounds, then auto-merge may accept the leftover nits. A failing check (including timed out, cancelled, or action required) can start another round only while that cap remains. After five rounds with Blockers/Important still open, or with CI still failing, Discord/Jira ask you to handle it manually. A clean review that auto-merges from `autofix_pr` moves the linked ticket to Final approval once the merge lands. Autofix commit subjects start with the ticket key (`VFA-53: [bigas-autofix] …`) so prepare-deploy can match git to the board.
4. **No duplicate cycles** — autofix commits use `[bigas-autofix]` in the subject, so the workflow **skips** those pushes while another review run is still in flight. Re-review stays with that job instead of starting a second cycle. If the owner job timed out, the next synchronize re-enters review. Actions polls each autofix agent for up to ~60 minutes. Every other review waits `BIGAS_REVIEW_SETTLE_SECONDS` (default **120**, including a single commit) so a burst of pushes becomes one review. Pass workflow input `settle_seconds` to override; `0` skips the wait.

Fully clean LGTM reviews do not launch autofix. Leftover Minor / nits launch up to two extra autofix rounds; if they remain after those two rounds or the five-round cap, the PR is treated as ready to merge. Post-autofix reviews verify the previous Bigas comment instead of inventing a fresh nit list. Dead/unused code introduced or left unused by the PR is classified as **Important** (so it is fixed before merge), not Minor — but only when the diff itself shows it is unused.

Setup, request bodies, and model/token knobs: **[docs/cto-pr-review.md](docs/cto-pr-review.md)**. Loop, cooldown, guards, and auto-merge: **[docs/cto-autofix.md](docs/cto-autofix.md)**. Cost rollups: **[docs/cto-ai-usage.md](docs/cto-ai-usage.md)**.

---

## Walkthrough: from chat to production deploy

This is the flow that makes the **DevOps** specialist work: you ask in chat, Bigas never SSH:es into a server, and GitHub Actions runs the **same deploy scripts** you already use locally.

![DevOps chat: deploy risk check, confirm, and activity sidebar](assets/images/chat-devops.png)

Think of three layers:

1. **Chat is the remote control.** You talk to **DevOps** (or **Chief of Staff**, who delegates). Bigas does not run `gcloud` or `firebase` itself. It (a) diffs git for risky files (migrations, lockfiles, deploy config), (b) tells GitHub “run these workflows on `main`”, (c) HTTP-checks the live URL when you ask for status later.
2. **GitHub Actions is the workshop.** Target repos need workflow files with `on: workflow_dispatch` (manual/API start, not only on push). For VC Field Assistant that is `deploy-backend.yml` and `deploy-web.yml`, which wrap `deploy-vcfieldassistant-backend.sh` and `deploy-vcfieldassistant-web.sh`. For **Bigas itself** (`BIG`) that is `deploy.yml`, which wraps `./deploy.sh` (Docker build + Cloud Run `mcp-marketing`). A GitHub-hosted runner checks out the repo, logs into GCP, writes env files from GitHub secrets, and executes those scripts.
3. **Three identities, three jobs.** Your **`GITHUB_TOKEN`** in Bigas only needs Actions write so it can *press the button*. A dedicated GCP deploy service account (GitHub OIDC / Workload Identity — no JSON key in secrets) is allowed to push images and `gcloud run deploy`. The **runtime** service account is still what the app uses in production; the deploy account may impersonate it only while deploying.

**Map:** `BIGAS_JIRA_PROJECT_REPO_MAP` says which GitHub repo a Jira project is. `BIGAS_DEPLOY_WORKFLOW_MAP` says which workflow filenames to dispatch (VFA defaults to the two files above if unset; include `BIG:deploy.yml` for this repo and `AURA:deploy.yml,eas-preview-ios.yml` for AuraLearn). `BIGAS_DEPLOY_REPO_MAP` optionally points those workflows at a different repo — used for GPWW/FYDA/REM/MYL/FRI/POF, which deploy by SSHing to the shared VM in `multiple-websites-491407` via `mckort/gcp-single-vm-webstack` `deploy.yml` (FRI and POF default to that infra repo in code). BIG and AURA dispatch `deploy.yml` on their own repos (Cloud Run). AuraLearn’s default branch is `master`. Workflows must exist on the **infra repo default branch** (or the product default branch for BIG and AURA) or dispatch returns 404. When the deploy repo differs, Bigas dispatches on that default branch and passes `site=<product-repo-name>` plus `ref=<product-branch>` so `deploy.sh` only pulls that app at the requested ref. POF sends `site=pass-or-fund`.

**One-time setup on the product repo** (example: vcfieldassistant or this repo): add the workflow YAML, then run that repo’s `./scripts/setup-github-actions-deploy.sh` so it creates the deploy service account, binds GitHub OIDC, and uploads `.env` as an Actions secret. Re-run the script when those files change. For Bigas itself, also sync `BIGAS_DEPLOY_WORKFLOW_MAP` to Secret Manager so the running instance can resolve project `BIG`.

In chat after that: ask DevOps to check deploy risk for VFA or Bigas, confirm if the risk level is medium/high, then deploy. Bigas returns the Actions run URL; don’t wait in the same turn for a long build — ask for status (and a site health check) when it should be done.

**Staging environment.** This is a real stack you build and tear down, not a git branch named `staging-x.y.z`. Type **prepare staging**, **update staging**, **teardown staging**, or **prepare deploy GPW-PROD** (or open **Prepare deploy**, pick the project, and choose the command). With one configured project the project key is optional. With more than one, name it: **prepare staging GPW-PROD**. Prepare staging reviews the candidate branch against production and, when that review is clean, dispatches the project's prepare workflow (for GPW-PROD: build staging from the live production image and a production database copy). Update staging deploys that reviewed SHA, runs migrations, and leaves maintenance on if the post-check fails. Teardown asks, then destroys only that staging stack. Prepare deploy requires the green rehearsal, takes a production backup, asks, then deploys with maintenance on until the post-check is green. A failed update or production deploy starts autofix and does not turn maintenance off.

Projects live in code as `DEFAULT_STAGING_ENVS` (`bigas/resources/devops/gpw_pipeline.py`). `BIGAS_STAGING_ENV_MAP` is a JSON object that adds or replaces entries:

```json
{"DEMO":{"repo":"example/demo","candidate_branch":"develop","production_branch":"main","staging_url":"https://staging.example.com","production_url":"https://example.com","workflows":{"prepare_staging":"prepare-staging.yml","update_staging":"update-staging.yml","teardown":"teardown-staging.yml","backup":"backup-production.yml","deploy_production":"deploy-production.yml"}}}
```

Each product repo owns those workflow files. Bigas only dispatches them. GPW-PROD is the built-in entry (`develop` → staging at `staging.greenpromowear.com`, production branch `production`).

**Versioned prepare-deploy.** Type `prepare deploy VFA 0.1.0` (or use the composer **Prepare deploy** shortcut: project + version). DevOps opens a PR from the feature branch (`staging` for VFA) onto `main` when that branch is ahead (and says so in chat — it never silently skips), puts cut ticket keys on the PR and squash commit, runs CTO review + autofix, and merges when the review is clean. It then posts the tickets on that board release (**Done** and **Final approval** are in the cut — Final approval is tested in prod before Done), compares those keys to commits between prod deploy tags and `main`, shows what `yes` will deploy, and runs a risk check. If the feature branch was not merged because `main` already had it and there is nothing to ship versus prod, it stops instead of asking to deploy empty; when `main` is ahead of prod it still asks, with warnings for cut tickets missing from git. Otherwise it always asks before deploying `main` (even when risk is low and the cut matches git), and calls out leftover open tickets, cut tickets missing from git, or extra commits without a ticket on that version. A **yes** after prepare starts that cut's deploy (leftover social drafts from an earlier version do not steal the confirm). Chat posts Actions run links and per-workflow progress, then post-check. After a green deploy and healthy post-check it closes that board version (GitHub Release `vX.Y.Z`), leaves leftover open cards out of the cut (moves them to the next *existing* unreleased version, or clears the version if none exists), posts customer release notes, and asks whether you want blog/social drafts for that version. **Yes** stores an X Approve/Decline draft (same review page as weekly X posts) and shows other channels as copy only. A plain `deploy VFA` without a version still does not close a release.

MCP equivalents:

```bash
curl -X POST https://your-service-url.a.run.app/mcp/tools/check_deployment_risk \
  -H "Content-Type: application/json" \
  -d '{"project_key": "VFA"}'

curl -X POST https://your-service-url.a.run.app/mcp/tools/trigger_deployment \
  -H "Content-Type: application/json" \
  -d '{"project_key": "VFA"}'

curl -X POST https://your-service-url.a.run.app/mcp/tools/get_deployment_status \
  -H "Content-Type: application/json" \
  -d '{"repo": "mckort/vcfieldassistant", "run_id": 123456789}'

curl -X POST https://your-service-url.a.run.app/mcp/tools/check_website_health \
  -H "Content-Type: application/json" \
  -d '{"url": "https://vcfieldassistant.com"}'
```

Tool internals: **[docs/architecture.md](docs/architecture.md)** (DevOps). Product-repo wiring: that repo’s README (GitHub Actions deploy).

### Walkthrough: self-healing CI/CD (failed GitHub Actions → hotfix PR)

When a GitHub Actions workflow fails on a branch, Bigas can autonomously analyze the logs, map the failure to the triggering commit diff, and open a hotfix PR via the **DevOps** agent.

1. **Configure a GitHub webhook** on each repo you want monitored:
   - Payload URL: `https://your-bigas-url/mcp/tools/github_workflow_run`
   - Content type: `application/json`
   - Secret: same value as `GITHUB_WEBHOOK_SECRET` in Bigas (or reuse `JIRA_AUTOMATION_WEBHOOK_SECRET`)
   - Events: **Workflow runs**
2. **Set env vars** on Bigas:
   - `GITHUB_TOKEN` — needs `actions:read`, repo contents read/write, and pull request write
   - `GITHUB_WEBHOOK_SECRET` — shared secret for `X-Hub-Signature-256` verification
   - `ENABLE_SELF_HEALING_CI=true` (default; set `false` to disable)
   - Optional: `BIGAS_CI_LOG_ZIP_MAX_BYTES=52428800` (50 MB default) — skip large log zips and fall back to per-job logs
3. **What happens on failure:** GitHub sends a `workflow_run` event with `conclusion: failure`. Bigas ignores successful/pending runs and branches named `bigas-hotfix/*` (infinite-loop prevention). A background job fetches failed job logs, loads the commit diff, and the DevOps agent calls `create_github_pr` on `bigas-hotfix/run-{run_id}`.
4. **Human review:** PRs are never auto-merged. Review the proposed fix like any other PR.

Poll async jobs with `POST /mcp/tools/self_healing_ci_job` and `{"job_id": "..."}` when the webhook returns `202`.

---

## MCP endpoint

MCP clients (Claude, Cursor, Grok Bot, etc.) connect with Streamable HTTP (JSON-RPC over `POST /mcp`):

- **POST /mcp** — JSON-RPC: `initialize`, `notifications/initialized`, `tools/list`, and `tools/call`.
- **GET /mcp** — Returns `405 Method Not Allowed`. Long-lived SSE is not used; it blocked the Cloud Run worker and is not supported by Cursor Cloud / Grok Bot.
- **GET /.well-known/mcp.json** — Server card (public). Restricted mode still requires a key on `POST /mcp`.
- **GET /.well-known/oauth-protected-resource** and **GET /.well-known/oauth-authorization-server** — OAuth discovery for Claude.ai / Claude Desktop custom connectors (RFC 9728 / RFC 8414).
- **POST /oauth/register**, **GET /oauth/authorize**, **POST /oauth/token** — Dynamic client registration, Bigas sign-in (same allowlist as chat, or an access key), and PKCE token exchange.

Tools are the same as in the HTTP API. Outside explicit local dev (`BIGAS_ENV=local` on your laptop), Bigas defaults to **restricted** access; Cloud Run and `deploy.sh` always require `BIGAS_ACCESS_MODE=restricted` and `BIGAS_ACCESS_KEYS`. When access is restricted, clients may authenticate in either of these ways:

- **Access key** (Cursor, Grok Bot, Cloud Scheduler): send `X-Bigas-Access-Key` or `Authorization: Bearer <key>` on `POST /mcp` and protected `/mcp/tools/*` routes. **Do not** put keys in URL query parameters (`?access_key=`) — they end up in access logs.
- **OAuth** (Claude custom connectors): leave the connector Client ID empty. Claude registers itself, you sign in on `/oauth/authorize`, and Claude sends the issued Bearer token.

OAuth clients, authorization codes, and refresh tokens use the same persistence rules as chat: `CHAT_STORAGE_MODE=firestore`, or Firestore when a GCP project id is set (`FIREBASE_PROJECT_ID`, `GOOGLE_PROJECT_ID`, or `GOOGLE_CLOUD_PROJECT` on Cloud Run). Set `MCP_OAUTH_TOKEN_SECRET` (or rely on `BIGAS_ACCESS_KEYS`) in production; optional `MCP_OAUTH_ALLOWED_HTTPS_REDIRECTS` extends HTTPS callback allowlists beyond Claude defaults.

Cursor IDE: `~/.cursor/mcp.json` with `"type": "http"` and the access header. Grok Bot / Cloud Agents: add the same URL and header at [cursor.com/agents](https://cursor.com/agents) (they do not inherit the IDE file).

**Outside agents with limits.** To let Grok Bot or another agent use Bigas without full access, turn on the agent gateway (`BIGAS_AGENT_GATEWAY=on`). In the cockpit, **Outside agents → Connect** gives each agent a token, a level preset (Look, Propose or Operate), and optional **per-project** and **per-service** caps (for example Operate on GPWW but Off on VFA, or GA4 Read with Google Ads Off). Use that `bga_` token only for the outside agent — your own Cursor Desktop keeps the owner access key, or board claims will show the wrong agent. While Bigas implement still holds an active claim on a card, Outside Agents cannot claim it. A force-release, or a finished run that drops the claim, lets them claim again. A call that names several projects is limited to the strictest of them, and Deploy or Releases must be on Write before a deploy or hotfix can wait for approval. `get_job_status` and `get_job_result` are global and do not need a project. Operate projects can ask to deploy, and each request waits in **Needs you** until you approve it. Optional per-agent **monthly budgets** warn at 80% (Discord **bigas-pm**) and auto-pause at 100% until the next month or you resume; your own Cursor and Claude are never blocked. Setup and details: [docs/agent-gateway.md](docs/agent-gateway.md).

Claude.ai / Claude Desktop: add a custom connector pointing at `https://your-service-url/mcp`. Do not paste an OAuth Client ID — Bigas supports Dynamic Client Registration. Sign in with the same Google/email account you use on the Bigas site (or the access key).

---

## Chat web interface

Bigas includes a **clean, brand-aligned web chat UI** (when the frontend is built). Signed-out visitors see a one-page **marketing landing** at `/` (fork-and-run quickstart, product surfaces, FAQ); sign in at `/login`. After login, `/` is the cockpit and chat is at `/chat`. Static SEO assets live in `frontend/public/` (`robots.txt`, `sitemap.xml`) and `frontend/index.html` (Open Graph, Twitter cards, SoftwareApplication JSON-LD). The interface uses the Bigas logo palette (white, `#73cdfb` blue, and black). Chat with your **Chief of Staff** agent, or talk directly to **Marketing**, **Product**, **CTO**, **CFO**, and **DevOps** specialists — each with their own icon. The UI is **mobile-responsive** (phones and small tablets): use the bottom tab bar to switch between Cockpit, Chat, Board and Objectives. On iOS/Android you can **Add to Home Screen** (PWA) for a standalone app experience.

| Feature | Description |
|---|---|
| **Chief of Staff** | Answers general questions via your configured LLM; knows the full Jira/GitHub/site catalog; **live Objectives and KR health are injected into every session**; can file Jira Task/Bug issues; delegates domain tasks to specialists |
| **Direct agent chat** | Start a thread with any specialist; they use the same MCP tools as Discord/cron workflows. Product and Marketing also receive the live OKR scoreboard so they cannot plan a week without knowing which KRs are red |
| **Agent settings** | Edit each agent's name and goals/responsibilities from the UI |
| **Activity feed** | Discord notifications (PR reviews, uptime alerts, reports) are mirrored into a sidebar timeline. PR review, autofix, and pipeline cards (Ready to merge, Final approval, auto-merge) stay in Activity and Discord — they are not posted into the CTO chat thread. Events older than 7 days are deleted by a weekly `cleanup_old_activity` job, which also deletes chat messages older than 7 days. |
| **Unread dots** | A small black dot appears next to a specialist when that thread has incoming messages since you last opened it (including from another browser tab). Your own messages do not light it up. The first visit seeds “seen” so existing history does not mark everything unread. |
| **Starter prompts** | When the last hour is empty, the thread shows clickable example questions (e.g. summarize PRs, draft a tweet, GA4 traffic). If older messages remain, it also offers “Get 5 latest messages” |
| **Kanban board** | Native task pipeline at `/board` — multiple boards per project plus a personal list. Project boards mirror Jira AI columns (research, design, implement); personal boards use a simple To Do → Done flow without agent automation |
| **Objectives** | Quarterly OKR dashboard at `/objectives`. Each Objective has Key Results you sign off; tasks on the board link to a KR. Open an Objective or KR on the board to filter the work that moves the number |
| **Persistent history** | Threads and messages stored in Firestore (or in-memory for local dev). Opening a chat loads the last hour; messages older than 7 days are deleted |

### Setup

**Local**

1. Run `python scripts/setup.py` (or set `CHAT_ENABLED=true`, `CHAT_AUTH_MODE=dev`, `CHAT_DEV_TOKEN=bigas-dev-token`, `CHAT_STORAGE_MODE=memory` manually).
2. Build the UI: `cd frontend && npm install && npm run build` (the Dockerfile does this automatically on deploy).
3. `python run_core.py` or `docker compose up` → http://localhost:8080 (any email + the dev token).

**Production (Firebase Auth + Firestore)**

Use the same GCP project as Cloud Run.

1. [Firebase Console](https://console.firebase.google.com/) → add Firebase to the existing GCP project → add a **Web** app. Copy API key, auth domain (`<project>.firebaseapp.com`), and project ID.
2. Authentication → Sign-in method: enable **Email/Password** and/or **Google**. Create a user (or use Google sign-in).
3. Authentication → Settings → Authorized domains: add your Cloud Run host (e.g. `your-service-xxxxx.region.run.app`). Do not include `https://`.
4. Firestore Database → **Create database**, mode **Native** (not Datastore). Prefer the same region as Cloud Run (e.g. `europe-north1`). Collections are created on first use. Deploy the composite indexes in `firestore.indexes.json` (`messages` on `thread_id` + `created_at`, ascending and descending, `tickets` on `board_id` + `updated_at`, `gateway_agent_runs` on `agent_id`, `card_id`, `status`, or `outcome` — including the combined filters — with `started_at` descending, and `gateway_audit` on `ts` + `id` descending for both a single collection and the collection group) before incremental chat, board polls, agent-run lists, and the audit log. Keep client rules locked down — the browser does not talk to Firestore; Cloud Run does via the runtime service account.
5. Enable APIs and grant the Cloud Run service account Firestore access:
   ```bash
   gcloud services enable firestore.googleapis.com identitytoolkit.googleapis.com
   gcloud projects add-iam-policy-binding "$GOOGLE_PROJECT_ID" \
     --member="serviceAccount:$GOOGLE_SERVICE_ACCOUNT_EMAIL" \
     --role="roles/datastore.user"
   ```
   On Cloud Run, Firebase Admin uses ADC — you do not need `FIREBASE_SERVICE_ACCOUNT_JSON`.
6. Set in `.env`, then `./deploy.sh`:
   ```bash
   CHAT_ENABLED=true
   CHAT_AUTH_MODE=firebase
   CHAT_STORAGE_MODE=firestore
   CHAT_ALLOWED_EMAILS=you@example.com
   CHAT_ADMIN_EMAILS=you@example.com
   FIREBASE_PROJECT_ID=acme-bigas
   FIREBASE_WEB_API_KEY=your_web_api_key
   VITE_FIREBASE_API_KEY=your_web_api_key
   VITE_FIREBASE_AUTH_DOMAIN=acme-bigas.firebaseapp.com
   VITE_FIREBASE_PROJECT_ID=acme-bigas
   ```
   `VITE_*` must be in `.env` at deploy time (baked into the frontend image). The Firebase web API key is a public client key; keep it in `.env` (and optionally Secret Manager as `FIREBASE_WEB_API_KEY`, matching the env var name). If Firestore is missing or the SA lacks `datastore.user`, the app falls back to in-memory storage and chat history is lost when Cloud Run scales to zero.

**Self-hosted VPS (local password, no Firebase)**

For a standalone server without Firebase/GCP auth:

1. Set durable storage (SQLite is the default when `BIGAS_STORAGE=sqlite` and `BIGAS_DATA_DIR` points at a writable path).
2. In `.env`:
   ```bash
   CHAT_ENABLED=true
   CHAT_AUTH_MODE=local
   CHAT_ADMIN_EMAILS=you@example.com
   BIGAS_SESSION_SECRET=   # generate: python -c "import secrets; print(secrets.token_urlsafe(32))"
   BIGAS_STORAGE=sqlite
   BIGAS_DATA_DIR=./data
   ```
3. Bootstrap the first owner password on the server (stdin is hidden):
   ```bash
   python -m bigas auth set-password you@example.com
   ```
4. Build the UI and start the app (`python run_core.py` or your process manager). Sign in at `/login` with that email and password.

Sessions are server-side (`auth_sessions` in storage), with an HttpOnly cookie and CSRF protection on cookie-authenticated writes. The cookie is marked `Secure` on Cloud Run, when `BIGAS_ENV` is not `local` or `test`, and whenever the request is HTTPS (`X-Forwarded-Proto: https` behind a reverse proxy). The browser keeps that cookie and does not store the session token in `localStorage`. Expired sessions and stale login rate-limit rows are deleted daily (`POST /tasks/auth/prune-expired`, scheduler access key). Magic-link email sign-in can be added later when SMTP is configured.

**Recommended production security**

The login page has no “create account” button, but that is not enough on its own. Any valid Firebase user can use chat, and chat agents call the same tools as Discord/cron (Jira, GitHub, GA4). `CHAT_ADMIN_EMAILS` only gates agent settings, not chat access. Authorized domains only control where the Google popup may run, not which Google accounts can sign in.

1. **Email allowlist** — set `CHAT_ALLOWED_EMAILS` to the addresses that may use chat (falls back to `CHAT_ADMIN_EMAILS` if unset). Unknown accounts get 403 even with a valid Firebase token.
2. **Disable public signup** — Firebase Console → Authentication → Settings → User actions → turn off **Enable create (sign-up)**. Otherwise anyone can create an Email/Password user via the Identity Toolkit API using the public web API key from `GET /api/auth/config`.
3. **Google sign-in** — keep **Continue with Google** only if the allowlist is in place. If you only log in with Email/Password, disable the Google provider in Authentication → Sign-in method.
4. **2FA on your Google account** — protects *your* mailbox/password; it does not stop other Google accounts. Rely on the allowlist for that.

### Chat API (authenticated)

| Endpoint | Description |
|---|---|
| `GET /api/auth/config` | Public auth config for the SPA (mode, Firebase keys when used, modules) |
| `GET /api/auth/mode` | Auth mode summary (`local`, `firebase`, or `dev`) |
| `POST /api/auth/login` | Local mode: email + password → session cookie and bearer token |
| `POST /api/auth/logout` | Local mode: revoke session |
| `GET /api/auth/session` | Local mode: current cookie session and CSRF token |
| `POST /api/auth/verify` | Verify token; upsert user profile |
| `GET /api/agents` | List agents and icons |
| `PUT /api/agents/<id>` | Update agent name and goals |
| `POST /api/chat/threads` | Create thread (`agent_id`: chief, marketing, product, cto, cfo, devops) |
| `GET /api/chat/threads` | List the user's threads (`last_incoming_at` / `last_message_role` used for unread dots) |
| `GET/POST /api/chat/threads/<id>/messages` | Fetch the last hour (`?since=` polls newer messages, `?latest=5` loads the five newest) / send message |
| `POST /api/chat/callback` | Sub-agents report async completion (`X-Bigas-Chat-Callback` header) |
| `GET /api/feed` | Activity feed (Discord mirror) |
| `POST /mcp/tools/cleanup_old_activity` | Delete activity events and chat messages older than 7 days (Cloud Scheduler) |

Sub-agents can call `POST /api/chat/callback` with `{thread_id, content, agent_id}` when a delegated task finishes asynchronously.

---

## API reference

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
| `POST create_ticket` | Create a Task, Feature, Bug, or Improvement on the internal board (or Jira); returns issue key + URL. Shared by every chat agent and MCP client. Use Feature for new user-facing product work; Improvement for polish, UX, copy, and upgrades to existing behavior. Set `marketing=true` for marketing-related tickets (adds label `marketing`). Optional `parent_epic_key` links to a known Epic; omit it for a standalone ticket. Optional `status` sets the column. Optional `assignee` (human name or agent id such as `grok`). **Reporter** is stamped automatically from the signed-in user or gateway agent token. Alias: `create_jira_issue` |
| `POST lookup_ticket` | Look up one or more tickets (including parent Epic) and/or list open Epics. Accepts a range such as `BIG-15 to BIG-18`. Shared by every chat agent. Does not decide whether a new ticket should use that parent. Alias: `lookup_jira` |
| `POST search_tickets` | Search the board (or Jira) with JQL. Optional `assignee` / `reporter` filters (e.g. `assignee=grok`). Pass `unclaimed_only: true` to skip cards another agent is working. Internal-board rows include `reporter`, `assignee`, and active claim fields. Alias: `search_jira` |
| `POST claim_ticket` | Atomically claim a card before work (`claimed_by`, lease, assignee). Returns **409** if another agent holds an active claim. Propose tier. |
| `POST release_ticket` | Release your claim (or `force: true` for the owner to break a stale lock). Propose tier. |
| `POST heartbeat_ticket` | Extend your active claim lease. Propose tier. |
| `POST update_ticket` | Update an existing ticket: board column (`status`), description (`description`), `assignee` (pass `""` to unassign), Up next (`up_next`), and labels (`labels`, `add_labels`, `remove_labels`). At least one of those fields with `issue_key`. The response includes current `status`, `description`, `labels`, `reporter`, and `assignee` (and `title` / `summary`). |
| `POST jira_status_automation` | Jira Automation webhook: AI handlers when issues move into AI columns — see [walkthrough](#walkthrough-from-jira-card-to-merged-pr) |
| `POST jira_status_automation_job` | Poll a background `jira_status_automation` job by `job_id` |
| `POST create_release_notes` | Board/Jira Fix Version → release notes + blog draft + social copy; optional semver GitHub Release and mark released (board carry-forward) |
| `POST cherry_pick_hotfix` | Cherry-pick a merged staging PR to `main` and open a hotfix PR (`@bigas hotfix ISSUE-KEY`) |
| `POST progress_updates` | Issues moved to Done in last N days → team progress update → Discord and Product Manager chat |
| `POST generate_weekly_x_post` | Last N days of internal-board Done + git (+ Jira if configured) → one X draft per mapped account → Discord and Product Manager chat Approve/Skip per account |
| `POST draft_external_publish` | Draft Dev.to / Hacker News / X copy for a ticket or brief. Does not publish. When channel keys exist, returns a Discord Approve link. Requires the access key |
| `POST publish_external_channel` | Publish to Dev.to or X. Direct publish sends the channel payload. Approving a pending draft requires `draft_id`, `channel`, and the HMAC `token` from the review URL. Requires the access key. HN is paste-only |
| `POST weekly_okr_pulse` | Monday OKR pulse from `/objectives`: mechanical KR health, then reasoned next steps per at-risk KR and optional new To Do (skips Done / already-shipped work). Opt-in LLM comment cannot replace the counts |
| `POST review_and_comment_pr` | PR diff → AI code review comment posted to GitHub. Details: [docs/cto-pr-review.md](docs/cto-pr-review.md) |
| `POST autofix_pr` | Launch a Cursor cloud agent to push fixes for the findings in the last Bigas review comment |
| `POST autofix_followup` | Poll the autofix agent; on completion, re-reviews the PR and posts the result to Discord. Details: [docs/cto-autofix.md](docs/cto-autofix.md) |
| `POST fetch_ai_usage` | Optional cost rollup from plugged-in usage providers (`BIGAS_USAGE_PROVIDERS`). Details: [docs/cto-ai-usage.md](docs/cto-ai-usage.md) |
| `POST weekly_cto_ai_report` | Weekly cost summary + LLM analysis → CFO chat (whatever usage providers are enabled) |
| `POST website_monitor` | CTO tool: check configured websites (`MONITOR_URLS`) for availability and SSL certificate health. Alerts via Discord (`DISCORD_WEBHOOK_URL_CTO`) on failures. |

### DevOps & self-healing CI

| Endpoint | Description |
|---|---|
| `POST check_deployment_risk` | Compare git refs and flag migrations, lockfiles, deploy config before production deploy |
| `POST trigger_deployment` | Dispatch GitHub Actions deploy workflow(s) via `workflow_dispatch` |
| `POST get_deployment_status` | Poll a GitHub Actions workflow run by ID |
| `POST check_website_health` | HTTP GET health check on a live site URL |
| `POST fetch_github_action_logs` | Download and parse failed job logs from a workflow run (zip with size threshold, or per-job fallback) |
| `POST create_github_pr` | Create a `bigas-hotfix/*` branch with file changes and open a pull request (payload up to ~1 MB so large files like README fit) |
| `POST github_workflow_run` | GitHub webhook: failed `workflow_run` → hotfix PR; successful deploy on a semver tag also closes that board Release. See [self-healing walkthrough](#walkthrough-self-healing-cicd-failed-github-actions--hotfix-pr) |
| `POST self_healing_ci_job` | Poll an async self-healing job by `job_id` |

---

## Automating reports with Cloud Scheduler

Locally and in Docker Compose, `BIGAS_SCHEDULER=internal` (default) runs recurring jobs from module manifests without GCP. On Cloud Run, use `external` (default when `K_SERVICE` is set) and POST the same URLs from [Google Cloud Scheduler](https://console.cloud.google.com/cloudscheduler), crontab, systemd, or GitHub Actions — see [docs/scheduler.md](docs/scheduler.md).

**Goals and OKRs** (canonical schedules, bodies, and the setup script): [docs/scheduler.md](docs/scheduler.md).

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
| Pass or Fund → VFA case blog | `0 9 * * 5` (Fri; in-app every other week from 2026-12-04) | `.../publish_passorfund_case_blog` |
| Cleanup old reports | `0 2 1 * *` | `.../cleanup_old_reports` |
| Cleanup chat activity | `0 2 * * 1` | `.../cleanup_old_activity` |
| Website monitoring | `0 8 * * *` | `.../website_monitor` |
| Bigas AI usage | `0 16 * * 0` | `.../weekly_cto_ai_report` (CFO chat) |
| Email ingest (COS inbox) | `0 5 * * *` | `.../api/v1/providers/email/sync` |
| Prune expired owner sessions | `30 3 * * *` | `.../tasks/auth/prune-expired` |
| Proactive goal evaluation | `0 23 * * 0` | `.../api/agents/evaluate-goals` |
| AI model evaluation (VFA pack) | `0 16 1 * *` (1st of month, Europe/Stockholm) | `.../tasks/eval/vfa-living-analysis` |
| AI model evaluation (OKR loop) | `0 16 1 * *` (monthly, Europe/Stockholm) | `.../tasks/eval/okr-goal-loop` |

All jobs use **HTTP POST** to your Cloud Run service URL. Since Cloud Run scales to zero between runs, a scheduled job is also a scheduled cold-start — expect the first request after idle time to take a few seconds longer.

### AI Model Evaluation Engine (Cloud Scheduler)

Bigas periodically benchmarks flagship LLM models (OpenAI, Anthropic, Gemini) against **eval packs** — self-contained YAML files with fixtures, prompts, and optional Bigas-side web research. Each run reads the vendors' model-overview pages ([Claude](https://platform.claude.com/docs/en/models/overview), [OpenAI](https://developers.openai.com/api/docs/models), [Gemini](https://ai.google.dev/gemini-api/docs/models)) and takes **at most two current reasoning models per provider**, then skips ids already eliminated and retests the champion **and the current production baseline**. Packs today: **VC Field Assistant living analysis** (`eval/vfa-living-analysis.pack.yaml`, baseline `gemini:gemini-3.1-pro-preview`, fixtures VC Field Assistant + Stripe) and **Bigas OKR goal loop** (`eval/okr-goal-loop.pack.yaml`, baseline `gemini:gemini-3.8-flash`, frozen Green Promo Wear snapshot). Override the baseline with `EVAL_BASELINE_MODEL`. Bigas runs the models, scores with a **two-judge panel** (Gemini + Claude by default) plus mechanical checks, stores `ranking.json` plus a readable `report.html` / `report.md`, posts a ranking summary to the **Product Manager** chat thread and Discord, and includes a signed clickable report link (`/eval/reports/<use-case>/<run-id>`). The report shows mean score and per-judge scores.

VFA scores the **prompt suite + Bigas web research** (not VFA's citation pipeline). The OKR pack scores the production **tool loop** on a frozen snapshot — not live GA4 or the board.

**Isolation rules (hard):**

- Eval never writes to a VFA customer workspace (no live analysis, preview, description, labels, or usage).
- Fixtures use public `company` + `url` only — never `workspaceId` / `companyId`.
- Artifacts live in Bigas GCS (`eval-runs/...`) only.

Set `EVAL_STORAGE_BUCKET` (or reuse `STORAGE_BUCKET_NAME`). Optional: `MODEL_EVAL_JUDGE_MODELS` (CSV, default `gemini:gemini-3.1-pro-preview,anthropic:claude-sonnet-5`), `MODEL_EVAL_BUDGET_USD` (default $15 per run), `TAVILY_API_KEY` / `EVAL_TAVILY_API_KEY` for landscape search. Without a search key, landscape still runs on the fixture page alone. Omit `company`/`url` in the request to run every pack fixture; pass them to score a single company.

CLI (local):

```bash
python scripts/run_eval.py --pack vfa-living-analysis \
  --company "VC Field Assistant" --url https://vcfieldassistant.com --dry-run
```

`--use-case vc-field-assistant` is the same pack (kept for the existing scheduler path).

Cloud Scheduler on the **1st of each month at 16:00 Europe/Stockholm** (`0 16 1 * *`). Body `every_n_weeks: 1` runs on every trigger (no in-app biweekly skip). Same auth as evaluate-goals (`X-Bigas-Access-Key` or `CRON_SECRET`):

```bash
gcloud scheduler jobs create http bigas-eval-vfa-models \
  --location=europe-west1 \
  --schedule="0 16 1 * *" \
  --time-zone="Europe/Stockholm" \
  --uri="https://YOUR-SERVICE-URL.a.run.app/tasks/eval/vfa-living-analysis" \
  --http-method=POST \
  --headers="Content-Type=application/json,X-Bigas-Access-Key=YOUR_ACCESS_KEY" \
  --message-body='{"every_n_weeks":1}' \
  --attempt-deadline=1800s
```

The production baseline is always re-tested (even if it lost a previous round). Only other previously eliminated models are skipped until a new champion wins. Set `EVAL_MODELS_PER_PROVIDER=1` to keep a single current challenger per vendor.

### Proactive Goal Engine (Cloud Scheduler)

**Epics are not Objectives.** Quarterly OKRs live on `/objectives` (see [from quarterly Objective to shipped work](#walkthrough-from-quarterly-objective-to-shipped-work)). The Goal Engine below is the weekly loop on **Epics**: delivery containers that Chief of Staff breaks into Tasks. You still create Epics on the native `/board` (or in Jira when `USE_INTERNAL_BOARD=false`) and drag them through the same columns as Tasks — but Epics never go through Research-write / Design-write / Cursor implement. With the internal board, `evaluate-goals` reads those Epics from the ticket store. With Jira as the driver, `jira_status_automation` still runs the Goal Engine on Epic status changes. Cloud Scheduler repeats the evaluation weekly for Epics still in those columns.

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

Use two weekly jobs plus two monthly jobs. Full table: [docs/scheduler.md](docs/scheduler.md). Idempotent provisioner:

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

### Pass or Fund → VFA case blog (Cloud Scheduler)

`publish_passorfund_case_blog` republishes the latest Pass or Fund case onto VC Field Assistant (`/passorfund` + `/blog`) with the **full** guest deal memo. No public VFA API: Bigas calls the Pass or Fund workspace MCP with `VFA_PASSORFUND_MCP_URL` + `VFA_PASSORFUND_MCP_TOKEN`, opens a content PR on `mckort/vcfieldassistant` against the current board `pr_base`, opens a companion allowlist PR on `mckort/pass-or-fund`, and posts Discord (marketing webhook) so you can review → merge staging → deploy VFA → then merge the PoF CTA allowlist before the newsletter.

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

## Architecture

Bigas is a **modular monolith**: Marketing, Product, CTO, and DevOps are independent resource packages. CFO is a chat specialist on top of the usage/cost providers. Data sources (GA4, Google Ads, Jira, GitHub, Discord, …) are **providers** discovered at startup — set env vars to enable one, omit them to skip it entirely.

```mermaid
flowchart TB
  subgraph clients [Clients]
    Browser[Browser chat]
    MCP[MCP clients]
    Scheduler[Cloud Scheduler]
    Webhooks[Jira / GitHub webhooks]
  end

  subgraph app [Flask app]
    API["/api/* chat API"]
    Tools["/mcp/tools/* HTTP tools"]
    RPC["/mcp JSON-RPC"]
    COS[Chief of Staff]
    MKT[Marketing]
    PM[Product]
    CTO[CTO]
    CFO[CFO]
    OPS[DevOps]
  end

  subgraph storage [Storage and integrations]
    Mem["Firestore or in-memory"]
    LLM[OpenAI / Gemini]
    GCS[GCS reports]
    Discord[Discord]
  end

  clients --> app
  COS --> MKT & PM & CTO & CFO & OPS
  app --> Mem & LLM
  MKT --> GCS & Discord
  PM --> Discord
  CTO --> Discord
  CFO --> Discord
```

- **Providers:** `bigas/registry.py` scans `bigas/providers/**` and exposes the active set at `GET /mcp/providers`. Usage/cost sources (`cursor`, `llm_logs`, `gcp_billing`, `tavily`, or your own) are listed in `BIGAS_USAGE_PROVIDERS` — omit the var and none run. See [Plug in a usage source](#plug-in-a-usage-source).
- **Tools:** each resource registers Flask routes under `/mcp/tools/*`; combined manifest at `GET /mcp/manifest`.
- **Chat:** React SPA (cockpit at `/`, chat at `/chat`); dev mode uses in-memory storage (`CHAT_STORAGE_MODE=memory`).

### Plug in a usage source

The weekly CFO report (`fetch_ai_usage` / `weekly_cto_ai_report`) is optional. It only includes sources named in `BIGAS_USAGE_PROVIDERS` (comma-separated). Unset that variable and the job still runs, with no cost lines. When `ACCOUNTED_CFO_COMPANIES` is set, the same message appends Accounted books from `ACCOUNTED_API_BASE` (default `https://app.gnubok.se/api/v1`). CFO chat MCP stays on `ACCOUNTED_MCP_URL`. On the 1st, the books block covers the completed prior month.

Built-in names: `cursor` (needs `CURSOR_API_KEY`), `llm_logs` (Cloud Logging `event: llm_usage`), `gcp_billing` (BigQuery billing export), `tavily` (VCFA Firestore). Credentials for a source are still required; listing a name without them skips it. For `gcp_billing`, one `BIGAS_BILLING_ACCOUNT` filters the home project's export only and still reads Shared VM. A CSV of two or more accounts filters every export project (include each billing account id you need, e.g. `000000-000000-000000` for a second export host).

To add another system (Stripe, OpenAI invoices, …):

1. Drop a file in `bigas/providers/usage/` that subclasses `UsageProvider` (`name`, `is_configured()`, `fetch_usage()` → `UsageEvent`s).
2. Add that `name` to `BIGAS_USAGE_PROVIDERS`.
3. Restart. `fetch_ai_usage` aggregates whatever is active; one failing source does not drop the others.

Details: **[docs/cto-ai-usage.md](docs/cto-ai-usage.md)**. Same discovery pattern as ads/finance: **[CONTRIBUTING.md](CONTRIBUTING.md)**.

Deep dives (paid ads orchestrator, chat data flow, Secret Manager, email ingest): **[docs/architecture.md](docs/architecture.md)**. Adding providers: **[CONTRIBUTING.md](CONTRIBUTING.md)** and **[DESIGN_SPEC.md](DESIGN_SPEC.md)**.

---

## Local development

**Recommended:** use the [MVP Quickstart](#mvp-quickstart-under-5-minutes) (`python scripts/setup.py` + `docker compose up`).

Manual setup:

```bash
# Install dependencies
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt

# Chat UI (skip if you only need MCP/HTTP tools)
cd frontend && npm install && npm run build && cd ..

# Configure environment (wizard or copy example)
python scripts/setup.py
# or: cp env.example .env   # then set GEMINI_API_KEY or OPENAI_API_KEY

# Run locally
python run_core.py
# Server available at http://localhost:8080
```

Dev chat uses `CHAT_AUTH_MODE=dev` and in-memory storage unless you point at Firestore.

**Tests:**
```bash
pip install -r requirements-dev.txt
python -m pytest tests/ -q
python scripts/bigas_doctor.py --offline   # config sanity check
```

Working on Bigas with an AI agent? [AGENTS.md](AGENTS.md) has the layout, commands and conventions.

**API docs** (once deployed): `https://your-service-url.a.run.app/openapi.json`

---

## Security

- Never commit `.env` or service account JSON files — both are in `.gitignore`
- **Access control:** Bigas defaults to `BIGAS_ACCESS_MODE=restricted` on Cloud Run and whenever `BIGAS_ENV` is not `local`. Only local setup (`python scripts/setup.py`, which writes `BIGAS_ENV=local`) defaults to open mode without an explicit override. `deploy.sh` refuses to deploy unless `BIGAS_ACCESS_MODE=restricted` and `BIGAS_ACCESS_KEYS` are set. Pass keys in `X-Bigas-Access-Key` or `Authorization: Bearer` headers only — query-string keys are rejected.
- Service accounts should use minimal required IAM roles (see the role table under [Tutorial: deploy your first Bigas server](#tutorial-deploy-your-first-bigas-server))
- All external communication is HTTPS
- **`BIGAS_ACCESS_MODE`**: `open` (only when `BIGAS_ENV=local`) or `restricted`. In `restricted` mode, browser routes need Firebase sign-in and server/scheduler calls need `BIGAS_ACCESS_KEYS` (or an agent gateway token). Turn the [outside agent gateway](docs/agent-gateway.md) on only with `restricted` access.
- **Outside agent gateway**: per-agent **Look**, **Propose**, and **Operate** presets, per-project service toggles (Read vs Write), hourly call caps, and a daily approval budget. **Operate**-tier and safety-tagged tools wait in **Needs you** until you approve; gateway audit rows store argument keys only, not values. Agent API tokens are stored hashed (SHA-256); plain tokens are shown once at creation.
- **Webhooks**: GitHub workflow, Jira automation, and similar callbacks should use shared secrets (`X-Bigas-Webhook-Secret`, GitHub HMAC signatures, etc.) — see env vars in `env.example`.
- **Persistence**: by default Bigas uses **SQLite** and a local `BIGAS_DATA_DIR` (usually `./data`) for boards, chat, gateway state, and file attachments — no GCP required for local or Docker Compose runs. Set `BIGAS_STORAGE=firestore` on Cloud Run (with Firestore + `STORAGE_BUCKET_NAME`); use `BIGAS_STORAGE=memory` for ephemeral tests. Legacy `CHAT_STORAGE_MODE` / `BIGAS_STORAGE_MODE` still work. Misconfigured Firestore (or an unknown mode) **fails startup** — no silent fallback to in-memory. Migrate between cloud and local with `python scripts/storage_sync.py`. `/api/cockpit` and `python scripts/bigas_doctor.py` report the resolved backend.
- **API errors**: HTTP responses use short generic messages; details are logged server-side. Put production behind Cloud Armor or your reverse proxy if you need request rate limits — Bigas does not ship an in-app per-route rate limiter.

---

## Contributing

1. Fork the repo and create a feature branch
2. Follow the existing service pattern for new integrations (see [Architecture](#architecture) and [CONTRIBUTING.md](CONTRIBUTING.md))
3. Run tests before opening a PR
4. See [CONTRIBUTING.md](CONTRIBUTING.md) for details

For security issues, contact the maintainer directly rather than opening a public issue.

---

## License

This project is licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0)** — see [LICENSE](LICENSE) for the full text and [NOTICE](NOTICE) for the copyright notice.

---

<div align="center">
  <strong>Built for solo founders who need a virtual team that works toward the same Objectives — on one project or several</strong>
</div>
