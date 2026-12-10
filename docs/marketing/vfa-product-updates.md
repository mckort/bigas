# VFA product updates (X queue catalog)

One post per shipped feature for `@vcfieldassistan`, seeded from `data/social_post_catalogs/vfa-product-updates.json`. Manage scheduling in the app at `/social-posts`.

Editorial rewrite rules: [x-tips-rewrite-prompt.md](./x-tips-rewrite-prompt.md) → **Product updates** (canonical style: lead with surface + feature, plain body, URL).

## Cadence (default)

- One post per **weekday** at **14:00 UTC** until the series is exhausted.
- Override per project in **Social posts** → schedule settings.

## Posts

| ID | Feature |
| --- | --- |
| kq-01 | Key questions |
| adt-01 | AI deal thoughts |
| pos-01 | Positioning |

## Ops

- **Seed:** `POST /api/social-posts/seed` with `{ "series": "vfa-product-updates" }` (or **Load VFA product updates** on `/social-posts`), or MCP `seed_social_posts`.
- **Refresh copy after catalog edits:** seed with `force: true`, or edit rows in `/social-posts` / MCP `update_social_post`.
- **Inspect / cancel leftovers:** MCP `list_social_posts` (`project_key=VFA`) then `update_social_post` with `status=cancelled` or `paused`. Force seed does not delete old catalog ids.
