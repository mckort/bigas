# Scheduled jobs (built-in, cron, and Cloud Scheduler)

Bigas recurring jobs are declared in each module’s `module.yaml` under `schedules:` (`path`, `cron`, optional `body`). The app can fire them in-process or leave them to an external cron.

## `BIGAS_SCHEDULER` modes

| Mode | When to use | Behavior |
| --- | --- | --- |
| `internal` | Local dev, Docker Compose, self-hosted VM | Background thread POSTs to `http://127.0.0.1:$PORT…` with the same auth and handlers as external cron. Single-run file locks under `${BIGAS_DATA_DIR:-.bigas}/locks/`. |
| `external` | Cloud Run (scale to zero) | No in-process scheduler. Use Cloud Scheduler, GitHub Actions, systemd, or crontab to POST job URLs. |
| `off` | Debugging | No automatic runs. |

**Defaults:** `external` when `K_SERVICE` is set (Cloud Run); otherwise `internal`. Override with `BIGAS_SCHEDULER`.

**Timezone:** `BIGAS_SCHEDULER_TIMEZONE` (default `Europe/Stockholm`) for manifest cron when `internal`.

**Auth (all modes):** `X-Bigas-Access-Key: …` from `BIGAS_ACCESS_KEYS` or legacy `CRON_SECRET` (same as below).

List manifest schedules and next run times:

```bash
python -m bigas.scheduler list
```

Manual one-shot (loopback, needs a running server). Exits non-zero when the POST fails:

```bash
python -m bigas.scheduler run bigas-monday-okr-pulse
```

The in-process loop waits until `127.0.0.1:$PORT` accepts a connection before the first tick. A late tick still evaluates missed minutes from the last hour.

## External cron examples

Replace `BASE` and `KEY` with your public URL and access key.

**Crontab** (Monday 09:00 Stockholm — match server TZ or convert):

```cron
0 9 * * 1 curl -fsS -X POST "$BASE/mcp/tools/weekly_okr_pulse" \
  -H "X-Bigas-Access-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"propose_work":false,"post_to_discord":true}'
```

**systemd timer** (`/etc/systemd/system/bigas-okr-pulse.service`):

```ini
[Service]
Type=oneshot
ExecStart=/usr/bin/curl -fsS -X POST %BASE%/mcp/tools/weekly_okr_pulse \
  -H "X-Bigas-Access-Key: %KEY%" -H "Content-Type: application/json" \
  -d '{"propose_work":false,"post_to_discord":true}'
```

Pair with `bigas-okr-pulse.timer` (`OnCalendar=Mon *-*-* 09:00:00` and your timezone).

**GitHub Actions** (`.github/workflows/bigas-scheduled.yml`):

```yaml
on:
  schedule:
    - cron: '0 8 * * 1'  # UTC; adjust for Europe/Stockholm
jobs:
  okr-pulse:
    runs-on: ubuntu-latest
    steps:
      - run: |
          curl -fsS -X POST "${{ secrets.BIGAS_URL }}/mcp/tools/weekly_okr_pulse" \
            -H "X-Bigas-Access-Key: ${{ secrets.BIGAS_ACCESS_KEY }}" \
            -H "Content-Type: application/json" \
            -d '{"propose_work":false,"post_to_discord":true}'
```

## Cloud Scheduler (production on GCP)

On Cloud Run, keep `BIGAS_SCHEDULER=external` (default) and use [Google Cloud Scheduler](https://console.cloud.google.com/cloudscheduler) to POST HTTP jobs. This section is the **canonical reference for goal- and OKR-related Cloud Scheduler jobs**. Marketing, email, and other schedulers are listed in the [README](../README.md#automating-reports-with-cloud-scheduler).

**Timezone:** `Europe/Stockholm` for all jobs below (Monday 09:00 Stockholm ≈ 08:00 UTC in winter — that is when the mechanical pulse is sent, not a monthly research run).

Apply or reconcile jobs with:

```bash
BIGAS_SERVICE_URL=https://YOUR-SERVICE.a.run.app \
BIGAS_ACCESS_KEY=your_key \
./scripts/setup_okr_schedulers.sh --apply
```

Dry-run prints `gcloud` without executing.

## Terminology

| Concept | What it is | Scheduler |
| --- | --- | --- |
| **Objective (OKR)** | Quarterly aim on `/objectives` with Key Results | `weekly_okr_*`, `monthly_okr_*` |
| **Epic (goal engine)** | Delivery container on `/board` (not an Objective) | `bigas-evaluate-goals` |
| **OKR goal-loop eval** | LLM benchmark pack (`eval/okr-goal-loop.pack.yaml`) | `bigas-eval-okr-goal-loop` — does **not** open board cards |

OKR **research** and **plan** on first entry to AI columns still run when a human drags an Objective. The monthly/weekly jobs below repeat those phases on a schedule without flooding the board.

## Canonical job table

| Job name | Cadence | Schedule (cron + TZ) | Method and path | Typical body | Purpose |
| --- | --- | --- | --- | --- | --- |
| `bigas-monday-okr-pulse` | Weekly | `0 9 * * 1` Europe/Stockholm | `POST /mcp/tools/weekly_okr_pulse` | `{"propose_work": false, "post_to_discord": true}` | Mechanical scoreboard only; **no new cards** |
| `bigas-monday-okr-plan` | Weekly | `15 9 * * 1` Europe/Stockholm | `POST /mcp/tools/weekly_okr_plan` | `{"card_cap": 3, "project_keys": ["GPWW"]}` | In-progress loop; opens To Do up to cap |
| `bigas-monthly-okr-impact-review` | Monthly | `0 9 1 * *` Europe/Stockholm | `POST /mcp/tools/monthly_okr_impact_review` | `{"project_keys": ["GPWW"]}` | Impact verdicts on Done OKR cards (`BIGAS_OKR_IMPACT_REVIEW_DAYS`, default 21) |
| `bigas-monthly-okr-research` | Monthly | `15 9 1 * *` Europe/Stockholm | `POST /mcp/tools/monthly_okr_research` | `{"project_keys": ["GPWW"]}` | Re-research Objectives still in **Research and describe (AI)** |
| `bigas-evaluate-goals` | Weekly (Epics) | `0 23 * * 0` Europe/Stockholm | `POST /api/agents/evaluate-goals` | `{"timeframe_days": 7}` | Proactive Goal Engine on **Epics**, not Objectives |
| `bigas-eval-okr-goal-loop` | Monthly (eval) | `0 16 1 * *` Europe/Stockholm | `POST /tasks/eval/okr-goal-loop` | `{"every_n_weeks": 1}` | Model eval only; not production OKR automation |

### Card cap

- Scheduler bodies pass `card_cap` (default **3**, overridable with `BIGAS_OKR_WEEKLY_CARD_CAP`).
- The cap is **across all in-progress Objectives** in one `weekly_okr_plan` run.
- Omit `project_keys` to include every board; set `["GPWW", "VFA", …]` to scope a job per portfolio project.

### Misconfigurations to remove

If GPWW OKR cards appear **every Monday at 08:00 UTC** but monthly research was intended:

1. Ensure **one** weekly card-creation job exists: `bigas-monday-okr-plan` (not a second pulse with `propose_work: true`).
2. Delete or retarget any weekly job that calls `monthly_okr_research`, `monthly_okr_impact_review`, or reuses the old combined pulse+plan body without `propose_work: false`.
3. Move LLM eval off Mondays: `bigas-eval-okr-goal-loop` must use `0 16 1 * *`, not `0 7 * * 1`.

## Cockpit heartbeats

The cockpit **Heartbeats** panel lists every job in `bigas/heartbeats.py` (code-defined registry, not GCP discovery). Each run records `last_run_at`, `last_status` (`success`, `failed`, or `skipped`), and optional `last_error` in the `heartbeats` Firestore collection (memory fallback locally).

- **Next run** is computed from the cron expression and `Europe/Stockholm` when you open the panel.
- **Soft disable:** turn a job off in the cockpit toggle. The HTTP handler returns `{"skipped":"disabled"}` and records `skipped`; the Cloud Scheduler job in GCP is unchanged. Any signed-in user can read the list. When `CHAT_ADMIN_EMAILS` is set, only those admins can turn a job on or off.
- **Day fields:** when a cron expression restricts both day-of-month and day-of-week (neither is `*`), the next run matches if either field matches, the same rule Cloud Scheduler uses. A `*` in either field still requires the other field.
- **Needs you:** when an enabled job has run at least once and misses more than **2×** its interval, the cockpit shows an informational heartbeat warning until the next successful run.

Outside agents that poll the gateway appear here when you set `heartbeat_interval_sec` and an optional `role` on the agent (cockpit → Outside agents → open agent).

## Related code

| Path | Role |
| --- | --- |
| `bigas/heartbeats.py` | Job registry, cron helpers, scheduler decorator |
| `bigas/heartbeats_store.py` | Last-run state and enable toggle |
| `bigas/okr/pulse.py` | Mechanical Monday scoreboard |
| `bigas/okr/scheduled.py` | Batch runners for scheduler HTTP targets |
| `bigas/okr/engine.py` | In-progress loop, `card_cap`, research/plan on drag |
| `scripts/setup_okr_schedulers.sh` | Idempotent `gcloud scheduler jobs create http` / `update http` |
| `bigas/scheduler/` | In-process scheduler (`BIGAS_SCHEDULER=internal`) |
| `bigas/modules/*/module.yaml` | `schedules:` declarations consumed by internal and external cron |

## Epic goal engine (not OKR)

See README [Proactive Goal Engine](../README.md#proactive-goal-engine-cloud-scheduler). `evaluate-goals` never runs the Objective pipeline; confusing it with OKR automation is a common cause of extra weekly Tasks on Epics.
