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
