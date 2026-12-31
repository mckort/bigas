#!/usr/bin/env bash
set -eo pipefail

# Deploy Bigas to Google Cloud Run
#
# Prerequisites:
# - gcloud CLI installed and authenticated
# - Docker installed (if building locally)
# - Required GCP permissions (Cloud Run Admin, Artifact Registry Admin, Service Account User)

# Load environment variables from .env if present
if [ -f .env ]; then
    echo "Loading environment variables from .env..."
    # Sanitize .env before sourcing: remove leading semicolons and quote unquoted values with semicolons
    sed -i -E 's/^([[:space:]]*(export[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*=);/\1/' .env 2>/dev/null || true
    sed -i -E 's/^([[:space:]]*(export[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*)=([^"'\''[:space:]].*;.*)$/\1="\3"/' .env 2>/dev/null || true
    # Export all variables from .env
    set -a
    # shellcheck disable=SC1091
    source .env
    set +a
fi

# Configuration
PROJECT_ID="${GCP_PROJECT:-$(gcloud config get-value project 2>/dev/null)}"
REGION="${GCP_REGION:-europe-north1}"
SERVICE_NAME="${SERVICE_NAME:-bigas}"
IMAGE_NAME="${IMAGE_NAME:-bigas}"
REPO_NAME="${ARTIFACT_REGISTRY_REPO:-bigas}"
IMAGE_TAG="${IMAGE_TAG:-latest}"
IMAGE_URL="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO_NAME}/${IMAGE_NAME}:${IMAGE_TAG}"

if [ -z "$PROJECT_ID" ]; then
    echo "Error: GCP_PROJECT is not set and could not be detected from gcloud config."
    echo "Please set GCP_PROJECT or run: gcloud config set project <your-project-id>"
    exit 1
fi

# Build and push image if SKIP_BUILD is not true
if [ "${SKIP_BUILD:-false}" != "true" ]; then
    echo "Building Docker image: ${IMAGE_URL}..."
    docker build -t "${IMAGE_URL}" .
    echo "Pushing Docker image..."
    docker push "${IMAGE_URL}"
else
    echo "Skipping Docker build (SKIP_BUILD=${SKIP_BUILD})"
fi

# Deploy to Cloud Run
echo "Deploying ${SERVICE_NAME} to Cloud Run in ${REGION}..."

# Build env vars flag from .env if it exists
ENV_VARS_FLAG=""
if [ -f .env ]; then
    # Create a comma-separated list of env vars from .env
    # Exclude comments and empty lines, and escape commas in values
    # Format: KEY=VALUE,KEY2=VALUE2
    ENV_VARS=$(grep -v '^#' .env | grep -v '^[[:space:]]*$' | sed 's/^[[:space:]]*export[[:space:]]*//' | tr '\n' ',' | sed 's/,$//')
    if [ -n "$ENV_VARS" ]; then
        ENV_VARS_FLAG="--set-env-vars=${ENV_VARS}"
    fi
fi

gcloud run deploy "${SERVICE_NAME}" \
    --image "${IMAGE_URL}" \
    --platform managed \
    --region "${REGION}" \
    --allow-unauthenticated \
    --port 8000 \
    --memory 2Gi \
    --cpu 2 \
    --min-instances 0 \
    --max-instances 10 \
    --timeout 300 \
    ${ENV_VARS_FLAG}

if [ -f "./scripts/record-prod-version.sh" ]; then
    ./scripts/record-prod-version.sh
fi

echo "Deployment complete!"
