#!/bin/bash
set -e

# Load env profile. Prefer ENV_FILE (e.g. ENV_FILE=.env.bigas-503008 ./deploy.sh),
# otherwise use ./.env (often a symlink to the active profile).
ENV_FILE="${ENV_FILE:-.env}"
if [ -f "$ENV_FILE" ]; then
    echo "Loading environment variables from $ENV_FILE..."
    set -a
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    set +a
else
    echo "❌ Error: env file not found: $ENV_FILE"
    echo "Create a profile (e.g. .env.bigas-503008) and either:"
    echo "  ln -sfn .env.bigas-503008 .env && ./deploy.sh"
    echo "  ENV_FILE=.env.bigas-503008 ./deploy.sh"
    exit 1
fi

if [ "${BIGAS_ACCESS_MODE:-}" != "restricted" ] || [ -z "${BIGAS_ACCESS_KEYS:-}" ]; then
    echo "❌ Error: deploy.sh requires BIGAS_ACCESS_MODE=restricted and non-empty BIGAS_ACCESS_KEYS." >&2
    echo "Set both in your deploy env profile (and Secret Manager) before deploying to Cloud Run." >&2
    exit 1
fi

# Check required environment variables
if [ -z "$GA4_PROPERTY_ID" ]; then
    echo "Notice: GA4_PROPERTY_ID is not set. Deploying without default GA4 analytics."
fi

if [ -z "$OPENAI_API_KEY" ] && [ -z "$GEMINI_API_KEY" ] && [ -z "$ANTHROPIC_API_KEY" ]; then
    echo "❌ Error: set GEMINI_API_KEY, OPENAI_API_KEY, or ANTHROPIC_API_KEY"
    echo "Please set it in your .env file or export it in your shell"
    exit 1
fi

if [ -z "$GOOGLE_PROJECT_ID" ]; then
    echo "❌ Error: GOOGLE_PROJECT_ID environment variable is not set"
    echo "Please set it in your .env file or export it in your shell"
    exit 1
fi

if [ -z "$GOOGLE_SERVICE_ACCOUNT_EMAIL" ]; then
    echo "❌ Error: GOOGLE_SERVICE_ACCOUNT_EMAIL environment variable is not set"
    echo "Please set it in your .env file or export it in your shell"
    exit 1
fi

# Check Docker-related environment variables
if [ -z "$DOCKER_REPO" ]; then
    echo "❌ Error: DOCKER_REPO environment variable is not set"
    echo "Please set it in your .env file or export it in your shell"
    exit 1
fi

if [ -z "$IMAGE_NAME" ]; then
    echo "❌ Error: IMAGE_NAME environment variable is not set"
    echo "Please set it in your .env file or export it in your shell"
    exit 1
fi

# Outside agents: require an explicit on/off. A missing value used to omit the
# Cloud Run env var, so a stale BIGAS_DEPLOY_ENV secretly turned the gateway off.
case "$(echo "${BIGAS_AGENT_GATEWAY:-}" | tr -d '[:space:]"'\''' | tr '[:upper:]' '[:lower:]')" in
    on|off|1|0|true|false|yes|no) ;;
    "")
        echo "❌ Error: BIGAS_AGENT_GATEWAY must be set explicitly (on/off or true/false)"
        echo "Add it to the deploy env profile and re-sync GitHub secret BIGAS_DEPLOY_ENV"
        echo "(./scripts/setup-github-actions-deploy.sh or: gh secret set BIGAS_DEPLOY_ENV < .env)"
        echo "See docs/agent-gateway.md"
        exit 1
        ;;
    *)
        echo "❌ Error: BIGAS_AGENT_GATEWAY must be on/off (or true/false); got: $BIGAS_AGENT_GATEWAY"
        exit 1
        ;;
esac

DEPLOY_GIT_SHA="${DEPLOY_GIT_SHA:-${GITHUB_SHA:-$(git rev-parse HEAD 2>/dev/null || true)}}"
export DEPLOY_GIT_SHA
if [ -z "${IMAGE_TAG:-}" ] || [ "$IMAGE_TAG" = "latest" ]; then
    if [ -z "$DEPLOY_GIT_SHA" ]; then
        echo "❌ Error: IMAGE_TAG is not set and git SHA could not be determined"
        exit 1
    fi
    IMAGE_TAG="$DEPLOY_GIT_SHA"
    echo "🏷️  IMAGE_TAG=latest/empty → using git SHA $IMAGE_TAG"
fi

# Optional Discord webhooks (marketing/product)
DISCORD_ENV_VAR=""
if [ ! -z "$DISCORD_WEBHOOK_URL_MARKETING" ]; then
    DISCORD_ENV_VAR="$DISCORD_ENV_VAR,DISCORD_WEBHOOK_URL_MARKETING=$DISCORD_WEBHOOK_URL_MARKETING"
fi
if [ ! -z "$DISCORD_WEBHOOK_URL_PRODUCT" ]; then
    DISCORD_ENV_VAR="$DISCORD_ENV_VAR,DISCORD_WEBHOOK_URL_PRODUCT=$DISCORD_WEBHOOK_URL_PRODUCT"
fi

# Optional Jira env vars (required for create_release_notes functionality)
JIRA_ENV_VAR=""
if [ ! -z "$JIRA_BASE_URL" ]; then
    JIRA_ENV_VAR="$JIRA_ENV_VAR,JIRA_BASE_URL=$JIRA_BASE_URL"
fi
if [ ! -z "$JIRA_EMAIL" ]; then
    JIRA_ENV_VAR="$JIRA_ENV_VAR,JIRA_EMAIL=$JIRA_EMAIL"
fi
if [ ! -z "$JIRA_API_TOKEN" ]; then
    JIRA_ENV_VAR="$JIRA_ENV_VAR,JIRA_API_TOKEN=$JIRA_API_TOKEN"
fi
if [ ! -z "$JIRA_PROJECT_KEY" ]; then
    JIRA_ENV_VAR="$JIRA_ENV_VAR,JIRA_PROJECT_KEY=$JIRA_PROJECT_KEY"
fi

# Optional Storage bucket
STORAGE_ENV_VAR=""
if [ ! -z "$STORAGE_BUCKET_NAME" ]; then
    STORAGE_ENV_VAR=",STORAGE_BUCKET_NAME=$STORAGE_BUCKET_NAME"
fi

# Optional Target keywords
KEYWORDS_ENV_VAR=""
if [ ! -z "$TARGET_KEYWORDS" ]; then
    KEYWORDS_ENV_VAR=",TARGET_KEYWORDS=$TARGET_KEYWORDS"
fi

# Optional LinkedIn Ads (Paid Ads reporting)
LINKEDIN_ENV_VAR=""
if [ ! -z "$LINKEDIN_CLIENT_ID" ]; then
    LINKEDIN_ENV_VAR="$LINKEDIN_ENV_VAR,LINKEDIN_CLIENT_ID=$LINKEDIN_CLIENT_ID"
fi
if [ ! -z "$LINKEDIN_CLIENT_SECRET" ]; then
    LINKEDIN_ENV_VAR="$LINKEDIN_ENV_VAR,LINKEDIN_CLIENT_SECRET=$LINKEDIN_CLIENT_SECRET"
fi
if [ ! -z "$LINKEDIN_ACCESS_TOKEN" ]; then
    LINKEDIN_ENV_VAR="$LINKEDIN_ENV_VAR,LINKEDIN_ACCESS_TOKEN=$LINKEDIN_ACCESS_TOKEN"
fi
if [ ! -z "$LINKEDIN_REFRESH_TOKEN" ]; then
    LINKEDIN_ENV_VAR="$LINKEDIN_ENV_VAR,LINKEDIN_REFRESH_TOKEN=$LINKEDIN_REFRESH_TOKEN"
fi
if [ ! -z "$LINKEDIN_AD_ACCOUNT_URN" ]; then
    LINKEDIN_ENV_VAR="$LINKEDIN_ENV_VAR,LINKEDIN_AD_ACCOUNT_URN=$LINKEDIN_AD_ACCOUNT_URN"
fi
if [ ! -z "$LINKEDIN_VERSION" ]; then
    LINKEDIN_ENV_VAR="$LINKEDIN_ENV_VAR,LINKEDIN_VERSION=$LINKEDIN_VERSION"
fi
if [ ! -z "$LINKEDIN_AD_ACCOUNT_URN" ]; then
    echo "📌 LinkedIn Account URN: set (will be sent to Cloud Run)"
else
    echo "⚠️  LinkedIn Account URN: not set in .env (run_linkedin_portfolio_report will require account_urn in body)"
fi

# Optional Reddit Ads
REDDIT_ENV_VAR=""
if [ ! -z "$REDDIT_CLIENT_ID" ]; then
    REDDIT_ENV_VAR="$REDDIT_ENV_VAR,REDDIT_CLIENT_ID=$REDDIT_CLIENT_ID"
fi
if [ ! -z "$REDDIT_CLIENT_SECRET" ]; then
    REDDIT_ENV_VAR="$REDDIT_ENV_VAR,REDDIT_CLIENT_SECRET=$REDDIT_CLIENT_SECRET"
fi
if [ ! -z "$REDDIT_REFRESH_TOKEN" ]; then
    REDDIT_ENV_VAR="$REDDIT_ENV_VAR,REDDIT_REFRESH_TOKEN=$REDDIT_REFRESH_TOKEN"
fi
if [ ! -z "$REDDIT_AD_ACCOUNT_ID" ]; then
    REDDIT_ENV_VAR="$REDDIT_ENV_VAR,REDDIT_AD_ACCOUNT_ID=$REDDIT_AD_ACCOUNT_ID"
fi
if [ ! -z "$REDDIT_AD_ACCOUNT_ID" ]; then
    echo "📌 Reddit Ad Account ID: set (will be sent to Cloud Run)"
else
    echo "⚠️  Reddit Ad Account ID: not set in .env (run_reddit_portfolio_report will require account_id in body)"
fi

# Optional Google Ads
GOOGLE_ADS_ENV_VAR=""
if [ ! -z "$GOOGLE_ADS_DEVELOPER_TOKEN" ]; then
    GOOGLE_ADS_ENV_VAR="$GOOGLE_ADS_ENV_VAR,GOOGLE_ADS_DEVELOPER_TOKEN=$GOOGLE_ADS_DEVELOPER_TOKEN"
fi
if [ ! -z "$GOOGLE_ADS_LOGIN_CUSTOMER_ID" ]; then
    GOOGLE_ADS_ENV_VAR="$GOOGLE_ADS_ENV_VAR,GOOGLE_ADS_LOGIN_CUSTOMER_ID=$GOOGLE_ADS_LOGIN_CUSTOMER_ID"
fi
if [ ! -z "$GOOGLE_ADS_CUSTOMER_ID" ]; then
    GOOGLE_ADS_ENV_VAR="$GOOGLE_ADS_ENV_VAR,GOOGLE_ADS_CUSTOMER_ID=$GOOGLE_ADS_CUSTOMER_ID"
fi
if [ ! -z "$GOOGLE_ADS_DEVELOPER_TOKEN" ]; then
    echo "📌 Google Ads: developer token + customer IDs will be sent to Cloud Run"
else
    echo "⚠️  Google Ads: not set in .env (run_google_ads_portfolio_report will require customer_id in body)"
fi

# Optional Meta (Facebook/Instagram) Ads
META_ENV_VAR=""
if [ ! -z "$META_ACCESS_TOKEN" ]; then
    META_ENV_VAR="$META_ENV_VAR,META_ACCESS_TOKEN=$META_ACCESS_TOKEN"
fi
if [ ! -z "$META_AD_ACCOUNT_ID" ]; then
    META_ENV_VAR="$META_ENV_VAR,META_AD_ACCOUNT_ID=$META_AD_ACCOUNT_ID"
fi
if [ ! -z "$META_ACCESS_TOKEN" ]; then
    echo "📌 Meta Ads: access token + account ID will be sent to Cloud Run"
else
    echo "⚠️  Meta Ads: not set in .env (run_meta_portfolio_report will require account_id in body)"
fi

# Secret Manager (when SECRET_MANAGER=true, app loads secrets from GCP at startup)
# Built separately so SECRET_MANAGER_SECRET_NAMES (comma-separated list) is not broken by gcloud parsing
SECRET_MANAGER_ENV_VAR=""
if [ ! -z "$SECRET_MANAGER" ]; then
    SECRET_MANAGER_ENV_VAR="SECRET_MANAGER=$SECRET_MANAGER"
fi
if [ ! -z "$SECRET_MANAGER_SECRET_NAMES" ]; then
    [ -n "$SECRET_MANAGER_ENV_VAR" ] && SECRET_MANAGER_ENV_VAR="$SECRET_MANAGER_ENV_VAR^:^"
    SECRET_MANAGER_ENV_VAR="$SECRET_MANAGER_ENV_VAR""SECRET_MANAGER_SECRET_NAMES=$SECRET_MANAGER_SECRET_NAMES"
fi
if [ ! -z "$GOOGLE_PROJECT_ID" ]; then
    [ -n "$SECRET_MANAGER_ENV_VAR" ] && SECRET_MANAGER_ENV_VAR="$SECRET_MANAGER_ENV_VAR^:^"
    SECRET_MANAGER_ENV_VAR="$SECRET_MANAGER_ENV_VAR""GOOGLE_PROJECT_ID=$GOOGLE_PROJECT_ID"
fi
if [ ! -z "$SECRET_MANAGER" ] && [ "$SECRET_MANAGER" = "true" ]; then
    echo "🔐 Secret Manager: true (secrets will be loaded from GCP at startup)"
fi

echo "✅ All required environment variables are set"
if [ -n "$GA4_PROPERTY_ID" ]; then
    echo "📊 GA4 Property ID: $GA4_PROPERTY_ID"
else
    echo "📊 GA4 Property ID: (not set)"
fi
echo "🤖 OpenAI API Key: ${OPENAI_API_KEY:0:20}..."
echo "☁️  Google Project ID: $GOOGLE_PROJECT_ID"
echo "🔐 Service Account: $GOOGLE_SERVICE_ACCOUNT_EMAIL"
echo "🐳 Docker Repo: $DOCKER_REPO"
echo "📦 Image Name: $IMAGE_NAME"
echo "🏷️  Image Tag: $IMAGE_TAG"
if [ ! -z "$STORAGE_BUCKET_NAME" ]; then
    echo "🗄️  Storage Bucket: $STORAGE_BUCKET_NAME"
fi
if [ ! -z "$TARGET_KEYWORDS" ]; then
    echo "🎯 Target Keywords: $TARGET_KEYWORDS"
fi

IMAGE="europe-north1-docker.pkg.dev/$GOOGLE_PROJECT_ID/$DOCKER_REPO/$IMAGE_NAME:$IMAGE_TAG"

if [ "${SKIP_BUILD:-}" = "true" ]; then
    echo "⏭️  SKIP_BUILD=true — reusing $IMAGE"
else
    echo "🔨 Building Docker image..."
    docker build \
      --build-arg VITE_FIREBASE_API_KEY="${VITE_FIREBASE_API_KEY:-}" \
      --build-arg VITE_FIREBASE_AUTH_DOMAIN="${VITE_FIREBASE_AUTH_DOMAIN:-}" \
      --build-arg VITE_FIREBASE_PROJECT_ID="${VITE_FIREBASE_PROJECT_ID:-${FIREBASE_PROJECT_ID:-}}" \
      -t $IMAGE_NAME:$IMAGE_TAG .
    docker tag $IMAGE_NAME:$IMAGE_TAG $IMAGE

    echo "📤 Pushing image to Artifact Registry..."
    docker push $IMAGE
fi

echo "🚀 Deploying to Google Cloud Run..."
# Use env-vars-file (YAML) so SECRET_MANAGER_SECRET_NAMES (value contains commas) is handled correctly
ENV_VARS_FILE=$(mktemp).yaml
trap "rm -f $ENV_VARS_FILE" EXIT
# YAML format: KEY: "value"
{
  echo "DEPLOYMENT_MODE: \"$DEPLOYMENT_MODE\""
  if [ -n "$GA4_PROPERTY_ID" ]; then
    echo "GA4_PROPERTY_ID: \"$GA4_PROPERTY_ID\""
  fi
  echo "OPENAI_API_KEY: \"$OPENAI_API_KEY\""
  [ -n "$GEMINI_API_KEY" ] && echo "GEMINI_API_KEY: \"$GEMINI_API_KEY\""
  [ -n "$LLM_MODEL" ] && echo "LLM_MODEL: \"$LLM_MODEL\""
  [ -n "$BIGAS_OKR_RESEARCH_MODEL" ] && echo "BIGAS_OKR_RESEARCH_MODEL: \"$BIGAS_OKR_RESEARCH_MODEL\""
  [ -n "$BIGAS_OKR_PLAN_MODEL" ] && echo "BIGAS_OKR_PLAN_MODEL: \"$BIGAS_OKR_PLAN_MODEL\""
  [ -n "$BIGAS_PROACTIVE_GOALS_MODEL" ] && echo "BIGAS_PROACTIVE_GOALS_MODEL: \"$BIGAS_PROACTIVE_GOALS_MODEL\""
  [ -n "$BIGAS_USAGE_PROVIDERS" ] && echo "BIGAS_USAGE_PROVIDERS: \"$BIGAS_USAGE_PROVIDERS\""
  [ -n "$BIGAS_LLM_USAGE_PROJECTS" ] && echo "BIGAS_LLM_USAGE_PROJECTS: \"$BIGAS_LLM_USAGE_PROJECTS\""
  [ -n "$BIGAS_GCP_BILLING_DATASET" ] && echo "BIGAS_GCP_BILLING_DATASET: \"$BIGAS_GCP_BILLING_DATASET\""
  [ -n "$BIGAS_GCP_BILLING_TABLE" ] && echo "BIGAS_GCP_BILLING_TABLE: \"$BIGAS_GCP_BILLING_TABLE\""
  [ -n "$BIGAS_BILLING_ACCOUNT" ] && echo "BIGAS_BILLING_ACCOUNT: \"$BIGAS_BILLING_ACCOUNT\""
  [ -n "$BIGAS_TAVILY_USAGE_PROJECT" ] && echo "BIGAS_TAVILY_USAGE_PROJECT: \"$BIGAS_TAVILY_USAGE_PROJECT\""
  [ -n "$BIGAS_CTO_PR_REVIEW_MODEL" ] && echo "BIGAS_CTO_PR_REVIEW_MODEL: \"$BIGAS_CTO_PR_REVIEW_MODEL\""
  [ -n "$BIGAS_CTO_PR_REVIEW_MAX_TOKENS" ] && echo "BIGAS_CTO_PR_REVIEW_MAX_TOKENS: \"$BIGAS_CTO_PR_REVIEW_MAX_TOKENS\""
  [ -n "$BIGAS_CTO_PR_REVIEW_THINKING_BUDGET" ] && echo "BIGAS_CTO_PR_REVIEW_THINKING_BUDGET: \"$BIGAS_CTO_PR_REVIEW_THINKING_BUDGET\""
  [ -n "$BIGAS_CTO_PR_REVIEW_MAX_CONTINUATIONS" ] && echo "BIGAS_CTO_PR_REVIEW_MAX_CONTINUATIONS: \"$BIGAS_CTO_PR_REVIEW_MAX_CONTINUATIONS\""
  [ -n "$BIGAS_CTO_PR_REVIEW_MAX_DIFF_CHARS" ] && echo "BIGAS_CTO_PR_REVIEW_MAX_DIFF_CHARS: \"$BIGAS_CTO_PR_REVIEW_MAX_DIFF_CHARS\""
  [ -n "$BIGAS_CTO_AUTOFIX_MODEL" ] && echo "BIGAS_CTO_AUTOFIX_MODEL: \"$BIGAS_CTO_AUTOFIX_MODEL\""
  [ -n "$BIGAS_JIRA_IMPLEMENT_MODEL" ] && echo "BIGAS_JIRA_IMPLEMENT_MODEL: \"$BIGAS_JIRA_IMPLEMENT_MODEL\""
  [ -n "$BIGAS_CTO_AUTO_MERGE" ] && echo "BIGAS_CTO_AUTO_MERGE: \"$BIGAS_CTO_AUTO_MERGE\""
  echo "BIGAS_ACCESS_MODE: \"$BIGAS_ACCESS_MODE\""
  echo "BIGAS_ACCESS_KEYS: \"$BIGAS_ACCESS_KEYS\""
  echo "BIGAS_ACCESS_HEADER: \"$BIGAS_ACCESS_HEADER\""
  echo "BIGAS_AGENT_GATEWAY: \"$BIGAS_AGENT_GATEWAY\""
  [ -n "$DISCORD_WEBHOOK_URL_GATEWAY" ] && echo "DISCORD_WEBHOOK_URL_GATEWAY: \"$DISCORD_WEBHOOK_URL_GATEWAY\""
  [ -n "$DISCORD_WEBHOOK_URL_MARKETING" ] && echo "DISCORD_WEBHOOK_URL_MARKETING: \"$DISCORD_WEBHOOK_URL_MARKETING\""
  [ -n "$DISCORD_WEBHOOK_URL_PRODUCT" ] && echo "DISCORD_WEBHOOK_URL_PRODUCT: \"$DISCORD_WEBHOOK_URL_PRODUCT\""
  [ -n "$JIRA_BASE_URL" ] && echo "JIRA_BASE_URL: \"$JIRA_BASE_URL\""
  [ -n "$JIRA_EMAIL" ] && echo "JIRA_EMAIL: \"$JIRA_EMAIL\""
  [ -n "$JIRA_API_TOKEN" ] && echo "JIRA_API_TOKEN: \"$JIRA_API_TOKEN\""
  [ -n "$JIRA_PROJECT_KEY" ] && echo "JIRA_PROJECT_KEY: \"$JIRA_PROJECT_KEY\""
  [ -n "$JIRA_PROJECT_KEYS" ] && echo "JIRA_PROJECT_KEYS: \"$JIRA_PROJECT_KEYS\""
  [ -n "$BIGAS_MODULES" ] && echo "BIGAS_MODULES: \"$BIGAS_MODULES\""
  [ -n "$BIGAS_FEATURES" ] && echo "BIGAS_FEATURES: \"$BIGAS_FEATURES\""
  [ -n "$BIGAS_PROJECT_NAME_MAP" ] && echo "BIGAS_PROJECT_NAME_MAP: \"$BIGAS_PROJECT_NAME_MAP\""
  [ -n "$GITHUB_WEBHOOK_SECRET" ] && echo "GITHUB_WEBHOOK_SECRET: \"$GITHUB_WEBHOOK_SECRET\""
  # Without Secret Manager the GitHub loop needs these as plain env vars.
  if [ "$SECRET_MANAGER" != "true" ]; then
    [ -n "$GITHUB_TOKEN" ] && echo "GITHUB_TOKEN: \"$GITHUB_TOKEN\""
    [ -n "$CURSOR_API_KEY" ] && echo "CURSOR_API_KEY: \"$CURSOR_API_KEY\""
    [ -n "$JIRA_AUTOMATION_WEBHOOK_SECRET" ] && echo "JIRA_AUTOMATION_WEBHOOK_SECRET: \"$JIRA_AUTOMATION_WEBHOOK_SECRET\""
  fi
  # JSON value: single-quoted YAML so its double quotes survive.
  [ -n "$BIGAS_STAGING_ENV_MAP" ] && echo "BIGAS_STAGING_ENV_MAP: '$BIGAS_STAGING_ENV_MAP'"
  [ -n "$BIGAS_JIRA_AUTOMATION_ALLOWED_PROJECTS" ] && echo "BIGAS_JIRA_AUTOMATION_ALLOWED_PROJECTS: \"$BIGAS_JIRA_AUTOMATION_ALLOWED_PROJECTS\""
  [ -n "$BIGAS_JIRA_PROJECT_REPO_MAP" ] && echo "BIGAS_JIRA_PROJECT_REPO_MAP: \"$BIGAS_JIRA_PROJECT_REPO_MAP\""
  [ -n "$BIGAS_JIRA_REPO_BASE_BRANCH_MAP" ] && echo "BIGAS_JIRA_REPO_BASE_BRANCH_MAP: \"$BIGAS_JIRA_REPO_BASE_BRANCH_MAP\""
  [ -n "$BIGAS_JIRA_DEFAULT_BASE_BRANCH" ] && echo "BIGAS_JIRA_DEFAULT_BASE_BRANCH: \"$BIGAS_JIRA_DEFAULT_BASE_BRANCH\""
  [ -n "$PROJECT_BRANCH_MAPPING" ] && echo "PROJECT_BRANCH_MAPPING: \"$PROJECT_BRANCH_MAPPING\""
  [ -n "$BIGAS_GA4_PROPERTY_MAP" ] && echo "BIGAS_GA4_PROPERTY_MAP: \"$BIGAS_GA4_PROPERTY_MAP\""
  [ -n "$BIGAS_DEPLOY_WORKFLOW_MAP" ] && echo "BIGAS_DEPLOY_WORKFLOW_MAP: \"$BIGAS_DEPLOY_WORKFLOW_MAP\""
  [ -n "$BIGAS_DEPLOY_REPO_MAP" ] && echo "BIGAS_DEPLOY_REPO_MAP: \"$BIGAS_DEPLOY_REPO_MAP\""
  [ -n "$USE_INTERNAL_BOARD" ] && echo "USE_INTERNAL_BOARD: \"$USE_INTERNAL_BOARD\""
  [ -n "$STORAGE_BUCKET_NAME" ] && echo "STORAGE_BUCKET_NAME: \"$STORAGE_BUCKET_NAME\""
  [ -n "$TARGET_KEYWORDS" ] && echo "TARGET_KEYWORDS: \"$TARGET_KEYWORDS\""
  [ -n "$LINKEDIN_CLIENT_ID" ] && echo "LINKEDIN_CLIENT_ID: \"$LINKEDIN_CLIENT_ID\""
  [ -n "$LINKEDIN_CLIENT_SECRET" ] && echo "LINKEDIN_CLIENT_SECRET: \"$LINKEDIN_CLIENT_SECRET\""
  [ -n "$LINKEDIN_REFRESH_TOKEN" ] && echo "LINKEDIN_REFRESH_TOKEN: \"$LINKEDIN_REFRESH_TOKEN\""
  [ -n "$LINKEDIN_AD_ACCOUNT_URN" ] && echo "LINKEDIN_AD_ACCOUNT_URN: \"$LINKEDIN_AD_ACCOUNT_URN\""
  [ -n "$LINKEDIN_VERSION" ] && echo "LINKEDIN_VERSION: \"$LINKEDIN_VERSION\""
  [ -n "$REDDIT_CLIENT_ID" ] && echo "REDDIT_CLIENT_ID: \"$REDDIT_CLIENT_ID\""
  [ -n "$REDDIT_CLIENT_SECRET" ] && echo "REDDIT_CLIENT_SECRET: \"$REDDIT_CLIENT_SECRET\""
  [ -n "$REDDIT_REFRESH_TOKEN" ] && echo "REDDIT_REFRESH_TOKEN: \"$REDDIT_REFRESH_TOKEN\""
  [ -n "$REDDIT_AD_ACCOUNT_ID" ] && echo "REDDIT_AD_ACCOUNT_ID: \"$REDDIT_AD_ACCOUNT_ID\""
  [ -n "$GOOGLE_ADS_DEVELOPER_TOKEN" ] && echo "GOOGLE_ADS_DEVELOPER_TOKEN: \"$GOOGLE_ADS_DEVELOPER_TOKEN\""
  [ -n "$GOOGLE_ADS_LOGIN_CUSTOMER_ID" ] && echo "GOOGLE_ADS_LOGIN_CUSTOMER_ID: \"$GOOGLE_ADS_LOGIN_CUSTOMER_ID\""
  [ -n "$GOOGLE_ADS_CUSTOMER_ID" ] && echo "GOOGLE_ADS_CUSTOMER_ID: \"$GOOGLE_ADS_CUSTOMER_ID\""
  [ -n "$META_ACCESS_TOKEN" ] && echo "META_ACCESS_TOKEN: \"$META_ACCESS_TOKEN\""
  [ -n "$META_AD_ACCOUNT_ID" ] && echo "META_AD_ACCOUNT_ID: \"$META_AD_ACCOUNT_ID\""
  [ -n "$SECRET_MANAGER" ] && echo "SECRET_MANAGER: \"$SECRET_MANAGER\""
  [ -n "$SECRET_MANAGER_SECRET_NAMES" ] && echo "SECRET_MANAGER_SECRET_NAMES: \"$SECRET_MANAGER_SECRET_NAMES\""
  [ -n "$GOOGLE_PROJECT_ID" ] && echo "GOOGLE_PROJECT_ID: \"$GOOGLE_PROJECT_ID\""
  [ -n "$SERVER_URL" ] && echo "SERVER_URL: \"$SERVER_URL\""
  echo "ENABLE_OUTBOUND_EMAIL: \"${ENABLE_OUTBOUND_EMAIL:-true}\""
  echo "CHAT_ENABLED: \"${CHAT_ENABLED:-true}\""
  [ -n "$CHAT_STORAGE_MODE" ] && echo "CHAT_STORAGE_MODE: \"$CHAT_STORAGE_MODE\""
  [ -n "$CHAT_AUTH_MODE" ] && echo "CHAT_AUTH_MODE: \"$CHAT_AUTH_MODE\""
  [ -n "$CHAT_ADMIN_EMAILS" ] && echo "CHAT_ADMIN_EMAILS: \"$CHAT_ADMIN_EMAILS\""
  [ -n "$CHAT_ALLOWED_EMAILS" ] && echo "CHAT_ALLOWED_EMAILS: \"$CHAT_ALLOWED_EMAILS\""
  [ -n "$CHAT_DEV_TOKEN" ] && echo "CHAT_DEV_TOKEN: \"$CHAT_DEV_TOKEN\""
  [ -n "$FIREBASE_PROJECT_ID" ] && echo "FIREBASE_PROJECT_ID: \"$FIREBASE_PROJECT_ID\""
  [ -n "$FIREBASE_WEB_API_KEY" ] && echo "FIREBASE_WEB_API_KEY: \"$FIREBASE_WEB_API_KEY\""
  [ -n "$VITE_FIREBASE_API_KEY" ] && echo "VITE_FIREBASE_API_KEY: \"$VITE_FIREBASE_API_KEY\""
  [ -n "$VITE_FIREBASE_AUTH_DOMAIN" ] && echo "VITE_FIREBASE_AUTH_DOMAIN: \"$VITE_FIREBASE_AUTH_DOMAIN\""
  [ -n "$VITE_FIREBASE_PROJECT_ID" ] && echo "VITE_FIREBASE_PROJECT_ID: \"$VITE_FIREBASE_PROJECT_ID\""
  [ -n "$BIGAS_CHAT_MODEL" ] && echo "BIGAS_CHAT_MODEL: \"$BIGAS_CHAT_MODEL\""
} >> "$ENV_VARS_FILE"

# 900s (15 min) request timeout for sync cross-platform report; use *_async endpoints for longer runs
gcloud run deploy mcp-marketing \
    --project="$GOOGLE_PROJECT_ID" \
    --image $IMAGE \
    --platform managed \
    --region europe-north1 \
    --allow-unauthenticated \
    --service-account=$GOOGLE_SERVICE_ACCOUNT_EMAIL \
    --timeout=900 \
    --env-vars-file="$ENV_VARS_FILE"

# A pinned revision keeps new deploys at 0% traffic. Always follow the revision just created.
gcloud run services update-traffic mcp-marketing \
    --project="$GOOGLE_PROJECT_ID" \
    --region=europe-north1 \
    --to-latest

echo "✅ Deployment completed successfully!"

if [ -x "$(dirname "$0")/scripts/record-prod-version.sh" ]; then
    "$(dirname "$0")/scripts/record-prod-version.sh" app || true
elif [ -x "./scripts/record-prod-version.sh" ]; then
    ./scripts/record-prod-version.sh app || true
else
    echo "⚠️  scripts/record-prod-version.sh missing — skipping version marker"
fi 