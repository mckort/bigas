#!/usr/bin/env bash
# Safe SQLite backup for Bigas (WAL-safe). Run on the host or from cron.
# Usage:
#   ./scripts/backup-sqlite.sh
#   COMPOSE_FILE=docker-compose.prod.yml ./scripts/backup-sqlite.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
BACKUP_DIR="${BACKUP_DIR:-$ROOT/backups}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"

mkdir -p "$BACKUP_DIR"

if docker compose -f "$ROOT/$COMPOSE_FILE" ps --status running bigas 2>/dev/null | grep -q bigas; then
  docker compose -f "$ROOT/$COMPOSE_FILE" exec -T bigas python -c "
import sqlite3
from pathlib import Path
src_path = Path('/app/data/bigas.db')
if not src_path.is_file():
    raise SystemExit('bigas.db not found at /app/data/bigas.db')
backup = Path('/app/data') / 'backup-${STAMP}.db'
src = sqlite3.connect(str(src_path))
dst = sqlite3.connect(str(backup))
src.backup(dst)
dst.close()
src.close()
print(backup)
"
  docker compose -f "$ROOT/$COMPOSE_FILE" cp "bigas:/app/data/backup-${STAMP}.db" "$BACKUP_DIR/"
  docker compose -f "$ROOT/$COMPOSE_FILE" exec -T bigas rm -f "/app/data/backup-${STAMP}.db"
  echo "Wrote $BACKUP_DIR/backup-${STAMP}.db"
else
  DATA_DIR="${BIGAS_DATA_DIR:-$ROOT/data}"
  DB="$DATA_DIR/bigas.db"
  if [ ! -f "$DB" ]; then
    echo "No running bigas container and no $DB" >&2
    exit 1
  fi
  python3 -c "
import sqlite3
from pathlib import Path
src_path = Path('${DB}')
backup = Path('${BACKUP_DIR}/backup-${STAMP}.db')
src = sqlite3.connect(str(src_path))
dst = sqlite3.connect(str(backup))
src.backup(dst)
dst.close()
src.close()
print(backup)
"
fi