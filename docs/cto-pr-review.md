# CTO PR review (review_and_comment_pr)

The **review_and_comment_pr** tool reviews a pull request diff with AI (default: Gemini via Google AI API key) and posts or updates a single comment on the GitHub PR. Repeated runs update the same comment (identified by a hidden marker) to avoid spam.

## Add to your repo (repo you want reviewed)

Do this in the **repository where you open pull requests**. Do **not** copy the full workflow — every product repo must call the canonical file so review → autofix → merge → Final approval stays identical.

**1. Add the caller workflow**  
Create `.github/workflows/pr-review.yml` from [pr-review.caller.yml](./pr-review.caller.yml):

```yaml
name: Bigas PR review
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review, closed]
  push:
    branches: [main, master, develop, "staging-*"]
permissions:
  contents: write
  pull-requests: write
jobs:
  bigas:
    uses: your-org/bigas/.github/workflows/pr-review.yml@0123456789abcdef0123456789abcdef01234567
    with:
      bigas_url: ${{ vars.BIGAS_URL }}
      auto_fix: ${{ vars.BIGAS_AUTO_FIX || 'true' }}
    secrets:
      BIGAS_API_KEY: ${{ secrets.BIGAS_API_KEY }}
      GH_PAT_FOR_BIGAS: ${{ secrets.GH_PAT_FOR_BIGAS }}
```

When a PR merges (or the caller’s `push` fires on `main` / `master` / `develop` /
`staging-*`), the shared workflow also scans open PRs targeting that base for
merge conflicts and runs the same autofix loop so they are not stuck waiting for
a human.

The implementation ([pr-review.yml](../.github/workflows/pr-review.yml) in this repo) includes `notify_merged` on PR close so a human merge or delayed GitHub auto-merge still moves the linked ticket to Final approval. Diff fetch uses `github.token` first so a stale `GH_PAT_FOR_BIGAS` cannot 401 the job.

**2. Configure in GitHub**  
In your repo: **Settings → Secrets and variables → Actions**.

- **Variable** `BIGAS_URL`: your Bigas Cloud Run URL (e.g. `https://bigas-xxx.run.app`). **Required** – the workflow fails with a clear error if this is missing.
- **Variable** `BIGAS_REVIEW_SETTLE_SECONDS` *(optional)*: whole seconds to wait before every review, including a single commit, so a burst of pushes becomes one run. Default `120`. `0` skips the wait. Workflow input `settle_seconds` overrides this.
- **Secret** `BIGAS_API_KEY`: one of your Bigas access keys (same as `BIGAS_ACCESS_KEYS`).
- **Secret** `GH_PAT_FOR_BIGAS`: GitHub PAT with repo scope *(optional if `GITHUB_TOKEN` is set in Bigas Secret Manager)*.
- Discord: Bigas posts to the CTO channel using **DISCORD_WEBHOOK_URL_CTO** from **GCP Secret Manager** (add to `SECRET_MANAGER_SECRET_NAMES`). No GitHub secret needed.

**3. Commit and push**  
`git add .github/workflows/pr-review.yml && git commit -m "Add Bigas PR review workflow" && git push`

On the next PR (open or push), the workflow runs and Bigas posts or updates the review comment.

Optional autofix (Cursor cloud agent): set repository variable `BIGAS_AUTO_FIX=true` and ensure Bigas has `CURSOR_API_KEY`. See [cto-autofix.md](./cto-autofix.md).

The workflow **skips** review runs whose PR head commit **subject** contains `[bigas-autofix]` **when another Bigas PR review run is still in flight** for that PR (a separate `gate` job), so autofix pushes do not cancel the in-flight review/autofix job or start a duplicate “CTO PR review started” cycle. If that owner job already finished or timed out, gate lets review continue so orphaned autofix heads are re-reviewed. Other pushes wait before review so a burst of commits collapses into one Bigas call. That wait runs on **every** review, including an isolated single commit. The default is **120 seconds**. Set reusable-workflow input `settle_seconds` or repository variable `BIGAS_REVIEW_SETTLE_SECONDS` to a whole number of seconds (`0` skips the wait). An explicit `settle_seconds` input wins over the variable. A newer commit cancels that wait, so the review runs for the commit that stayed at the head. Bigas also skips the model call when the pull request comment already records that head SHA. On `pull_request` **closed** + merged, a `notify_merged` job calls `notify_pr_merged` so a human merge (or delayed GitHub auto-merge) still moves the linked ticket. Server-side, Bigas also no-ops quietly when the PR is already merged, and skips the Final-approval Discord ping when the ticket is already in that status.

Optional auto-merge: set Bigas env `BIGAS_CTO_AUTO_MERGE=true` to squash-merge when the review is fully clean, or leftover Minor remains after two nits-only autofix rounds or the five-round cap. The Actions loop passes `auto_merge: true`; chat/MCP `review_and_comment_pr` does not merge unless that flag is set. Discord/Activity **PR auto-merged**, or **PR auto-merge enabled** if checks are still pending. Squash commit headline is the current PR title plus number so the ticket key survives GitHub’s “use first commit” default. The card includes the Jira issue label when the PR is linked (`BIG-15` — summary). Draft PRs are marked ready for review first. Default is off. Repo must allow auto-merge. PR review, autofix, Ready to merge, Final approval, and auto-merge cards go to Discord and the chat Activity feed, not the CTO thread.

Dead/unused code this PR introduced or made unused (imports, functions, helpers, files, replaced call sites) is classified as **Important**, so it blocks ready-to-merge / auto-merge and triggers autofix. Reviewers must not hunt pre-existing unused code elsewhere in the repo, must not flag a replaced file when other files may still reference it, and must not write “ready to merge” while Blockers, Important, or Minor still have findings.

Product-specific false-positive rules stay out of the shared review prompts. The VC Field Assistant invite and shared-company checks are appended only when the review target is that repository (`VFA` in the project repo map, default `mckort/vcfieldassistant`).

## Server-side configuration (Bigas)

1. **GitHub Personal Access Token**
   - Create a PAT with `repo` scope (or at least read/write for pull request comments).
   - For auto-merge (`BIGAS_CTO_AUTO_MERGE=true`), the token must also be allowed to merge PRs (Contents + Pull requests write; branch protection must permit the token).
   - Store it as `GITHUB_TOKEN` in your environment or in Google Secret Manager (add `GITHUB_TOKEN` to `SECRET_MANAGER_SECRET_NAMES` and sync with `scripts/sync_env_to_secret_manager.py`).

2. **OpenAI API**
   - `OPENAI_API_KEY` must be set (already required for other Bigas features).
   - Optional: `BIGAS_CTO_PR_REVIEW_MODEL` to override the model (default: `gemini-3.1-pro-preview`; recommended: `gemini-pro-latest`).
   - Optional: `BIGAS_CTO_PR_REVIEW_MAX_TOKENS` (default `8000`, max `65536`) for longer reviews.
   - Optional: `BIGAS_CTO_PR_REVIEW_THINKING_BUDGET` (default `8192`) and `BIGAS_CTO_PR_REVIEW_MAX_CONTINUATIONS` (default `3`) to avoid mid-review cutoffs on Gemini thinking models.
   - Optional: `BIGAS_CTO_PR_REVIEW_MAX_DIFF_CHARS` (default `2000000`, max `8000000`) for how much of the diff is sent to the model.

## Request

- **POST** `/mcp/tools/review_and_comment_pr`
- **JSON body**
  - `repo` (required): `"owner/repo"`
  - `pr_number` (required): integer
  - `diff` (optional): PR diff text. If omitted or empty, Bigas fetches the PR diff from the GitHub API.
  - `instructions` (optional): extra instructions for the reviewer
  - `phase` (optional): `"initial"` (default) or `"post_autofix"`. Initial reviews use an exhaustive checklist prompt; post-autofix reviews verify the previous Bigas comment and only raise new blockers/important issues.
  - `github_token` (optional): override GitHub PAT (if not using `GITHUB_TOKEN` env)
  - `llm_model` (optional): override model for this request
  - `auto_merge` (optional, default false): when true, squash-merge if the review is clean. The Actions loop sets this; chat/MCP callers omit it.

## Example: GitHub Action

```yaml
- name: Get PR diff via GitHub API
  env:
    GH_TOKEN: ${{ secrets.GH_PAT_FOR_BIGAS || github.token }}
    PR_NUMBER: ${{ github.event.pull_request.number }}
  run: |
    set -euo pipefail
    HTTP_CODE=$(curl -sS -w "%{http_code}" -o diff.txt \
      -H "Accept: application/vnd.github.diff" \
      -H "Authorization: Bearer $GH_TOKEN" \
      -H "X-GitHub-Api-Version: 2022-11-28" \
      "https://api.github.com/repos/${GITHUB_REPOSITORY}/pulls/${PR_NUMBER}")
    if [ "$HTTP_CODE" != "200" ]; then
      echo "Failed to fetch PR diff from GitHub API (HTTP $HTTP_CODE)"
      cat diff.txt || true
      exit 1
    fi

- name: Trigger Bigas review + comment
  env:
    BIGAS_URL: ${{ vars.BIGAS_URL }}
    BIGAS_API_KEY: ${{ secrets.BIGAS_API_KEY }}
    GH_PAT: ${{ secrets.GH_PAT_FOR_BIGAS }}
  run: |
    python3 -c "
    import json, os
    with open('diff.txt', encoding='utf-8', errors='replace') as f:
        diff = f.read()
    payload = {
        'repo': os.environ['GITHUB_REPOSITORY'],
        'pr_number': ${{ github.event.pull_request.number }},
        'diff': diff,
        'github_token': os.environ.get('GH_PAT', ''),
        'auto_merge': True,
    }
    with open('payload.json', 'w') as f:
        json.dump(payload, f)
    "
    curl -sS -X POST "$BIGAS_URL/mcp/tools/review_and_comment_pr" \
      -H "Content-Type: application/json" \
      -H "Authorization: Bearer $BIGAS_API_KEY" \
      -d @payload.json
```

Prefer the GitHub API diff over local `git diff`: if the PR is merged into the base branch before the job runs, a local three-dot diff can be empty while the PR diff endpoint still returns the changes. Bigas also fetches the PR diff server-side when `diff` is omitted or blank.
If `GITHUB_TOKEN` is configured in Bigas (e.g. via Secret Manager), you can omit `github_token` from the request.

## Response

- **Success**: `{ "success": true, "comment_url": "https://github.com/...", "review_posted": true, "used_model": "gemini-pro-latest", "usage": { "model": "...", "attempts": 1, "prompt_tokens": 42000, "candidates_tokens": 3100, "thoughts_tokens": 7200, "total_tokens": 52300, "est_cost_usd": 0.18, "cost_estimate": true } }`
- **Error**: `{ "error": "..." }` with status 400 (validation), 401/403 (GitHub auth), 404 (repo/PR not found), 500 (OpenAI), 502 (GitHub API).

`usage.est_cost_usd` is a **list-price estimate**. Thinking tokens are billed as output. When Gemini omits `thoughts_token_count` (typical for Pro PR review), billed output is `total_tokens − prompt_tokens`, not visible `candidates_tokens` alone. Each LLM call is logged via `get_llm_client()` as a JSON line with `"event": "llm_usage"` / `"feature": "cto_pr_review"` in Cloud Run logs (no separate review-total line — that would double-count). `fetch_ai_usage` re-estimates from token counts so older log lines that stored a candidates-only cost are corrected. The Discord **done** notification (not the started message) is a single message that starts with `PR:` and `Comment:` so the review body stays tied to the pull request, then appends the cost estimate, e.g. `Estimated LLM cost: ~$0.1800 (gemini-pro-latest, 1 attempt)`.

## Diff size

Diffs larger than 2,000,000 characters (by default) are truncated and a note is prepended to the review. Override with `BIGAS_CTO_PR_REVIEW_MAX_DIFF_CHARS` (minimum 10,000, maximum 8,000,000).

## Review length / tokens

The length of the generated review is controlled by these environment variables:

- `BIGAS_CTO_PR_REVIEW_MAX_TOKENS` — max output tokens per generation call (default `8000`, min `1000`, max `65536`).
- `BIGAS_CTO_PR_REVIEW_THINKING_BUDGET` — Gemini thinking budget (default `8192`; set `0`/`off` to omit). Thinking shares the output token budget on Gemini thinking models, so capping it leaves room for the visible review.
- `BIGAS_CTO_PR_REVIEW_MAX_CONTINUATIONS` — if the model hits `MAX_TOKENS` (or the text looks mid-cut), Bigas continues generation up to this many extra calls (default `3`).

If reviews still end mid‑sentence, raise `BIGAS_CTO_PR_REVIEW_MAX_TOKENS` and/or lower the thinking budget.
