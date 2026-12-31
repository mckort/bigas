<div align="center">
  <img src="assets/images/bigas-ready-to-serve.png" width="160" alt="Bigas logo"/>
  <h1>Bigas</h1>
  <p><strong>The open-source control tower for founders building with AI agents.</strong><br/>
  Run all your products from one place. Agents plan, build and review the work. You decide what gets cleared for production.</p>

  <a href="LICENSE"><img src="https://img.shields.io/github/license/mckort/bigas" alt="License: AGPL-3.0"/></a>
  <a href="https://github.com/mckort/bigas/stargazers"><img src="https://img.shields.io/github/stars/mckort/bigas?style=social" alt="GitHub stars"/></a>
  <img src="https://img.shields.io/github/last-commit/mckort/bigas" alt="Last commit"/>
  <a href="https://youtu.be/8PfE5r0wRM8"><img src="https://img.shields.io/badge/demo-watch%20the%20walkthrough-73cdfb?logo=youtube" alt="Demo video"/></a>
  <a href="https://x.com/bigasmyaiteam"><img src="https://img.shields.io/badge/follow-@bigasmyaiteam-black?logo=x" alt="Follow on X"/></a>
  <br/><br/>
  <a href="https://github.com/mckort/bigas/fork"><img src="https://img.shields.io/badge/Fork%20%26%20Run%20Locally-Start%20building-73cdfb?style=for-the-badge&logo=github&logoColor=black" alt="Fork & Run Locally"/></a>
</div>

**Bigas** (Latin for *team*) is the control tower for founders running several products with AI agents: board cards become reviewed pull requests and versioned releases, with outside agents on limits you set. Live instance: **[bigas.me](https://bigas.me)** · [Product walkthrough video](https://youtu.be/8PfE5r0wRM8)

<p align="center">
  <a href="https://bigas.me/cockpit/agents">
    <img src="frontend/public/marketing/insight-agents.png" width="720" height="511" alt="Agents page: autonomy score and remaining gaps for each project" loading="lazy"/>
  </a>
</p>

## Try it in 5 minutes (only an LLM key)

```bash
git clone https://github.com/mckort/bigas.git && cd bigas
python scripts/setup.py          # wizard writes .env (Gemini or OpenAI key)
docker compose up --build        # open http://localhost:8080, dev token: bigas-dev-token
```

No Google Cloud, Firebase or Discord required. More detail: [docs/quickstart-mvp.md](docs/quickstart-mvp.md).

## What is Bigas?

Four surfaces, one loop ([docs/getting-started.md](docs/getting-started.md)):

| Surface | Where | Role |
|---|---|---|
| **Cockpit** | `/` | Needs you, AI working, Ship cards, weekly summary (Cards shipped, [Agents / AI readiness](https://bigas.me/cockpit/agents), and AI spend dashboards) |
| **Board** | `/board` | Kanban + AI columns (research → plan → implement → PR) |
| **Chat** | `/chat` | Chief of Staff + specialist AI agents (Product, CTO, CFO, DevOps, Marketing) |
| **Objectives** | `/objectives` | Optional OKRs with progress-vs-pace graphs ([optional areas](docs/reference/optional-areas.md)) |

Chat agents reason step by step and use tools (file cards, review PRs, draft reports). Humans drag cards and approve gates; you choose which gates need you.

## AI agents in today's solution

A Bigas agent has a goal, picks the next step, reads with tools, and acts until the job is done.

| Agent | Where you meet them | What they do |
|---|---|---|
| **Chief of Staff** | Chat | Default chat agent. Coordinates the others and takes action. |
| **Product** | Chat and board | Researches cards, writes release notes and the weekly update, keeps the board moving. |
| **CTO** | Chat and pull requests | Plans the work, reviews pull requests, autofixes findings. |
| **DevOps** | Chat and cockpit | Deploys, prepares versioned releases, watches site health, opens a fix when CI fails. |
| **CFO** | Chat and spend | AI and cloud spend, books, and anything unusual. |
| **Marketing** | Chat and reports | Optional. GA4 and paid ads when the marketing module is on. |
| **OKR goal loop** | Objectives | Chief of Staff researches Key Results, plans work, and proposes cards. You approve the OKRs. |
| **Cursor coding agents** | Board implement and autofix | Bigas launches a Cursor agent to implement a card and open the PR, and another to apply review fixes. |
| **Outside agents** | MCP gateway | Grok, Claude Code, Cursor, or any MCP client you connect with a limited token. They are not on the in-house team. See [Let your agent in, safely](#let-your-agent-in-safely). |

Board research, design, PR review, QA, and CI heal are jobs those specialists run, with a human approval gate after research and design. Weekly reports, X drafts, release notes, email triage, deploy-risk classification, and the Up next gate stay scheduled or one-shot jobs. Architecture detail: [docs/architecture.md](docs/architecture.md).

## Let your agent in, safely

Turn on the agent gateway (`BIGAS_AGENT_GATEWAY=on` with `BIGAS_ACCESS_MODE=restricted`). Each outside agent gets a token and a level:

| Level | The agent can | Needs you for |
|---|---|---|
| **Look** | Read reports, analytics, tickets, deploy status | nothing |
| **Propose** | Look + claim tickets, create tickets/PRs/drafts | nothing (reviewable) |
| **Operate** | Propose + deploy, release, and hotfix **directly** on Operate projects | Live publish per **External communication** matrix (Off / Needs you / Auto); email never Auto; some safety-tier tools always need you |

```bash
python -m bigas.gateway connect grok-growth --level propose
```

MCP: `POST /mcp` with `Authorization: Bearer <token>`. Full guide: [docs/agent-gateway.md](docs/agent-gateway.md).

## Modules

Enable with `BIGAS_MODULES` (unset = all). Inspect with `python -m bigas modules list` and `python -m bigas setup status --json`.

| Module | What you get |
|---|---|
| **core** | Cockpit, board, chat shell, storage |
| **product** | Product Manager, objectives tooling, release notes |
| **development** | CTO, PR review, Jira automation, Cursor implement |
| **finance** | CFO, `fetch_ai_usage`, weekly cost report |
| **marketing** | GA4 + paid ads reports, Marketing Analyst |
| **gateway** | Outside-agent MCP with approvals |
| **social** | X post queue and scheduled posts |
| **outreach** | Board email outreach |
| **eval** | Model evaluation packs |

Add keys per module: [docs/reference/module-capabilities.md](docs/reference/module-capabilities.md). Finance-only local example: [docs/setup/PLAYBOOK.md#scenario-finance-only-local-no-google-cloud](docs/setup/PLAYBOOK.md#scenario-finance-only-local-no-google-cloud).

## AI readiness — what agents can handle, and what still needs you

You approve the OKRs. After that, Bigas scores every board on the cockpit **[Agents](https://bigas.me/cockpit/agents)** page:

| Signal | What it means |
|---|---|
| **Autonomy %** | Share of the post-OKR loop agents *can* run (create tickets → implement → review → heal → deploy → marketing → reports). **Missing steps count as 0%** — a manual deploy keeps the project honest. |
| **Observed work by AI** | Of the events that already ran this week, how much agents drove. Secondary only — empty deploy traffic must not inflate autonomy. |
| **Per-project cards** | One card per board with gaps listed; expand for step detail and which agent did the work. |

OKR approval stays a human gate. Closing gaps (wire deploy, daily plan, X, conflict heal) raises autonomy scores as the loop gets wired — without pretending gaps are already closed.

## Set up with an AI agent

Clone product repos as siblings under one parent folder. In Cursor, Claude Code or Codex:

> Set up Bigas. My repos are cloned under `~/Code`.

The agent reads [AGENTS.md](AGENTS.md) and **[docs/setup/PLAYBOOK.md](docs/setup/PLAYBOOK.md)**. You paste secrets; the agent runs scripts, `python -m bigas setup status --json`, and the doctor.

| Command | Purpose |
|---|---|
| `python -m bigas setup status --json` | Active modules, storage/auth, missing env keys |
| `python -m bigas modules enable <name>` | Toggle modules in `.env` |
| `python scripts/bigas_doctor.py --json` | Instance + connected repo checks |
| `python scripts/discover_portfolio.py` | Draft `bigas.portfolio.yaml` from sibling clones |

GitHub loop (PR review, webhooks): needs a public URL — [docs/deploy/cloud-run.md](docs/deploy/cloud-run.md) or [docs/deploy/docker-server.md](docs/deploy/docker-server.md).

## Deploy

| Target | Guide | Storage | Scheduler |
|---|---|---|---|
| **Docker / VPS** | [docs/deploy/docker-server.md](docs/deploy/docker-server.md) | SQLite (`BIGAS_DATA_DIR`) | `BIGAS_SCHEDULER=internal` |
| **Fly.io** | [docs/deploy/fly.md](docs/deploy/fly.md) | SQLite volume | `internal` |
| **Google Cloud Run** | [docs/deploy/cloud-run.md](docs/deploy/cloud-run.md) | `BIGAS_STORAGE=firestore` | `external` + [scheduler](docs/scheduler.md) |

## Documentation

| Topic | Doc |
|---|---|
| Setup playbook (agents) | [docs/setup/PLAYBOOK.md](docs/setup/PLAYBOOK.md) |
| First card → production | [docs/getting-started.md](docs/getting-started.md) |
| Connect a repo | [docs/setup/connect-github-repo.md](docs/setup/connect-github-repo.md) |
| Environment variables | [docs/reference/env.md](docs/reference/env.md) · [overview](docs/reference/environment.md) |
| API + Cloud Scheduler | [docs/reference/api-and-scheduler.md](docs/reference/api-and-scheduler.md) |
| Walkthroughs | [docs/walkthroughs/](docs/walkthroughs/README.md) |
| Architecture | [docs/architecture.md](docs/architecture.md) |
| Extend providers / plugins | [docs/extending.md](docs/extending.md) |
| Local dev & security | [docs/local-development.md](docs/local-development.md) · [docs/security.md](docs/security.md) |
| Tutorial (blog style) | [docs/tutorial-set-up-a-virtual-ai-team.md](docs/tutorial-set-up-a-virtual-ai-team.md) |

## Contributing & license

See [CONTRIBUTING.md](CONTRIBUTING.md). Security issues: contact the maintainer privately.

AGPL-3.0 — [LICENSE](LICENSE) · [NOTICE](NOTICE).

<div align="center">
  <strong>Built for founders running more than one product with AI agents</strong>
</div>