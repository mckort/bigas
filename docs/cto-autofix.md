# CTO PR autofix (`autofix_pr`)

After Bigas posts a PR review comment, you can optionally launch a **Cursor cloud agent** to push fixes onto the same PR branch.

## Flow

```text
PR opened/push
  → review_and_comment_pr → GitHub comment + Discord
       → if LGTM: Discord "Ready to merge"
         → if BIGAS_CTO_AUTO_MERGE=true: squash-merge PR (or enable GitHub auto-merge if checks pending) + Discord
         → when the PR is actually merged (auto-merge or someone else merges): move ticket to Final approval
  → if repo var BIGAS_AUTO_FIX=true (Actions loop, up to 5 rounds):
      → autofix_pr
          → skip if review is fully clean and CI is green (or not reported);
            auto-merge may squash-merge, and a landed merge moves the ticket to Final approval
          → wait and retry while non-Bigas CI checks are still running
          → launch when a non-Bigas check failed, even if the review is clean
          → leftover Minor / nits launch up to 2 extra `[bigas-autofix] [nits-only]` rounds
          → skip with loop protection if 5 autofix agents have already started
            on this PR and Blockers/Important remain, or CI is still failing
            (a red, timed-out, cancelled, or action-required check does not start another round)
          → leftover Minor after 2 nits-only rounds, or at the 5-round cap, is accepted
            (ready to merge / auto-merge)
          → if cooldown (fresh [bigas-autofix] head): Discord + PR notice, wait, retry
          → else launch Cursor cloud agent (workOnCurrentBranch)
      → poll autofix_followup until agent terminal
          → Discord + Activity: autofix completed / failed / without commits (not the CTO chat thread)
          → re-review updated diff
          → if LGTM and CI is green, or leftover Minor after the nits budget / 5-round cap and CI is green: Discord "Ready to merge"
            → if BIGAS_CTO_AUTO_MERGE=true: squash-merge or enable GitHub auto-merge + Discord
            → when the PR is actually merged: move ticket to Final approval
          → if the review is clean but CI is still running: wait, then merge or launch another round
          → if the review is clean but CI failed and rounds remain: launch another autofix round with the check log
          → if that same CI failure is already at the iteration cap: loop protection, no further round
          → else if under 5 rounds: next autofix round with updated review
          → else: Discord + Jira comment — loop protection, manual handling

Base branch advances (another PR merges into it, or a direct push to main /
master / develop / staging-*):
  → heal_base_conflicts lists open PRs targeting that base with merge conflicts
  → for each conflicted PR: same autofix_pr → autofix_followup → auto-merge loop
    (works for every product repo that calls the shared pr-review workflow)
```

Optional auto-merge is off by default (`BIGAS_CTO_AUTO_MERGE=false`). When enabled, the **Actions loop** (`auto_merge: true` on `review_and_comment_pr`) tries an immediate squash-merge once the review is fully clean, or leftover Minor remains after two nits-only autofix rounds or the five-round cap. Chat/MCP review calls omit that flag and never merge. If the PR is still a draft, it is marked ready for review first. If required checks block the merge, Bigas enables GitHub native auto-merge instead. The linked ticket moves to Final approval only after the PR is merged (including a later GitHub auto-merge or a human merge).

After each autofix round finalizes, Discord includes Cursor token usage + a list-price estimate when available. For weekly rollups across Cursor autofix and LLM review logs, see [cto-ai-usage.md](./cto-ai-usage.md).

## Server config (Bigas)

1. `CURSOR_API_KEY` in `.env.bigas-*` and Secret Manager (`SECRET_MANAGER_SECRET_NAMES`).
2. Cursor GitHub app installed on the target repos (same as Cloud Agents in the IDE).
3. Existing `GITHUB_TOKEN` (used to read the Bigas review comment + PR head commit).

Optional:

- `BIGAS_CTO_AUTOFIX_MODEL` (Cursor model id). Default `grok-4.7` for every project. The Cursor cloud-agent API rejects `claude-opus-5-thinking-high` and `claude-opus-5-5-medium`.
- `BIGAS_CTO_AUTOFIX_MAX_ITERATIONS` (default `5`) — max Cursor autofix agents started on this PR after a review. Several `[bigas-autofix]` commits from one agent are one round. Leftover Minor at this cap is accepted.
- `BIGAS_CTO_AUTOFIX_MINOR_ITERATIONS` (default `2`) — max nits-only agent starts before leftover Minor is accepted.
- `BIGAS_CTO_AUTOFIX_COOLDOWN_SECONDS` (default `120`) — skip launching another autofix while the PR head is still a fresh `[bigas-autofix]` commit (reduces overlapping agents). Cooldown is **skipped** when a newer Bigas review comment already exists after that head commit (typical after an autofix push cancels/restarts Actions). The Actions loop waits/retries in short slices until the window expires instead of stopping early. Bigas also posts/updates a visible PR comment (`<!-- bigas-autofix-cooldown-marker -->`) so cooldown is not mistaken for a hang.
- `BIGAS_CTO_AUTO_MERGE` (default `false`) — when `true`, squash-merge the PR after a clean review, or leftover Minor after two nits-only rounds / the five-round cap, **if the caller passed `auto_merge: true`** (Actions loop / prepare-deploy). Chat reviews only post the comment. Posts **PR auto-merged** to Discord and the Activity feed (not the CTO chat thread). The card includes the Jira issue label when known. Draft PRs are marked ready for review first (Cursor `autoCreatePR` sometimes opens drafts, which GitHub will not merge). If required checks block an immediate merge, Bigas enables GitHub native auto-merge and posts **PR auto-merge enabled** instead. Both paths pass the current PR title (with ticket key) as the squash commit headline so GitHub cannot substitute the first branch commit subject. Requires `GITHUB_TOKEN` with merge permission and repo setting **Allow auto-merge**. The linked ticket moves to **Final approval (manual)** only after the merge lands (same hook if someone else merges).

## Repo config

In the product repo (Actions variables/secrets):

| Name | Type | Value |
|---|---|---|
| `BIGAS_URL` | variable | Cloud Run URL |
| `BIGAS_API_KEY` | secret | Bigas access key |
| `BIGAS_AUTO_FIX` | variable | `true` to enable autofix step |

Copy the latest [caller](./pr-review.caller.yml) so the product repo tracks [pr-review.yml](../.github/workflows/pr-review.yml) (review, autofix, `notify_merged`, conflict heal on base push/merge).

## API

### `POST /mcp/tools/autofix_pr`

```json
{
  "repo": "owner/repo",
  "pr_number": 1,
  "force": false
}
```

- `force: true` bypasses clean-review and loop-protection guards (smoke/debug only).
- Success (launched): `{ "success": true, "launched": true, "autofix_round": 2, "max_iterations": 5, ... }`
- Success (skipped): `{ "success": true, "skipped": true, "reason": "..." }`
- Loop protection: `{ "skipped": true, "loop_protection": true, "autofix_count": 5, ... }`

### `POST /mcp/tools/autofix_followup`

Polled by GitHub Actions after launch:

```json
{
  "repo": "owner/repo",
  "pr_number": 1,
  "agent_id": "bc-...",
  "run_id": "run-..."
}
```

- Not done yet: `{ "done": false, "status": "RUNNING", ... }`
- Done + re-reviewed: `{ "done": true, "ok": true, "rereviewed": true, "ready_to_merge": true, "comment_url": "...", "auto_merge": { ... } }`
- Done but no **new** `[bigas-autofix]` commit since launch (pass `baseline_head_sha` from `autofix_pr.head_sha`): Discord notice, then **re-review anyway** so false-positive findings can be cleared (`{ "fixes_pushed": false, "rereviewed": true }`). If the agent stopped to ask for confirmation, skip re-review. After a no-push re-review that is still dirty, the Actions loop stops.
- After max rounds without LGTM: `{ "loop_protection": true }` + Discord/Jira manual-handling notice

Discord “round N/M” uses how many autofix agents have been started on this PR. One agent that pushes several commits and triggers one new review is one round. An Actions attempt that never starts an agent does not count.

The autofix prompt instructs the agent **not** to ask for confirmation and to push fixes immediately. It also tells the agent to remove leftover dead/unused code from its own fixes (not a repo-wide cleanup).

## Guards

- Skip when review looks like LGTM / no leftover findings, **except** when GitHub reports merge conflicts (`mergeable_state` dirty / conflicting) — then launch the same Cursor autofix agent to rebase or merge the base branch and resolve conflicts — **or** when a non-Bigas check on the PR head has failed. A completed check counts as failed when its conclusion is `failure`, `timed_out`, `cancelled`, or `action_required` (a timeout is not a green check). Failed lint, test, typecheck, and unused-file jobs are included in the agent prompt, using the check-run summary when annotations and the job log are empty. The loop waits while those checks are still running, and does not mark the PR ready to merge until they are green. Bigas's own review jobs, and GitHub billing or spending-limit failures, are ignored. An npm audit failure may use `npm audit fix` without `--force`; a breaking major upgrade is not taken just to silence the advisory.
- Leftover Minor / nits (including structured `### Minor` with empty Blockers/Important) launch up to `BIGAS_CTO_AUTOFIX_MINOR_ITERATIONS` (default 2) extra rounds using `[bigas-autofix] [nits-only]`
- After those two nits-only rounds, or at the overall 5-round cap with only Minor left, accept leftover nits and treat the PR as ready to merge
- When autofix runs for Blockers/Important, the agent also fixes Minor items from the same review
- Stop after `BIGAS_CTO_AUTOFIX_MAX_ITERATIONS` (default 5) autofix agents started on this PR if Blockers/Important remain, or if CI is still failing. The cap is checked before a failing check can launch another round. The count is the hidden PR comment `<!-- bigas-autofix-rounds-marker -->`, not the number of `[bigas-autofix]` commits.
- Cooldown when head is a fresh `[bigas-autofix]` commit *and* no newer Bigas review exists yet: Actions waits/retries; Bigas posts a PR cooldown notice. If review is already newer than the autofix head, the next agent launches immediately.

**Actions note:** `pr-review.yml` skips workflow runs whose head commit **subject** contains `[bigas-autofix]` **only while another Bigas PR review run is still in flight** for that PR (gate job). That prevents the autofix push from cancelling the owner job or starting a second full review/merge cycle. If the owner job timed out, the next synchronize re-enters review so the PR is not left with a stale Blockers comment. Actions polls Cursor for up to **~60 minutes** per autofix round (was ~30m). After the agent is done, finalize retries Cursor **5xx/timeouts**. If those retries are exhausted and the agent finished successfully, Actions falls back to `review_and_comment_pr` (also retried on 5xx; already-merged or HTTP 404 is a skip) with auto-merge. That fallback counts as a pushed fix only when the PR head moved past the launch SHA, so a failed agent or a finish with no new commit does not start another autofix round. Bigas also skips review / final-approval Discord / auto-merge quietly when the PR is already merged.
- Agent prompt requires that marker in any commits it creates, prefixed by the PR ticket key (`VFA-53: [bigas-autofix] …`) so prepare-deploy can match git to the board. If the PR has no key, Bigas creates a board ticket (stamped with the versioned feature branch, board default, or lowest unreleased version), retitles the PR, and squash-merges with that title.
- Re-review after autofix uses a verification prompt and the previous Bigas comment, so it should not invent a fresh set of nits each round
