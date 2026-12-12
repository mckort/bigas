# AGENTS.md

Instructions for AI coding agents in this repo (`CLAUDE.md` points here).

## What Bigas is

Flask API + React SPA (`frontend/`): cockpit, built-in board, chat specialists, optional marketing/finance/gateway modules. Product repos use [docs/pr-review.caller.yml](docs/pr-review.caller.yml).

## Set up or connect repos

Follow **[docs/setup/PLAYBOOK.md](docs/setup/PLAYBOOK.md)**. Begin with:

```bash
python -m bigas setup status --json
```

Never print or commit secrets. The human pastes keys. For one more project after Bigas is live: [PLAYBOOK → Add a project](docs/setup/PLAYBOOK.md#add-a-project-checklist).

Portfolio drafts: sibling clones under one parent → `python scripts/discover_portfolio.py`. Pass `--branch` from `gh repo view owner/repo --json defaultBranchRef`; write `PROJECT_BRANCH_MAPPING=KEY:branch` when not `main`.

Keep git worktrees and archive folders **outside** this repo directory.

## Layout (short)

| Path | What |
|---|---|
| `app.py` | App factory, `_is_public_path` |
| `bigas/resources/` | HTTP + MCP per area |
| `bigas/modules/` | Module manifests (`module.yaml`) |
| `bigas/providers/` | Integrations (LLM, GitHub, ads, …) |
| `bigas/gateway/` | Outside agents — tier tools in `tiers.py` |
| `bigas/cli/` | `python -m bigas setup\|modules\|doctor\|auth` |
| `frontend/src/components/` | Cockpit, Board, Chat, Objectives |
| `deploy.sh` | Cloud Run deploy allowlist |

## Commands

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest tests/ -q
cd frontend && npm install && npm run build
python run_core.py
python -m bigas setup status --json
```

CI (`.github/workflows/ci.yml`): pytest, `pip-audit`, frontend build, `npm audit`, `python scripts/gen_env.py --check`.

## Conventions

- PR titles: `BIG-123: Imperative summary` when tied to a board key.
- New env vars: edit `bigas/modules/<name>/module.yaml`, then `python scripts/gen_env.py`.
- New browser routes: add to `_is_public_path` in `app.py`.
- Extend providers/modules/plugins: **[docs/extending.md](docs/extending.md)**.