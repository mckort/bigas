#!/usr/bin/env bash
# Idempotent Cloud Scheduler jobs for Objectives / OKRs (BIG-228).
#
#   ./scripts/setup_okr_schedulers.sh              # dry-run
#   ./scripts/setup_okr_schedulers.sh --apply    # create or update jobs
#
# Requires: gcloud, BIGAS_SERVICE_URL, BIGAS_ACCESS_KEY (env or .env).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

APPLY=0
if [ "${1:-}" = "--apply" ]; then
  APPLY=1
elif [ -n "${1:-}" ]; then
  echo "Usage: $0 [--apply]" >&2
  exit 1
fi

ENV_FILE="${ENV_FILE:-$REPO_ROOT/.env}"
if [ -f "$ENV_FILE" ]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

LOCATION="${BIGAS_SCHEDULER_LOCATION:-europe-west1}"
TIME_ZONE="${BIGAS_SCHEDULER_TIME_ZONE:-Europe/Stockholm}"
SERVICE_URL="${BIGAS_SERVICE_URL:-${BIGAS_PUBLIC_URL:-}}"
ACCESS_KEY="${BIGAS_ACCESS_KEY:-}"
PROJECT_KEYS_JSON="${BIGAS_OKR_SCHEDULER_PROJECT_KEYS:-[\"GPWW\"]}"
CARD_CAP="${BIGAS_OKR_WEEKLY_CARD_CAP:-3}"

if [ -z "$SERVICE_URL" ]; then
  echo "❌ Set BIGAS_SERVICE_URL (Cloud Run https URL)" >&2
  exit 1
fi
if [ -z "$ACCESS_KEY" ]; then
  echo "❌ Set BIGAS_ACCESS_KEY for scheduler HTTP headers" >&2
  exit 1
fi

SERVICE_URL="${SERVICE_URL%/}"

run_gcloud() {
  if [ "$APPLY" -eq 1 ]; then
    "$@"
  else
    printf 'dry-run: '
    printf '%q ' "$@"
    printf '\n'
  fi
}

upsert_http_job() {
  local name="$1"
  local schedule="$2"
  local uri="$3"
  local body="$4"
  local deadline="${5:-900s}"

  if [ "$APPLY" -eq 1 ] && gcloud scheduler jobs describe "$name" --location="$LOCATION" >/dev/null 2>&1; then
    run_gcloud gcloud scheduler jobs update http "$name" \
      --location="$LOCATION" \
      --schedule="$schedule" \
      --time-zone="$TIME_ZONE" \
      --uri="$uri" \
      --http-method=POST \
      --headers="Content-Type=application/json,X-Bigas-Access-Key=${ACCESS_KEY}" \
      --message-body="$body" \
      --attempt-deadline="$deadline"
  else
    run_gcloud gcloud scheduler jobs create http "$name" \
      --location="$LOCATION" \
      --schedule="$schedule" \
      --time-zone="$TIME_ZONE" \
      --uri="$uri" \
      --http-method=POST \
      --headers="Content-Type=application/json,X-Bigas-Access-Key=${ACCESS_KEY}" \
      --message-body="$body" \
      --attempt-deadline="$deadline"
  fi
}

PULSE_BODY='{"propose_work":false,"post_to_discord":true,"post_to_chat":true}'
PLAN_BODY=$(printf '{"card_cap":%s,"project_keys":%s,"post_to_discord":true,"post_to_chat":true}' "$CARD_CAP" "$PROJECT_KEYS_JSON")
IMPACT_BODY=$(printf '{"project_keys":%s,"post_to_discord":true,"post_to_chat":true}' "$PROJECT_KEYS_JSON")
RESEARCH_BODY=$(printf '{"project_keys":%s}' "$PROJECT_KEYS_JSON")
GOALS_BODY='{"timeframe_days":7}'
EVAL_OKR_BODY='{"every_n_weeks":1}'

upsert_http_job "bigas-monday-okr-pulse" "0 9 * * 1" \
  "${SERVICE_URL}/mcp/tools/weekly_okr_pulse" "$PULSE_BODY" "300s"

upsert_http_job "bigas-monday-okr-plan" "15 9 * * 1" \
  "${SERVICE_URL}/mcp/tools/weekly_okr_plan" "$PLAN_BODY" "900s"

upsert_http_job "bigas-monthly-okr-impact-review" "0 9 1 * *" \
  "${SERVICE_URL}/mcp/tools/monthly_okr_impact_review" "$IMPACT_BODY" "900s"

upsert_http_job "bigas-monthly-okr-research" "15 9 1 * *" \
  "${SERVICE_URL}/mcp/tools/monthly_okr_research" "$RESEARCH_BODY" "900s"

upsert_http_job "bigas-evaluate-goals" "0 23 * * 0" \
  "${SERVICE_URL}/api/agents/evaluate-goals" "$GOALS_BODY" "900s"

upsert_http_job "bigas-eval-okr-goal-loop" "0 16 1 * *" \
  "${SERVICE_URL}/tasks/eval/okr-goal-loop" "$EVAL_OKR_BODY" "1800s"

if [ "$APPLY" -eq 0 ]; then
  echo ""
  echo "Re-run with --apply to create/update jobs in ${LOCATION}."
fi
