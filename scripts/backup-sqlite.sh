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

# COMPOSE_FILE may be relative to the repo or an absolute path.
case "$COMPOSE_FILE" in
  /*) COMPOSE_PATH="$COMPOSE_FILE" ;;
  *) COMPOSE_PATH="$ROOT/$COMPOSE_FILE" ;;
esac

mkdir -p "$BACKUP_DIR"

if docker compose -f "$COMPOSE_PATH" ps --status running bigas 2>/dev/null | grep -q bigas; then
  docker compose -f "$COMPOSE_PATH" exec -T bigas python -c "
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
  cp_status=0
  docker compose -f "$COMPOSE_PATH" cp "bigas:/app/data/backup-${STAMP}.db" "$BACKUP_DIR/" || cp_status=$?
  rm_status=0
  docker compose -f "$COMPOSE_PATH" exec -T bigas rm -f "/app/data/backup-${STAMP}.db" || rm_status=$?
  if [ "$cp_status" -ne 0 ]; then
    exit "$cp_status"
  fi
  if [ "$rm_status" -ne 0 ]; then
    exit "$rm_status"
  fi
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
import sys
from pathlib import Path
src_path = Path(sys.argv[1])
backup = Path(sys.argv[2])
src = sqlite3.connect(str(src_path))
dst = sqlite3.connect(str(backup))
src.backup(dst)
dst.close()
src.close()
print(backup)
" "$DB" "$BACKUP_DIR/backup-${STAMP}.db"
fi