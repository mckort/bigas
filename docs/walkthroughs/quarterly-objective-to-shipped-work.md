## Walkthrough: from quarterly Objective to shipped work

This is the flow that makes Bigas a **goal-oriented engine**: you name what winning the quarter looks like, Key Results hold the numbers, and humans and AI agents work the same board until those numbers move.

![Objectives scoreboard with Key Results, expected pace, and this-week / watch lists](../../assets/images/objectives.png)

**Objective** is its own issue type. **Epic stays Epic** — a delivery container, not a stand-in for the quarter's aim. Jira import keeps that split: Epic → Epic, Objective → Objective.

1. Open `/objectives` (or the project board) and write the Objective in plain language.
2. Drag it to **Research and describe (AI)**. Bigas loads that board's brand. A short tool loop looks up evidence (GA4, website, repo, open work) and proposes 2–4 Key Results as measurable from→to improvements. No canned metric kit. Numbers that are not in the evidence are marked unmeasured. The card moves to **Description approval (manual)**.
3. After you approve, drag to **Design and plan (AI)**. The same loop reads live status, updates KR `current` values, and opens concrete work items toward each KR — not a ticket named after the KR, and not a “wire weekly snapshot” card. Planning stops proposing new cards when linked open work hits `BIGAS_OKR_MAX_OPEN_CARDS` (default 5) and asks you to finish existing work first. The Objective moves to **Design approval (manual)**.
4. **Open on board** filters the board to that Objective; **Show on board** filters to one KR. You still drag cards. AI columns still research, plan, and implement — they do not auto-start because a KR is off track.
5. Monday's `weekly_okr_pulse` restates the mechanical scoreboard (including stale open cards past `BIGAS_OKR_STALE_CARD_DAYS`, with advisory comments on those tickets), then runs the tool loop on every Objective still in **In Progress (AI)**. It refreshes Key Result `current` values from GA4 plus optional **store** (GPW projects only), **Stripe**, and **Accounted** evidence (see `GPW_STORE_*`, `STRIPE_API_KEY`, `ACCOUNTED_*` in `env.example`), reasons **1–3 next steps per at-risk KR** (via the OKR plan model), and may open **To Do** cards for AI-doable gaps. Human gates are referenced by ticket key instead of cloning. It skips work that is already Done (including near-duplicate titles) or already live in site/repo evidence. It never auto-starts cards and never moves an Objective to Final approval or Done until every Key Result has reached its target. You can still edit `current` by hand. The dashboard shows overview graphs for objective mean progress vs expected pace and key-result health, then on track / at risk / off track against expected pace. Every Chief, Product, and Marketing chat session is primed with that scoreboard (stale currents, unlinked Done, pending manual gates).

Humans decide. Agents execute the work you put in front of them. The Objective is the shared scoreboard.

6. When a KR-linked task reaches **Done**, set `okr_metric` (or link `parent_kr_id` so the KR metric is used) and optional `predicted_effect`. After `BIGAS_OKR_IMPACT_REVIEW_DAYS` (default 21), the monthly job or `POST /api/okr/impact-review/run` compares GA4 before/after the done date and posts **keep/kill/unclear** on the card. Learnings persist on the Objective and on **`/learnings`** (cross-project); research and plan read them first. Missing metrics → **unclear**, never invented.

---
