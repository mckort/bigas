## Connect a GitHub repo

Each product repo becomes a board project with a short key (`ACME` → cards `ACME-1`, `ACME-2`). After the key is live, `/board` creates **ACME Board** on the next load. Connecting it means a portfolio YAML row, settings on Bigas, and workflows in the repo. Full agent checklist: [PLAYBOOK → Add a project](PLAYBOOK.md#add-a-project-checklist).

Add the YAML row first (`bigas.portfolio.yaml`, gitignored), including `sites` and `aliases`. `connect_repo.py` writes env maps and GitHub wiring. Set `MONITOR_URLS` and GA4 maps separately when the site has them.

```bash
python scripts/connect_repo.py --key ACME --repo acme/shop --branch main --name "Acme Shop" --deploy deploy.yml --webhook          # plan
python scripts/connect_repo.py --key ACME --repo acme/shop --branch main --name "Acme Shop" --deploy deploy.yml --webhook --apply  # do it
python scripts/bigas_doctor.py                                                                                                    # verify
```

| Where | What | Gives you |
|---|---|---|
| Portfolio YAML | `key`, `repo`, `branch`, `name`, `aliases`, `sites`, `deploy`, optional `deploy_repo` | Hostname and chat resolution; Cloud Run portfolio secret after deploy |
| Bigas `.env` | `JIRA_PROJECT_KEY(S)`, `BIGAS_JIRA_PROJECT_REPO_MAP`, `BIGAS_JIRA_REPO_BASE_BRANCH_MAP`, `BIGAS_PROJECT_NAME_MAP` | An ACME board whose AI columns open PRs on `acme/shop` |
| Bigas `.env` | `BIGAS_DEPLOY_WORKFLOW_MAP` (`--deploy`) | An ACME card under **Ship** and deploys from chat |
| Bigas `.env` | `PROJECT_BRANCH_MAPPING` | The branch Cursor starts from. `--branch master` writes `KEY:master`. `--versioned staging` writes `KEY:staging` (or use **Go to production** on the Ship card later). `DEFAULT:main` does not mean the repo's default branch |
| Repo | Actions variable `BIGAS_URL`, secret `BIGAS_API_KEY` | Workflows can call Bigas |
| Repo (a pull request on `bigas-setup`) | `.github/workflows/pr-review.yml`, plus `cherry_pick.yml` and `rebase_release.yml` with `--versioned` | Review → autofix → merge → Final approval on every PR |
| Repo (`--webhook`) | `workflow_run` webhook | Self-healing CI when an Actions run fails |

New projects start in development mode (see [getting-started.md](../getting-started.md)). Switch to production later with **Go to production** on the project's Ship card. The full checklist: [PLAYBOOK → Add a project](PLAYBOOK.md#add-a-project-checklist).

Every new project needs its own `PROJECT_BRANCH_MAPPING` entry when its GitHub default branch is not `main`. Look the branch up (`gh repo view owner/repo --json defaultBranchRef`) and pass it as `--branch`. `connect_repo.py` then writes `KEY:master` (or whatever that branch is). `DEFAULT:main` only covers projects that are not named in the map. Leaving a `master` repo unnamed sends implement at `main`, which that repo does not have, so dragging a card to **In Progress (AI)** never starts an agent. AuraLearn is `AURA:master`. Fulfil Your Dream Adventure is `FYDA:master`.

Merge the setup pull request, restart Bigas (or `./deploy.sh` when the owner asks), and run the doctor. The repo needs a public Bigas URL (`BIGAS_PUBLIC_URL` or `--bigas-url`), so connect repos after [deploying to production](../deploy/cloud-run.md) (or [docker-server.md](../deploy/docker-server.md)). Put the board ticket key on the setup PR when a ticket exists. Release models and troubleshooting: [PLAYBOOK.md](PLAYBOOK.md).

---
