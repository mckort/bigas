# AGENTS.md

Instructions for AI coding agents in this repo (`CLAUDE.md` points here).

## What Bigas is

Flask API + React SPA (`frontend/`): cockpit, built-in board, chat specialists, optional marketing/finance/gateway modules. Product repos use [docs/pr-review.caller.yml](docs/pr-review.caller.yml).

## Set up or connect repos

Follow **[docs/setup/PLAYBOOK.md](docs/setup/PLAYBOOK.md)**. Begin with:

```bash
python -m bigas setup status --json
```

Never print or commit secrets. The human pastes keys. For one more project after Bigas is live: [PLAYBOOK → Add a project](docs/setup/PLAYBOOK.md#add-a-project-checklist). Write the `bigas.portfolio.yaml` row (sites and aliases included), then `connect_repo.py`. The **KEY Board** appears from the key on the next `/board` load. Tickets about adding a portfolio project belong on the BIG board.

Portfolio drafts: sibling clones under one parent → `python scripts/discover_portfolio.py`. `apply_portfolio.py` / `connect_repo.py` do not write `sites` or `aliases` — add those on the YAML row. Pass `--branch` from `gh repo view owner/repo --json defaultBranchRef`; write `PROJECT_BRANCH_MAPPING=KEY:branch` when not `main`.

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

## Add an X account for auto-posting

When the owner asks to let Bigas post as another X handle (weekly drafts or `/social-posts`):

1. Run the PIN flow — do not invent tokens:
   ```bash
   export X_API_KEY="$(gcloud secrets versions access latest --secret=X_API_KEY --project=bigas-503008)"
   export X_API_SECRET="$(gcloud secrets versions access latest --secret=X_API_SECRET --project=bigas-503008)"
   .venv/bin/python scripts/x_oauth_pin.py <handle>
   ```
   Owner must approve while logged in as that handle. Script: [`scripts/x_oauth_pin.py`](scripts/x_oauth_pin.py). Detail: [docs/marketing/x-tips.md](docs/marketing/x-tips.md#add-an-x-account-for-auto-posting).
2. Store `X_ACCESS_TOKEN_<SUFFIX>` / `X_ACCESS_SECRET_<SUFFIX>` in Secret Manager (values do not need to live in `.env`; other handles are GSM-only too). Never paste tokens into chat.
3. Append the handle to the `X_ACCOUNTS` secret value; add those two names to `SECRET_MANAGER_SECRET_NAMES` (local `.env.bigas-503008` + Cloud Run env).
4. Set `X_ACCOUNT_PROJECT_MAP` to include `handle:PROJECT_KEY` (e.g. `greenpromowear:GPWW`).
5. Redeploy / update Cloud Run env so `SECRET_MANAGER_SECRET_NAMES` picks up the new secrets (only when the owner asks). Optional: `ENV_FILE=.env.bigas-503008 python scripts/sync_env_to_secret_manager.py` if values were temporarily in `.env`.

Catalog seed JSON lives under `data/social_post_catalogs/` and must be copied into the Docker image (see `Dockerfile` / `.dockerignore`).

## Conventions

- PR titles: `BIG-123: Imperative summary` when tied to a board key.
- New env vars: edit `bigas/modules/<name>/module.yaml`, then `python scripts/gen_env.py`.
- New browser routes: add to `_is_public_path` in `app.py`.
- Extend providers/modules/plugins: **[docs/extending.md](docs/extending.md)**.
