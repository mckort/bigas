## Walkthrough: from chat to production deploy

This is the flow that makes the **DevOps** specialist work: you ask in chat, Bigas never SSH:es into a server, and GitHub Actions runs the **same deploy scripts** you already use locally.

![DevOps chat: deploy risk check, confirm, and activity sidebar](../../assets/images/chat-devops.png)

Think of three layers:

1. **Chat is the remote control.** You talk to **DevOps** (or **Chief of Staff**, who delegates). Bigas does not run `gcloud` or `firebase` itself. It (a) diffs git for risky files (migrations, lockfiles, deploy config), (b) tells GitHub “run these workflows on `main`”, (c) HTTP-checks the live URL when you ask for status later.
2. **GitHub Actions is the workshop.** Target repos need workflow files with `on: workflow_dispatch` (manual/API start, not only on push). For VC Field Assistant that is `deploy-backend.yml` and `deploy-web.yml`, which wrap `deploy-vcfieldassistant-backend.sh` and `deploy-vcfieldassistant-web.sh`. For **Bigas itself** (`BIG`) that is `deploy.yml`, which wraps `./deploy.sh` (Docker build + Cloud Run `mcp-marketing`). A GitHub-hosted runner checks out the repo, logs into GCP, writes env files from GitHub secrets, and executes those scripts.
3. **Three identities, three jobs.** Your **`GITHUB_TOKEN`** in Bigas only needs Actions write so it can *press the button*. A dedicated GCP deploy service account (GitHub OIDC / Workload Identity — no JSON key in secrets) is allowed to push images and `gcloud run deploy`. The **runtime** service account is still what the app uses in production; the deploy account may impersonate it only while deploying.

**Map:** `BIGAS_JIRA_PROJECT_REPO_MAP` says which GitHub repo a Jira project is. `BIGAS_DEPLOY_WORKFLOW_MAP` says which workflow filenames to dispatch (VFA defaults to the two files above if unset; include `BIG:deploy.yml` for this repo and `AURA:deploy.yml,eas-preview-ios.yml` for AuraLearn). `BIGAS_DEPLOY_REPO_MAP` optionally points those workflows at a different repo — used for GPWW/FYDA/REM/MYL/FRI/POF, which deploy by SSHing to the shared VM in `multiple-websites-491407` via `mckort/gcp-single-vm-webstack` `deploy.yml` (FRI and POF default to that infra repo in code). BIG and AURA dispatch `deploy.yml` on their own repos (Cloud Run). AuraLearn’s default branch is `master`. Workflows must exist on the **infra repo default branch** (or the product default branch for BIG and AURA) or dispatch returns 404. When the deploy repo differs, Bigas dispatches on that default branch and passes `site=<product-repo-name>` plus `ref=<product-branch>` so `deploy.sh` only pulls that app at the requested ref. POF sends `site=pass-or-fund`.

**One-time setup on the product repo** (example: vcfieldassistant or this repo): add the workflow YAML, then run that repo’s `./scripts/setup-github-actions-deploy.sh` so it creates the deploy service account, binds GitHub OIDC, and uploads `.env` as an Actions secret. Re-run the script when those files change. For Bigas itself, also sync `BIGAS_DEPLOY_WORKFLOW_MAP` to Secret Manager so the running instance can resolve project `BIG`.

In chat after that: ask DevOps to check deploy risk for VFA or Bigas, confirm if the risk level is medium/high, then deploy. Bigas returns the Actions run URL; don’t wait in the same turn for a long build — ask for status (and a site health check) when it should be done.

**Staging environment.** This is a real stack you build and tear down, not a git branch named `staging-x.y.z`. Type **prepare staging**, **update staging**, **teardown staging**, or **prepare deploy GPW-PROD** (or open **Prepare deploy**, pick the project, and choose the command). With one configured project the project key is optional. With more than one, name it: **prepare staging GPW-PROD**. Prepare staging reviews the candidate branch against production and, when that review is clean, dispatches the project's prepare workflow (for GPW-PROD: build staging from the live production image and a production database copy). Update staging deploys that reviewed SHA, runs migrations, and leaves maintenance on if the post-check fails. Teardown asks, then destroys only that staging stack. Prepare deploy requires the green rehearsal, takes a production backup, asks, then deploys with maintenance on until the post-check is green. A failed update or production deploy starts autofix and does not turn maintenance off.

Portfolio defaults define staging specs; customer-specific staging pipelines (for example GPW) load from the `gpw_staging` [plugin](../extending.md). `BIGAS_STAGING_ENV_MAP` is a JSON object that adds or replaces entries:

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

Tool internals: **[docs/architecture.md](../architecture.md)** (DevOps). Product-repo wiring: that repo’s README (GitHub Actions deploy).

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
