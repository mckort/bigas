## Getting started: from first card to production

Bigas is built around one loop: **a card on the built-in board becomes a reviewed pull request, and the pull request reaches production.** Every project runs that loop in one of two modes: **development** first, **production** once real users depend on it. You switch a project with one button.

### The board loop (both modes)

The board at `/board` is Jira-like and built in. No Jira account needed. Each GitHub repo is one board project with a short key (`ACME` → cards `ACME-1`, `ACME-2`). AI columns run on their own; manual columns wait for you, and those cards show up under **Needs you** in the cockpit.

| Column | Who | What happens |
|---|---|---|
| To Do | You | Write a title and a short brief. A screenshot helps. |
| Research and describe (AI) | AI | Product agent reads the repo and writes the description. |
| Description approval (manual) | You | Approve, or send back with a comment. |
| Design and plan (AI) | AI | CTO agent reads the relevant files and writes the implementation plan. |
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

A third mode exists for apps that need a full rehearsal: a **staging environment** built from production plus a database copy, then deployed. It is configured per project in `BIGAS_STAGING_ENV_MAP` ([how](setup/PLAYBOOK.md#release-models)).

### Step by step

| Step | You do | You need |
|---|---|---|
| 1. Run locally | [MVP Quickstart](quickstart-mvp.md): open `/board` and `/chat` | One LLM key |
| 2. Deploy | [Deploy guides](deploy/cloud-run.md) (Cloud Run) or [docker-server.md](deploy/docker-server.md). GitHub has to reach Bigas for reviews and deploys | VPS, Fly.io, or Google Cloud (Firebase for Cloud Run sign-in) |
| 3. Connect a repo | [connect-github-repo.md](setup/connect-github-repo.md), or [setup/PLAYBOOK.md](setup/PLAYBOOK.md) | `GITHUB_TOKEN`, `CURSOR_API_KEY`, `BIGAS_ACCESS_KEYS`; a deploy workflow in the repo for the Ship card |
| 4. Work in development | Cards → PRs → merged to `main`; **Deploy** on the Ship card | |
| 5. Go to production | **Go to production** on the Ship card; merge the PR it opens | The same GitHub token as development |
| 6. Ship versions | Cards land on `staging-x.y.z`; **Prepare deploy** when the version is ready | |

Run `python scripts/bigas_doctor.py` at any step. It checks the instance and every connected repo, and gives a fix for each problem.

**Around the loop:** the cockpit (`/`) collects what needs you, what the AI is doing, every Ship card and the week's numbers. Chat (`/chat`) has Chief of Staff plus Product, CTO, CFO and DevOps. Objectives, Marketing and email outreach are optional ([optional areas](reference/optional-areas.md)). Jira is optional too: connect it only if you already run a Jira board you want to keep.

---
