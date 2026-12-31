# Bigas setup playbook (for AI agents)

Operational runbook for an AI coding agent (Cursor, Claude Code, Codex, …) working **with the repository owner** in a fresh clone. Humans can follow it too.

**Start here every time:**

```bash
python -m bigas setup status --json
```

That JSON lists `active_modules`, storage and auth backends, per-module `configured` / `missing_required` / `missing_optional`, and a suggested `next_step`. Re-run after every env change.

Companion: [connect-github-repo.md](connect-github-repo.md) · Legacy stub with anchors: [agent-setup.md](../agent-setup.md) · Coding layout: [AGENTS.md](../../AGENTS.md)

## Decision tree

```
Goal?
├─ Try chat + board locally only
│    → BIGAS_MODULES=core (or unset), LLM key, CHAT_AUTH_MODE=dev, docker compose
├─ Finance / CFO only (no GCP)
│    → BIGAS_MODULES=core,finance · sqlite · dev or local auth · see Scenario below
├─ Full product loop (cards → PRs)
│    → + development module · GITHUB_TOKEN · CURSOR_API_KEY · public URL for webhooks
└─ Production Cloud Run
     → BIGAS_STORAGE=firestore · CHAT_AUTH_MODE=firebase · BIGAS_SCHEDULER=external
       · setup_cloud.py · sync secrets · deploy.sh
```

| Decision | Options | Default |
|---|---|---|
| Where Bigas runs | Laptop, Docker VPS, Fly, Cloud Run | Local first; GitHub webhooks need a public URL |
| Modules | `python -m bigas modules list` | `all` until owner wants a subset |
| Storage | `sqlite` + `BIGAS_DATA_DIR`, `firestore`, `memory` | `sqlite` locally; `firestore` on Cloud Run |
| Auth | `dev`, `local` + `BIGAS_SESSION_SECRET`, `firebase` | `dev` for MVP; `local` on VPS; `firebase` on Cloud Run |
| Scheduler | `internal`, `external`, `off` | `internal` on Docker; `external` on Cloud Run |
| Board | Built-in `/board` or external Jira | Built-in — [jira-automation.md](../jira-automation.md) |
| Portfolio | `bigas.portfolio.yaml` / `BIGAS_PORTFOLIO_CONFIG` | Draft with `discover_portfolio.py` |
| Instance plugins | None, local `./plugins`, or private repo at deploy | **None** — Bigas starts normally without a plugins directory |
| Reusable workflow pin | `BIGAS_WORKFLOW_SOURCE` (`fork@full-sha`) | Set by `connect_repo.py` / `setup.py` from your clone; never `@main` |

## Owner-only vs agent

| Owner | Agent |
|---|---|
| Paste API keys, OAuth consent, billing, `gcloud auth login` | Run `setup status`, `modules enable/disable`, doctor, dry-run scripts |
| Approve production deploy, public DNS, spend | Draft `bigas.portfolio.yaml`, show plans, run `--apply` after approval |
| Merge `bigas-setup` / `bigas-production` PRs in product repos | Open those PRs via `connect_repo.py` |
| Choose module set and hosting target | Write `.env` placeholders (never print secret values) |

**Rules:** never log or commit secrets · dry-run before `--apply` · ask on step 0 decisions · finish when `python scripts/bigas_doctor.py --json` is `"ok": true` (or owner accepts remaining `warn`).

## Conversation script

1. **Opening:** *"I'll check install state with `python -m bigas setup status --json`, then walk through modules and hosting. You paste secrets when I list them."*
2. **Modules:** `python -m bigas modules list`. If the owner wants a subset, `python -m bigas modules disable marketing` (etc.) then `enable` what they need.
3. **Local run:** venv, `pip install -r requirements.txt`, `GEMINI_API_KEY=... python scripts/setup.py --noninteractive`, frontend build, `python run_core.py` or `docker compose up`.
4. **Loop:** edit `.env` → `python -m bigas setup status --json` until `missing_required` is empty for active modules.
5. **Portfolio (multi-repo):** `discover_portfolio.py` → human edits YAML → `apply_portfolio.py` plan → `--apply --skip-github` before URL → `--webhook --apply` after `BIGAS_PUBLIC_URL`.
6. **Cloud:** `python scripts/setup_cloud.py --project ID --apply [--deploy]`.
7. **Verify:** `python scripts/bigas_doctor.py --json` + smoke test (cockpit, board drag, PR review if wired).

## Scenario: finance-only, local, no Google Cloud

Acceptance path using **only** this playbook and [AGENTS.md](../../AGENTS.md):

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt

export GEMINI_API_KEY=...   # owner provides; never echo
python scripts/setup.py --noninteractive

python -m bigas modules disable marketing development product outreach social eval gateway 2>/dev/null || true
python -m bigas modules enable core finance

# Minimal finance: CURSOR in BIGAS_USAGE_PROVIDERS reuses CURSOR_API_KEY if set later; for CFO-only demo:
# BIGAS_USAGE_PROVIDERS=cursor and CURSOR_API_KEY=... when owner has one; else leave usage empty and accept CFO warn

grep -q BIGAS_MODULES .env || echo 'BIGAS_MODULES=core,finance' >> .env
# Ensure storage stays sqlite (setup.py default for local)

python -m bigas setup status --json
cd frontend && npm ci && npm run build && cd ..
python run_core.py   # http://localhost:8080 — dev token from .env
```

Expect `setup status` to show `active_modules` including `finance`, storage `sqlite`, auth `dev_token`, and `missing_required` only for keys the owner has not set yet (e.g. `CURSOR_API_KEY` if `BIGAS_USAGE_PROVIDERS` includes `cursor`). Do **not** run `setup_cloud.py`.

## Scripts reference

| Script | What it does |
|---|---|
| `python scripts/setup.py --noninteractive` | Writes `.env` from env (one LLM key required) |
| `python scripts/discover_portfolio.py` | Drafts `bigas.portfolio.yaml` from sibling clones |
| `python scripts/apply_portfolio.py` | Plans / `--apply` all portfolio rows |
| `python scripts/connect_repo.py` | Single-repo plan / `--apply` |
| `python scripts/setup_cloud.py` | Cloud Run plumbing plan / `--apply` / `--deploy` |
| `python scripts/bigas_doctor.py --json` | Full instance + repo checks |
| `python scripts/bump_workflows.py --check` | Compare product-repo pins to `BIGAS_WORKFLOW_SOURCE` |
| `python scripts/bump_workflows.py --apply` | Open PRs that bump stale `pr-review.yml` pins |

CLI:

| Command | Purpose |
|---|---|
| `python -m bigas setup status --json` | Install state |
| `python -m bigas modules list` | Module manifests |
| `python -m bigas modules enable/disable <name>` | Edit `BIGAS_MODULES` + placeholders |
| `python -m bigas doctor --module <name> --json` | Doctor filtered to one module |

## Prerequisite: one folder of clones

Product repos as subfolders of one parent (siblings of this repo is the default scan root). Non-git folders are ignored.

```bash
python scripts/discover_portfolio.py
python scripts/discover_portfolio.py --root ~/Code
```

Human edits keys, branches, `deploy_repo`, deletes unwanted rows. File is gitignored.

## Run locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
GEMINI_API_KEY=... python scripts/setup.py --noninteractive
cd frontend && npm install && npm run build && cd ..
python run_core.py
python scripts/bigas_doctor.py --offline
```

## Deploy to Cloud Run (GitHub loop)

Plan: `python scripts/setup_cloud.py --project acme-bigas --apply`. Owner sets Firebase web app, `BIGAS_PUBLIC_URL`, `BIGAS_ACCESS_KEYS`, `GITHUB_TOKEN`, `CURSOR_API_KEY`, `GITHUB_WEBHOOK_SECRET`. Deploy: `python scripts/setup_cloud.py --project acme-bigas --apply --deploy` (syncs secrets, runs `./deploy.sh`). Detail: [deploy/cloud-run.md](../deploy/cloud-run.md).

`bigas.portfolio.yaml` on deploy uploads to Secret Manager as `BIGAS_PORTFOLIO_CONFIG`.

## Connect a repo

```bash
python scripts/apply_portfolio.py              # plan
python scripts/apply_portfolio.py --apply --skip-github
python scripts/apply_portfolio.py --webhook --apply   # after BIGAS_PUBLIC_URL
```

Single repo: `connect_repo.py` with `--key`, `--repo`, `--branch` (real default: `gh repo view owner/repo --json defaultBranchRef`), `--deploy`, `--webhook`, then `--apply`. Non-`main` branches must appear in `PROJECT_BRANCH_MAPPING` as `KEY:branch`.

Pass `--branch` as the repo default. `DEFAULT:main` does not substitute `master`.

## Release models

**Development** — PRs merge to production branch; **Deploy** on Ship card.

**Production (versioned)** — **Go to production** on Ship card (preferred), or `connect_repo.py --versioned staging`.

**Staging rehearsal** — `BIGAS_STAGING_ENV_MAP` JSON with five workflow keys. Schema: [From chat to production deploy](../walkthroughs/chat-to-production-deploy.md) (Staging environment). Doctor links here when misconfigured.

## Add a project (checklist)

When the owner says "add repo X", "add this site", or "put this product on the board":

The board is created from the project key. After the key is on the live instance, `/board` shows **KEY Board** on the next load. Tickets about Bigas portfolio setup belong on the **BIG** board.

1. Collect:
   - Key: uppercase letters and digits, e.g. `ACME` (cards become `ACME-1`)
   - Display name
   - `owner/repo`
   - Default branch: `gh repo view owner/repo --json defaultBranchRef`
   - Public hostname(s), if any
   - Deploy: a `workflow_dispatch` workflow on the product repo, or `deploy.yml` on a shared infra repo (`deploy_repo`)
   - Start in **development**. Versioned production comes later with **Go to production**
2. Add a row to `bigas.portfolio.yaml` (gitignored). Cloud Run reads `BIGAS_PORTFOLIO_CONFIG`. Keep this YAML edit separate from `connect_repo.py`, which writes env maps and GitHub wiring. Include `sites` and `aliases` so chat, monitoring, and deploy targeting can resolve the hostname.

   ```yaml
   - key: ACME
     repo: acme/shop
     branch: main
     name: Acme Shop
     aliases: [acme, acme shop]
     sites: [acme.example]
     deploy: [deploy.yml]
     # deploy_repo: owner/infra-repo   # when Ship dispatches another repo
   ```

3. Dry-run `connect_repo.py`, show the owner the plan, then `--apply`. Pass `--branch` as the GitHub default. Pass `--deploy-repo` when Ship must dispatch a different repo. Pass `--bigas-url` when `BIGAS_PUBLIC_URL` is unset (`SERVER_URL` is not read).

   ```bash
   python scripts/connect_repo.py --key ACME --repo acme/shop --branch main \
     --name "Acme Shop" --deploy deploy.yml --webhook --bigas-url https://bigas.example
   # after owner approval, same flags plus --apply
   ```

   Apply writes env maps (`JIRA_PROJECT_KEY`, `BIGAS_JIRA_AUTOMATION_ALLOWED_PROJECTS` when that list is set, repo map, base branch, deploy maps, `PROJECT_BRANCH_MAPPING` when the branch is not `main`), sets Actions `BIGAS_URL` + `BIGAS_API_KEY`, and opens the product-repo `bigas-setup` PR with the pinned `pr-review.yml` caller.
4. Set the maps `connect_repo.py` leaves alone, when they apply:
   - `MONITOR_URLS` — public `https://` URL
   - `BIGAS_GA4_PROPERTY_MAP` — numeric GA4 property id
   - `BIGAS_PROJECT_LOCAL_PATH_MAP` — laptop checkout only
   - `cloudflare.zone_id` on the YAML row when crawler policy should work
5. Keep live keys out of `bigas/` and `eval/` (`python scripts/check_portfolio_leak.py`).
6. Merge the product `bigas-setup` PR. Put the board ticket key on that PR title and first body line when a ticket exists.
7. Restart local Bigas. Cloud Run: sync secrets and redeploy only when the owner asks. Then `python scripts/bigas_doctor.py --json`.
8. Confirm **ACME Board** on `/board`. Create tickets with `project_key=ACME`.
9. If coding-agent rules map repos to keys, add `owner/repo → ACME` to that table.
10. Production later: **Go to production** on the Ship card. Use `--versioned` only when the owner asks for that env-only path.

Skip a new per-project board markdown file unless the deploy path is unusual. The YAML row plus this checklist is the source of truth. Older `docs/*-board.md` pages can lag the live maps.

| Where | Development | Production adds |
|---|---|---|
| Portfolio YAML | key, repo, branch, name, aliases, sites, deploy | Same |
| Bigas env | `GITHUB_TOKEN`, `CURSOR_API_KEY`, `BIGAS_ACCESS_KEYS`, public URL, maps | Same; mode stored in app |
| Repo | `pr-review.yml`, optional deploy workflow | `cherry_pick.yml`, `rebase_release.yml` |

## Portfolio

- `bigas.portfolio.yaml` (local, gitignored) or `BIGAS_PORTFOLIO_CONFIG` on Cloud Run (uploaded by `deploy.sh` / sync when the file exists locally).
- `BIGAS_FEATURES` — deprecated UI toggles when `BIGAS_MODULES` is unset; prefer `BIGAS_MODULES`.

## Instance plugins (optional)

Private or instance-specific modules live outside AGPL core. **A fresh fork with no `plugins/` directory starts normally** — the loader skips a missing path with no error.

| Variable | When | Purpose |
|---|---|---|
| `BIGAS_PLUGINS_PATH` | Local / runtime | Directory on disk (default `./plugins` when present). Copy from `plugins.example/` or symlink for dev. |
| `BIGAS_PLUGINS_REPO` | `./deploy.sh` | `owner/repo` to clone before `docker build` |
| `BIGAS_PLUGINS_REF` | `./deploy.sh` | Git ref (default `main`) |
| `BIGAS_PLUGINS_TOKEN` | GitHub Actions deploy | Repo secret: fine-grained PAT with **Contents: read** on the private plugins repo. `deploy.sh` uses it to clone when set; local deploys can use `gh` auth instead. |

List loaded plugin manifests: `python -m bigas.plugins`. Layout and scaffolding: **[extending.md](../extending.md)**.

## Pinned reusable workflows

Product repos call **your** Bigas fork’s reusable `pr-review.yml`, pinned to a **full commit SHA** — not `@main`.

| Variable / tool | Purpose |
|---|---|
| `BIGAS_WORKFLOW_SOURCE` | `owner/bigas@<40-char-sha>`. Written when you run `connect_repo.py` or `setup.py` from a clone (origin + `HEAD`). `deploy.sh` pins it to the deployed commit when the env profile omits it, so Cloud Run images without `.git` still get a SHA. |
| `python scripts/bump_workflows.py --check` | Report connected repos whose pin is behind the target |
| `python scripts/bump_workflows.py --apply` | Open bump PRs in product repos (needs `GITHUB_TOKEN` + `gh`) |

After upgrading your Bigas fork, run `--check`, show the owner the plan, then `--apply`. Reconnecting a repo with `connect_repo.py` also refreshes the pin. The doctor warns when pins are missing or stale.

## Security before public URL

- `BIGAS_ACCESS_MODE=restricted` and `BIGAS_ACCESS_KEYS` set before exposing Cloud Run.
- `BIGAS_SESSION_SECRET` when `CHAT_AUTH_MODE=local`.
- Webhook secrets (`GITHUB_WEBHOOK_SECRET`, …) not placeholders.
- Gateway: only with restricted mode — [agent-gateway.md](../agent-gateway.md).
- Re-run `python -m bigas setup status --json` and `bigas_doctor.py --json`.

## Troubleshooting

| Symptom | Check |
|---|---|
| `setup status` shows missing keys | `python -m bigas modules list`; owner pastes values; placeholders in `.env` |
| Drag to AI does nothing | Doctor `ai_allowed`; `CURSOR_API_KEY`; logs for `jira_status_automation` |
| PR gets no review | Workflow on default branch; `BIGAS_URL` / `BIGAS_API_KEY` in repo |
| Env ignored on Cloud Run | `sync_env_to_secret_manager.py` + `./deploy.sh` |
| `gh: HTTP 403` | `gh auth status`; admin on repo for secrets/webhooks |

## Remove a repo

Drop key from maps; remove workflows and webhook from repo; restart Bigas. Board data remains until deleted in UI.