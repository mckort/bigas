## Walkthrough: from Jira card to merged PR

This is the flow that makes the **Product Manager** and **CTO** specialists work together: dragging a card triggers AI research, then AI design, then an AI-implemented pull request — with a human approval gate between every AI step. The default board is Bigas's own Kanban at `/board`. Jira is optional: same columns and the same drag if you already have a Jira project (`JIRA_*`, `USE_INTERNAL_BOARD=false`).

![Kanban board with To Do, AI research/plan columns, and KR-linked cards](../../assets/images/board.png)

Say you write a card with just a **Brief** — a couple of sentences on what you want and why — and drag it into the first AI column.

**Tasks / Bugs / Stories** use this implement-a-PR loop:

1. **`Research and describe (AI)`** — A Product agent reads the Brief, opens the repo files it needs, and writes an **AI Research** section onto the issue (your Brief is left untouched). When **objectives** are enabled and the project has active Objectives with Key Results, Bigas may conservatively auto-link an unlinked card to exactly one KR (confidence ≥ `OKR_AUTO_LINK_THRESHOLD`, default 0.8) and note the link in the research text; manual KR links or clears are never overwritten. The card moves itself to **Description approval (manual)** and posts to your `bigas-pm` Discord channel and the Product Manager chat. You read the research, edit if needed, and drag the card forward yourself.
2. **`Design and plan (AI)`** — A CTO agent reads Brief + Research, opens the files the plan depends on, and writes an **AI Plan**: the concrete implementation approach. Moves to **Design approval (manual)**, posts to `bigas-cto` and the CTO chat. Again, a human reviews and approves by dragging the card.
3. **`In Progress (AI)`** — Bigas launches a Cursor cloud agent against the repo mapped to this Jira project, waits on that request until the agent finishes (Cloud Run CPU), and opens a pull request. If Cursor cannot auto-create the PR after pushing the branch, Bigas opens it with `GITHUB_TOKEN`. The PR link is commented on the issue; you get pinged in `bigas-cto` and the CTO chat. **Simple tickets can skip steps 1–2:** a title, short brief, and/or screenshot is enough — drag straight from To Do to this column and Cursor implements the smallest matching change.
4. Once the CTO specialist's autofix loop reports the PR is **ready to merge**, Discord pings you. The card stays in **In Progress (AI)** until the PR is **merged** (Bigas auto-merge, GitHub auto-merge after checks, or a human merge). Then Bigas finds the ticket key from the PR title or branch and moves the card to **Final approval (manual)**. How that review/autofix loop works: [from PR to ready to merge](pr-to-ready-to-merge.md).

**Epics** take a different path (Goal Engine). Dragging an Epic into those same AI columns does **not** launch a Cursor implement agent. Instead Bigas creates child Tasks linked to the Epic, then (once the Epic is In Progress) posts a weekly progress report. Details: [Proactive Goal Engine](../reference/api-and-scheduler.md#proactive-goal-engine-cloud-scheduler). Quarterly aims are **Objectives**, not Epics — see [quarterly Objective to shipped work](quarterly-objective-to-shipped-work.md).

Every AI step lands in a column with **"(manual)"** in the name — cards do not advance without a human drag. Merging the PR stays manual unless you enable `BIGAS_CTO_AUTO_MERGE` (see [cto-autofix.md](../cto-autofix.md)).

**From chat:** agents read your ask, call tools for facts, then answer — they do not paste a raw lookup as the reply. Any specialist or Chief of Staff can look up tickets/Epics with `lookup_ticket` (one key, several keys, or a range like `BIG-15 to BIG-18`) and create a Task, Feature, Bug, or Improvement with `create_ticket` (Marketing sets `marketing=true`). Use **Improvement** for polish, UX, copy, and other upgrades to existing behavior; **Feature** stays for new user-facing product work. Parent is optional: link an Epic only when the new work belongs under that goal; otherwise create a standalone ticket. When discussing a ticket, the reply includes the ticket title as a Markdown link and a **Move to next column** button as a footer. Clicking it advances the issue one workflow step (same as dragging on the board) and logs the move in the chat **Activity** sidebar.

**Prompt workstream:** by default Bigas uses **product** Research/Design/Implement prompts. Add the Jira label `marketing` on website/SEO/content issues to switch to marketing-oriented prompts (audience, copy, SEO, site files in the repo).

Under the hood, each column is wired the same way: a **Jira Automation** rule (not the admin "Webhook listener") does a **Send web request** to `jira_status_automation` whenever an issue enters that status. One rule per AI status, same URL and headers, different trigger:

```bash
curl -X POST https://your-service-url.a.run.app/mcp/tools/jira_status_automation \
  -H "Content-Type: application/json" \
  -H "X-Bigas-Webhook-Secret: $JIRA_AUTOMATION_WEBHOOK_SECRET" \
  -d '{
    "issue_key": "PROJ-123",
    "to_status": "Design and plan (AI)",
    "sync": true
  }'
```

For the exact column names, the project → repo mapping, the Jira Automation rule JSON, and the daily AI-run quota, see **[docs/jira-automation.md](../jira-automation.md)**.

### Board releases on the internal board (BIG-43)

Production versions live on **`/board` → Releases** (per project: VFA, BIG, …), not in Cloud Run env. Create `0.9.0` there when you start collecting work for that cut. The board starts empty — nothing is backfilled.

**Versioning** is `X.Y.Z`: `X` is a major, `Y` is the product release, `Z` is bugfix only. Several unreleased versions can exist at once. Mark one **default** if new Implement work should get it automatically; otherwise leave the ticket version empty and pick it on the card.

Each card shows its release. The ticket field is a dropdown of project versions.

**Closing a version** happens when you **Ship** it on the board (GitHub release + deploy; the board closes after that deploy is green), when you **Mark released** (close the board cut without deploying — use this if prod already has the cut), when a **successful prod deploy** runs on that semver tag (`v0.9.0` / `release_version=0.9.0`), or when a **prepare deploy** of that version finishes green on `main`. A normal deploy of `main` without a version still does **not** close a cut (VFA deploys often; that would kill the active release).

On close Bigas:

1. Creates GitHub Release `vX.Y.Z` on the mapped product repo if it is missing (`GITHUB_TOKEN` + `BIGAS_JIRA_PROJECT_REPO_MAP`).
2. Marks the board release as released.
3. Moves **open** tickets still on that exact version to the **next product minor** (`0.9.0` / `0.9.1` → `0.10.0`; after `1.0.0` → `1.1.0`). Creates that minor if needed. Done and Final approval tickets stay on the shipped version.
4. Posts the moved keys to the **DevOps** chat thread.

Deleting a release on the board (including a released one) only removes the board record. **GitHub is the source of truth** for shipped tags.

`BIGAS_PROJECT_ACTIVE_FIX_VERSION` is a fallback when the board has no default unreleased version (Jira Cloud still uses its own Fix Versions).

### Staging branch, fix versions, and hotfixes (BIG-42)

Some products (e.g. VC Field Assistant) accumulate features on **versioned staging branches** while **`main`** stays production-ready. `PROJECT_BRANCH_MAPPING=VFA:staging` is a prefix: a ticket on board release `0.2.3` opens its PR against **`staging-0.2.3`**. The first ticket on a new version creates that branch from **`main`**. `prepare deploy VFA 0.2.3` merges only `staging-0.2.3` → `main`, so later work on `0.3.0` stays off the cut. As soon as prepare starts (before the release-PR review), Bigas **soft-locks the cut for new PRs** with `pr_locked` on the board release so `lookup_board_releases` moves `pr_base` / `forbidden_pr_bases` to the next version; only review fixes for tickets already in the cut may still land. After that merge lands on `main` (or the branch is already on `main`), Bigas adds a GitHub ruleset on `staging-0.2.3` when the repository plan allows one. The board cut stays unreleased until deploy succeeds. After that deploy is green, Bigas rebases newer `staging-*` branches onto the new `main` (`rebase_release.yml`). Conflicts open a `bigas-rebase/*` PR and launch Cursor to resolve them.

| Setting | Purpose |
|---|---|
| `PROJECT_BRANCH_MAPPING=VFA:staging,GPW-PROD:develop,FYDA:master,AURA:master,DEFAULT:main` | Cursor implement + fallback PRs target `staging-{version}` for VFA, `develop` for the GPW store, and `master` for FYDA and AuraLearn. Unnamed projects use `DEFAULT` (`main`), not each repo's GitHub default |
| Board **Releases** (or Jira Fix Version) | Ticket version selects the staging branch (`staging-0.2.3`). Default unreleased version, or `BIGAS_PROJECT_ACTIVE_FIX_VERSION` as fallback |
| `hotfix` Jira/board label | Routes that issue's PR straight to `main`, skipping staging |
| `@bigas hotfix VFA-123` / `POST cherry_pick_hotfix` | Cherry-picks a merged staging PR onto `main` and opens a hotfix PR |
| `ship_project_release` | Create GitHub `vX.Y.Z` if missing and deploy that tag (cut not on prod yet) |
| `mark_project_release_released` | Close board + GitHub when prod already has the cut (after green post-check when `needs_mark_released` is set) |
| `create_release_notes` + `create_github_release: true` + `mark_released: true` | Notes/comms pack plus optional semver GitHub Release and mark released — prefer `mark_project_release_released` to close a cut without drafting notes |

Copy [`.github/workflows/cherry_pick.yml`](../../.github/workflows/cherry_pick.yml) and [`.github/workflows/rebase_release.yml`](../../.github/workflows/rebase_release.yml) into product repos that use staging. Bigas dispatches those workflows via `workflow_dispatch`. The oldest open cut still copies unversioned `staging` when that branch is ahead of `main` (one-time migration); newer versions always start from `main`.

Two more Product tools round out the flow once you're shipping regularly:

```bash
# Fix Version → release notes + blog draft + social copy (X, LinkedIn, Facebook, Instagram)
curl -X POST https://your-service-url.a.run.app/mcp/tools/create_release_notes \
  -H "Content-Type: application/json" \
  -d '{"fix_version": "1.2.0", "create_github_release": true, "mark_released": true, "project_key": "VFA"}'

# Cherry-pick one staging fix to main (after merge on staging)
curl -X POST https://your-service-url.a.run.app/mcp/tools/cherry_pick_hotfix \
  -H "Content-Type: application/json" \
  -d '{"issue_key": "VFA-123"}'
```

`progress_updates` does the same for issues moved to Done in the last N days, posting a team progress summary to Discord and — when chat is enabled — the Product Manager thread.

```bash
# Last week's git activity → X draft → Discord Approve / Decline
curl -X POST https://your-service-url.a.run.app/mcp/tools/generate_weekly_x_post \
  -H "Content-Type: application/json" \
  -d '{"days": 7}'
```

The LLM drops minor bug fixes. If there is something worth posting, Bigas stores the draft in GCS and sends a Discord link to the **marketing** channel. **Approve** publishes to the configured X accounts; **Decline** deletes the draft (you can still copy the Discord text and post by hand). GET on the link only shows a preview so Discord unfurls cannot publish.

---
