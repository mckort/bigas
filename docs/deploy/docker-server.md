# Deploy on a Docker server (VPS)

Run Bigas on any Linux VPS (Hetzner, DigitalOcean, Linode, etc.) with **Docker Compose**, **SQLite** on a persistent volume, **Caddy** for automatic HTTPS, and **local password auth** (no Firebase required).

| Setting | Recommended value |
| --- | --- |
| `BIGAS_STORAGE` | `sqlite` (default) |
| `BIGAS_DATA_DIR` | `/app/data` (set in `docker-compose.prod.yml`) |
| `BIGAS_SCHEDULER` | `internal` (manifest cron in-process) |
| `CHAT_AUTH_MODE` | `local` |

SQLite cannot be shared across multiple app containers. Run **one** Bigas container per database file.

---

## Prerequisites

- Ubuntu or Debian (or similar) with root/sudo
- [Docker Engine](https://docs.docker.com/engine/install/) and [Docker Compose v2](https://docs.docker.com/compose/install/)
- A domain name with **A** and/or **AAAA** records pointing at the server's public IP

---

## 1. Install and clone

```bash
sudo apt-get update && sudo apt-get install -y git
git clone https://github.com/mckort/bigas.git
cd bigas
```

---

## 2. Configure `.env`

```bash
cp env.example .env
chmod 600 .env
```

Set at least:

```bash
BIGAS_DOMAIN=bigas.example.com
SERVER_URL=https://bigas.example.com

GEMINI_API_KEY=...                    # or OPENAI_API_KEY

BIGAS_ACCESS_MODE=restricted
BIGAS_ACCESS_KEYS=...                 # generate: python -c "import secrets; print(secrets.token_urlsafe(32))"

CHAT_ENABLED=true
CHAT_AUTH_MODE=local
CHAT_ADMIN_EMAILS=you@example.com
BIGAS_SESSION_SECRET=...              # same generation as above

BIGAS_STORAGE=sqlite
BIGAS_DATA_DIR=/app/data
BIGAS_SCHEDULER=internal
```

`docker-compose.prod.yml` sets `BIGAS_DATA_DIR`, `BIGAS_STORAGE`, and `BIGAS_SCHEDULER` on the container; matching values in `.env` keeps `python scripts/bigas_doctor.py` consistent when run on the host.

Optional: GA4, GitHub, Discord, Jira — see [Environment variables](../../README.md#environment-variables).

---

## 3. Start the stack

```bash
docker compose -f docker-compose.prod.yml up -d --build
```

Caddy obtains a Let's Encrypt certificate for `BIGAS_DOMAIN` and proxies HTTPS to Bigas on port 8080 inside the network.

Open `https://your-domain/` and sign in after you set an owner password (next step).

---

## 4. Bootstrap the owner password

```bash
docker compose -f docker-compose.prod.yml exec bigas \
  python -m bigas auth set-password you@example.com
```

Enter a strong password when prompted. Sign in at `/login`.

---

## 5. SQLite backups

Data lives in the Docker volume `bigas_data` (database: `bigas.db`, attachments under `files/`, scheduler locks under `locks/`).

SQLite often runs in **WAL mode**. Do not copy `bigas.db` with plain `cp` while the app is writing; use SQLite's online backup API.

**Helper script** (from the repo root, stack running):

```bash
./scripts/backup-sqlite.sh
```

Backups land in `./backups/`. Override with `BACKUP_DIR=/var/backups/bigas`.

**Manual backup inside the container:**

```bash
docker compose -f docker-compose.prod.yml exec bigas python -c "
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
src = sqlite3.connect('/app/data/bigas.db')
path = Path('/app/data') / f\"backup-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.db\"
dst = sqlite3.connect(path)
src.backup(dst)
dst.close(); src.close()
print(path)
"
```

Also archive `files/` (attachments). Example **cron** on the host (daily at 03:00 UTC):

```cron
0 3 * * * cd /opt/bigas && ./scripts/backup-sqlite.sh >> /var/log/bigas-backup.log 2>&1
```

Test restores on a copy before you rely on backups.

---

## 6. Updates

```bash
cd bigas
git pull
docker compose -f docker-compose.prod.yml up -d --build
```

---

## Files in this repo

| File | Purpose |
| --- | --- |
| [`docker-compose.prod.yml`](../../docker-compose.prod.yml) | Bigas + Caddy, named volume `bigas_data` |
| [`Caddyfile`](../../Caddyfile) | Reverse proxy `{$BIGAS_DOMAIN}` → `bigas:8080` |
| [`scripts/backup-sqlite.sh`](../../scripts/backup-sqlite.sh) | WAL-safe backup script |

For local development without Caddy, use [`docker-compose.yml`](../../docker-compose.yml) (`CHAT_AUTH_MODE=dev`).

---

## Other deployment targets

- [Google Cloud Run](cloud-run.md) — Firestore + GCS, not SQLite
- [Fly.io](fly.md) — managed platform with a single volume