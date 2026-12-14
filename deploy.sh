#!/usr/bin/env bash
set -euo pipefail

echo "🚀 Deploying to Google Cloud Run..."

# Load local .env if present
if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

GOOGLE_PROJECT_ID="${GOOGLE_PROJECT_ID:-bigas-503008}"
REGION="${REGION:-europe-north1}"
SERVICE_NAME="${SERVICE_NAME:-mcp-marketing}"
DOCKER_REPO="${DOCKER_REPO:-bigas-repo}"
IMAGE_NAME="${IMAGE_NAME:-${REGION}-docker.pkg.dev/${GOOGLE_PROJECT_ID}/${DOCKER_REPO}/bigas}"
IMAGE_TAG="${IMAGE_TAG:-${GITHUB_SHA:-latest}}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Portfolio config handling
if [[ -f "bigas.portfolio.yaml" ]]; then
  echo "📋 Uploading bigas.portfolio.yaml to Secret Manager..."
  gcloud secrets create BIGAS_PORTFOLIO_CONFIG --project="$GOOGLE_PROJECT_ID" --replication-policy="automatic" 2>/dev/null || true
  gcloud secrets versions add BIGAS_PORTFOLIO_CONFIG --project="$GOOGLE_PROJECT_ID" --data-file="bigas.portfolio.yaml" 2>/dev/null || true
elif ! gcloud secrets describe BIGAS_PORTFOLIO_CONFIG --project="$GOOGLE_PROJECT_ID" &>/dev/null; then
  echo "WARNING: Neither bigas.portfolio.yaml nor BIGAS_PORTFOLIO_CONFIG secret found. Portfolio will be empty and non-BIG projects will not resolve."
fi

# Load deploy variables from scripts/deploy_vars.sh if available
if [[ -f "$SCRIPT_DIR/scripts/deploy_vars.sh" ]]; then
  # shellcheck source=scripts/deploy_vars.sh
  source "$SCRIPT_DIR/scripts/deploy_vars.sh"
fi

# Determine candidate secrets list
SECRETS_LIST=()
if [[ -n "${DEPLOY_SECRETS+x}" ]]; then
  SECRETS_LIST=("${DEPLOY_SECRETS[@]}")
elif [[ -n "${SECRETS+x}" ]]; then
  SECRETS_LIST=("${SECRETS[@]}")
elif [[ -n "${SECRET_VARS+x}" ]]; then
  SECRETS_LIST=("${SECRET_VARS[@]}")
fi

if [[ ${#SECRETS_LIST[@]} -eq 0 ]]; then
  SECRETS_LIST=(
    "BIGAS_ACCESS_KEYS"
    "BIGAS_DEPLOY_REPO_MAP"
    "BIGAS_DEPLOY_WORKFLOW_MAP"
    "DISCORD_WEBHOOK_URL_MARKETING"
    "DISCORD_WEBHOOK_URL_PRODUCT"
    "GA4_PROPERTY_ID"
    "GEMINI_API_KEY"
    "GOOGLE_ADS_CUSTOMER_ID"
    "GOOGLE_ADS_DEVELOPER_TOKEN"
    "JIRA_API_TOKEN"
    "JIRA_BASE_URL"
    "JIRA_EMAIL"
    "JIRA_PROJECT_KEY"
    "LLM_MODEL"
    "OPENAI_API_KEY"
    "STORAGE_BUCKET_NAME"
    "GITHUB_TOKEN"
    "CURSOR_API_KEY"
    "GITHUB_WEBHOOK_SECRET"
    "ANTHROPIC_API_KEY"
  )
fi

# Also check BIGAS_PORTFOLIO_CONFIG if not in list
HAS_PORTFOLIO=false
for s in "${SECRETS_LIST[@]}"; do
  if [[ "$s" == "BIGAS_PORTFOLIO_CONFIG" ]]; then
    HAS_PORTFOLIO=true
    break
  fi
done
if [[ "$HAS_PORTFOLIO" == false ]]; then
  SECRETS_LIST+=("BIGAS_PORTFOLIO_CONFIG")
fi

# Verify which secrets actually exist and have an enabled latest version
SECRETS_TO_SET=()
for sec in "${SECRETS_LIST[@]}"; do
  STATE=$(gcloud secrets versions describe latest --secret="$sec" --project="$GOOGLE_PROJECT_ID" --format="value(state)" 2>/dev/null || true)
  if [[ "$STATE" == "ENABLED" ]]; then
    SECRETS_TO_SET+=("$sec=$sec:latest")
  fi
done

# If service exists, remove plain env vars that conflict with secrets to mount
if gcloud run services describe "$SERVICE_NAME" --project="$GOOGLE_PROJECT_ID" --region="$REGION" &>/dev/null; then
  CURRENT_ENV_VARS=$(gcloud run services describe "$SERVICE_NAME" --project="$GOOGLE_PROJECT_ID" --region="$REGION" --format="value(spec.template.spec.containers[0].env.name)" 2>/dev/null || true)
  VARS_TO_REMOVE=()
  for sec in "${SECRETS_TO_SET[@]}"; do
    sec_name="${sec%%=*}"
    if echo "$CURRENT_ENV_VARS" | tr ' ' '\n' | grep -qx "$sec_name"; then
      VARS_TO_REMOVE+=("$sec_name")
    fi
  done
  if [[ ${#VARS_TO_REMOVE[@]} -gt 0 ]]; then
    REMOVE_LIST=$(IFS=,; echo "${VARS_TO_REMOVE[*]}")
    echo "🔐 Removing legacy plain env secrets from ${SERVICE_NAME}: ${REMOVE_LIST}"
    gcloud run services update "$SERVICE_NAME" \
      --project="$GOOGLE_PROJECT_ID" \
      --region="$REGION" \
      --remove-env-vars="$REMOVE_LIST" \
      --no-traffic \
      --quiet
  fi
fi

# Build deployment flags
DEPLOY_FLAGS=(
  --image="${IMAGE_NAME}:${IMAGE_TAG}"
  --project="$GOOGLE_PROJECT_ID"
  --region="$REGION"
  --platform=managed
  --allow-unauthenticated
)

# Plain env vars
ENV_VARS_LIST=()
if [[ -n "${DEPLOY_ENV_VARS+x}" ]]; then
  ENV_VARS_LIST=("${DEPLOY_ENV_VARS[@]}")
elif [[ -n "${ENV_VARS+x}" ]]; then
  ENV_VARS_LIST=("${ENV_VARS[@]}")
fi

ENV_VARS_TO_SET=()
for var in "${ENV_VARS_LIST[@]}"; do
  if [[ -n "${!var:-}" ]]; then
    ENV_VARS_TO_SET+=("$var=${!var}")
  fi
done
if [[ ${#ENV_VARS_TO_SET[@]} -gt 0 ]]; then
  ENV_CSV=$(IFS=,; echo "${ENV_VARS_TO_SET[*]}")
  DEPLOY_FLAGS+=(--update-env-vars="$ENV_CSV")
fi

if [[ ${#SECRETS_TO_SET[@]} -gt 0 ]]; then
  echo "🔐 Mounting ${#SECRETS_TO_SET[@]} secrets via --set-secrets"
  SECRETS_CSV=$(IFS=,; echo "${SECRETS_TO_SET[*]}")
  DEPLOY_FLAGS+=(--set-secrets="$SECRETS_CSV")
fi

gcloud run deploy "$SERVICE_NAME" "${DEPLOY_FLAGS[@]}"
