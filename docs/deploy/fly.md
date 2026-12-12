# Deploy to Fly.io

Run Bigas on [Fly.io](https://fly.io) with **one machine**, a **persistent volume** for SQLite, and Fly's built-in HTTPS.

| Setting | Value |
| --- | --- |
| `BIGAS_STORAGE` | `sqlite` |
| `BIGAS_DATA_DIR` | `/app/data` |
| `BIGAS_SCHEDULER` | `internal` |

**Scale to one machine.** SQLite cannot be mounted on multiple Fly Machines at once. Keep `min_machines_running = 1` and do not scale out horizontally.

---

## Prerequisites

- [Fly CLI](https://fly.io/docs/hands-on/install-flyctl/) installed
- `fly auth login`
- Fly account with a payment method (volumes require billing)

---

## 1. Create the app

```bash
git clone https://github.com/mckort/bigas.git
cd bigas
cp fly.toml.example fly.toml
```

Edit `fly.toml`:

- `app = "your-unique-app-name"`
- `primary_region` — choose a [Fly region](https://fly.io/docs/reference/regions/) near you

Create the app (if it does not exist):

```bash
fly apps create your-unique-app-name
```

---

## 2. Volume for SQLite

Create a volume in the **same region** as `primary_region`:

```bash
fly volumes create bigas_data --region arn --size 1
```

The name `bigas_data` must match `[mounts] source` in `fly.toml`.

---

## 3. Secrets and environment

Set production secrets (never commit these):

```bash
fly secrets set \
  GEMINI_API_KEY="..." \
  BIGAS_ACCESS_KEYS="..." \
  BIGAS_SESSION_SECRET="..." \
  CHAT_ADMIN_EMAILS="you@example.com"
```

Non-secret env vars are in `fly.toml` under `[env]` (`BIGAS_DATA_DIR`, `BIGAS_STORAGE`, `BIGAS_SCHEDULER`).

Also set via secrets or `fly.toml` as needed:

- `BIGAS_ACCESS_MODE=restricted`
- `CHAT_ENABLED=true`
- `CHAT_AUTH_MODE=local`
- `SERVER_URL=https://your-unique-app-name.fly.dev` (update after first deploy or custom domain)

See [Environment variables](../../README.md#environment-variables).

---

## 4. Deploy

```bash
fly deploy
```

Fly builds the Dockerfile, attaches the volume at `/app/data`, and routes HTTPS to port 8080.

Health check: `GET /health` (configured in `fly.toml.example`).

---

## 5. Owner password and custom domain

```bash
fly ssh console -C "python -m bigas auth set-password you@example.com"
```

**Custom domain:**

```bash
fly certs add bigas.example.com
```

Add the DNS records Fly shows, then set `SERVER_URL=https://bigas.example.com` (redeploy or `fly secrets set SERVER_URL=...`).

---

## 6. Backups

Copy the volume or run a backup over SSH:

```bash
fly ssh console
python -c "
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
src = sqlite3.connect('/app/data/bigas.db')
p = Path('/app/data') / f\"backup-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.db\"
dst = sqlite3.connect(p)
src.backup(dst)
dst.close(); src.close()
"
```

Download with `fly sftp` or snapshot the volume per [Fly volume docs](https://fly.io/docs/volumes/).

---

## Reference config

[`fly.toml.example`](../../fly.toml.example) in the repo root is the canonical template (`[mounts]`, `min_machines_running = 1`, health check on `/health`).

Optional: [LiteFS](https://fly.io/docs/litefs/) for multi-region read replicas is out of scope for this guide; a single volume and one machine is the supported SQLite layout.

---

## Other deployment targets

- [Docker server](docker-server.md) — VPS + Caddy
- [Google Cloud Run](cloud-run.md) — Firestore, external scheduler