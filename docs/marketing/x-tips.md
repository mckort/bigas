# AI Team Tips (X queue catalog)

Ten standalone posts for `@bigasmyaiteam`, seeded from `data/social_post_catalogs/ai-team-tips.json`. Manage scheduling in the app at `/social-posts` (linked from the cockpit week summary).

## Cadence (default)

- One post per **weekday** at **14:00 UTC** until the series is exhausted.
- Override per project in **Social posts** → schedule settings.

## Posts

| ID | Pillar | Chars | Hashtags |
| --- | --- | ---: | --- |
| tip-01 | AI Agents & Workflows | ≤280 | #AIagents #BuildInPublic |
| tip-02 | AI Agents & Workflows | ≤280 | #SoftwareEngineering #OpenSource |
| tip-03 | AI Agents & Workflows | ≤280 | #AI #MCP |
| tip-04 | AI Agents & Workflows | ≤280 | #Productivity #Developers |
| tip-05 | MCP | ≤280 | #MCP #AIagents |
| tip-06 | MCP | ≤280 | #Testing #DevOps |
| tip-07 | MCP | ≤280 | #AppSec #AI |
| tip-08 | Bigas & solo founder HQ | ≤280 | #Startup #OKR |
| tip-09 | Bigas & solo founder HQ | ≤280 | #FinOps #AI |
| tip-10 | Bigas & solo founder HQ | ≤280 | #OpenSource #SoloFounder |

## JSON schema (catalog files)

Each catalog under `data/social_post_catalogs/*.json`:

- `series`, `title`, `project_key`, `channel` (`x`), `account` (handle without `@`)
- `cadence`: `weekdays_only`, `post_hour_utc`, optional `minutes_between_posts`
- `posts[]`: `id`, `pillar`, `text`, `tags[]`

Runtime queue rows add `scheduled_at`, `status`, and X post ids after publish.

## Ops

- **Seed:** `POST /api/social-posts/seed` with body `{ "series": "ai-team-tips" }` (idempotent).
- **Publish due:** Cloud Scheduler calls `POST /mcp/tools/post_scheduled_social` (same access key as other cron jobs). Only rows with a valid `scheduled_at` at or before now are sent. Each row is marked `publishing` before the X call so a retry does not post it twice.