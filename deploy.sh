#!/bin/bash
set -e

# Load env profile. Prefer ENV_FILE (e.g. ENV_FILE=.env.bigas-503008 ./deploy.sh),
# otherwise use ./.env (often a symlink to the active profile).
ENV_FILE="${ENV_FILE:-.env}"
if [ -f "$ENV_FILE" ]; then
    echo "Loading environment variables from $ENV_FILE..."
    # source treats unquoted | and ; as shell syntax (BIGAS_DEPLOY_WORKFLOW_MAP
    # uses |). Sanitize a temp copy so the original profile, often a symlink,
    # is left unchanged.
    SANITIZED_ENV_FILE="$(mktemp)"
    python3 - "$ENV_FILE" "$SANITIZED_ENV_FILE" <<'PY'
import re
import sys
from pathlib import Path

assign = re.compile(
    r"^(?P<indent>\s*)(?P<export>export\s+)?(?P<key>[A-Za-z_][A-Za-z0-9_]*)=(?P<val>.*)$"
)

def already_quoted(val: str) -> bool:
    return len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'"

def single_quote(val: str) -> str:
    return "'" + val.replace("'", "'\\''") + "'"

src = Path(sys.argv[1])
dst = Path(sys.argv[2])
text = src.read_text(encoding="utf-8")
ended_with_newline = text.endswith("\n")
out_lines = []
for raw in text.splitlines():
    match = assign.match(raw)
    if not match:
        out_lines.append(raw)
        continue
    val = match.group("val")
    if already_quoted(val) or not any(ch in val for ch in "|;"):
        out_lines.append(raw)
        continue
    export = match.group("export") or ""
    out_lines.append(
        f"{match.group('indent')}{export}{match.group('key')}={single_quote(val)}"
    )
out = "\n".join(out_lines)
if ended_with_newline or out_lines:
    out += "\n"
dst.write_text(out, encoding="utf-8")
PY
    set -a
    # shellcheck disable=SC1090
    source "$SANITIZED_ENV_FILE"
    set +a
    rm -f "$SANITIZED_ENV_FILE"
else
    echo "❌ Error: env file not found: $ENV_FILE"
    echo "Create a profile (e.g. .env.bigas-503008) and either:"
    echo "  ln -sfn .env.bigas-503008 .env && ./deploy.sh"
    echo "  ENV_FILE=.env.bigas-503008 ./deploy.sh"
    exit 1
fi

DEPLOY_VARS_FILE="$(dirname "$0")/scripts/deploy_vars.sh"
if [ ! -f "$DEPLOY_VARS_FILE" ]; then
    echo "❌ Missing $DEPLOY_VARS_FILE — run: python3 scripts/gen_env.py" >&2
    exit 1
fi
# shellcheck source=scripts/deploy_vars.sh
source "$DEPLOY_VARS_FILE"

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

# Cloud Run has no .git. Go to production pins product-repo callers to this
# commit when the deploy env profile omitted BIGAS_WORKFLOW_SOURCE.
_github_slug_from_origin() {
    local url="${1:-}"
    url="${url%.git}"
    case "$url" in
        git@github.com:*) printf '%s\n' "${url#git@github.com:}" ;;
        ssh://git@github.com/*) printf '%s\n' "${url#ssh://git@github.com/}" ;;
        https://github.com/*) printf '%s\n' "${url#https://github.com/}" ;;
        https://*@github.com/*) printf '%s\n' "${url#*@github.com/}" ;;
        *) printf '\n' ;;
    esac
}

_pin_workflow_source_for_deploy() {
    local sha repo ref raw slug
    sha="$(printf '%s' "${DEPLOY_GIT_SHA:-}" | tr '[:upper:]' '[:lower:]')"
    printf '%s' "$sha" | grep -Eq '^[0-9a-f]{40}$' || return 0

    raw="$(printf '%s' "${BIGAS_WORKFLOW_SOURCE:-}" | tr -d '[:space:]')"
    repo=""
    ref=""
    if [ -n "$raw" ]; then
        repo="${raw%%@*}"
        if [ "$raw" != "$repo" ]; then
            ref="${raw#*@}"
        fi
    fi
    if [ -z "$repo" ]; then
        repo="${GITHUB_REPOSITORY:-}"
    fi
    if [ -z "$repo" ]; then
        slug="$(_github_slug_from_origin "$(git remote get-url origin 2>/dev/null || true)")"
        repo="$slug"
    fi
    [ -n "$repo" ] || return 0

    if printf '%s' "$ref" | grep -Eq '^[0-9a-fA-F]{40}$'; then
        BIGAS_WORKFLOW_SOURCE="${repo}@$(printf '%s' "$ref" | tr '[:upper:]' '[:lower:]')"
    else
        BIGAS_WORKFLOW_SOURCE="${repo}@${sha}"
    fi
    export BIGAS_WORKFLOW_SOURCE
    echo "📌 BIGAS_WORKFLOW_SOURCE=$BIGAS_WORKFLOW_SOURCE"
}

_pin_workflow_source_for_deploy

if [ ! -z "$LINKEDIN_AD_ACCOUNT_URN" ]; then
    echo "📌 LinkedIn Account URN: set (will be sent to Cloud Run)"
else
    echo "⚠️  LinkedIn Account URN: not set in .env (run_linkedin_portfolio_report will require account_urn in body)"
fi

if [ ! -z "$REDDIT_AD_ACCOUNT_ID" ]; then
    echo "📌 Reddit Ad Account ID: set (will be sent to Cloud Run)"
else
    echo "⚠️  Reddit Ad Account ID: not set in .env (run_reddit_portfolio_report will require account_id in body)"
fi

if [ ! -z "$GOOGLE_ADS_DEVELOPER_TOKEN" ]; then
    echo "📌 Google Ads: developer token + customer IDs will be sent to Cloud Run"
else
    echo "⚠️  Google Ads: not set in .env (run_google_ads_portfolio_report will require customer_id in body)"
fi

if [ ! -z "$META_ACCESS_TOKEN" ]; then
    echo "📌 Meta Ads: access token + account ID will be sent to Cloud Run"
else
    echo "⚠️  Meta Ads: not set in .env (run_meta_portfolio_report will require account_id in body)"
fi

if [ ! -z "$SECRET_MANAGER" ] && [ "$SECRET_MANAGER" = "true" ]; then
    echo "🔐 Secret Manager: true (non-Cloud Run hosts load listed secrets at startup)"
fi
echo "🔐 Cloud Run: manifest secrets mount via --set-secrets (not plain env-vars-file)"

echo "✅ All required environment variables are set"
if [ -n "$GA4_PROPERTY_ID" ]; then
    echo "📊 GA4 Property ID: $GA4_PROPERTY_ID"
else
    echo "📊 GA4 Property ID: (not set)"
fi
if [ -n "${OPENAI_API_KEY:-}" ]; then
    echo "🤖 OpenAI API Key: set"
else
    echo "🤖 OpenAI API Key: not set"
fi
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

CLOUD_RUN_SERVICE="${CLOUD_RUN_SERVICE:-mcp-marketing}"
CLOUD_RUN_REGION="${CLOUD_RUN_REGION:-europe-north1}"

IMAGE="${CLOUD_RUN_REGION}-docker.pkg.dev/$GOOGLE_PROJECT_ID/$DOCKER_REPO/$IMAGE_NAME:$IMAGE_TAG"
echo "☁️  Cloud Run service: $CLOUD_RUN_SERVICE (region: $CLOUD_RUN_REGION)"

# Clone at a branch, tag, or commit SHA, then drop .git so a token in the
# remote URL cannot enter the Docker build context via plugins/.git/config.
_fetch_plugins_repo() {
    local ref="$1"
    local url="$2"
    local status=0
    rm -rf plugins
    if printf '%s' "$ref" | grep -Eq '^[0-9a-fA-F]{7,40}$'; then
        git init --quiet plugins || status=$?
        if [ "$status" -eq 0 ]; then
            git -C plugins remote add origin "$url" || status=$?
        fi
        if [ "$status" -eq 0 ]; then
            git -C plugins fetch --depth 1 origin "$ref" || status=$?
        fi
        if [ "$status" -eq 0 ]; then
            git -C plugins checkout --detach --quiet FETCH_HEAD || status=$?
        fi
    else
        git clone --depth 1 --branch "$ref" "$url" plugins || status=$?
    fi
    rm -rf plugins/.git
    return "$status"
}

if [ "${BIGAS_PLUGINS_PREFETCHED:-0}" = "1" ] && [ -d plugins ] && [ -n "$(ls -A plugins 2>/dev/null | grep -v '^\.gitkeep$' || true)" ]; then
    echo "📦 Using prefetched plugins/ directory for Docker build"
elif [ -n "${BIGAS_PLUGINS_REPO:-}" ]; then
    PLUGIN_REF="${BIGAS_PLUGINS_REF:-main}"
    echo "📦 Fetching private plugins ${BIGAS_PLUGINS_REPO}@${PLUGIN_REF}..."
    if [ -n "${BIGAS_PLUGINS_TOKEN:-}" ]; then
        PLUGIN_URL="https://x-access-token:${BIGAS_PLUGINS_TOKEN}@github.com/${BIGAS_PLUGINS_REPO}.git"
    else
        PLUGIN_URL="https://github.com/${BIGAS_PLUGINS_REPO}.git"
    fi
    _fetch_plugins_repo "$PLUGIN_REF" "$PLUGIN_URL"
elif [ -d plugins ] && [ -n "$(ls -A plugins 2>/dev/null | grep -v '^\.gitkeep$' || true)" ]; then
    echo "📦 Using local plugins/ directory for Docker build"
fi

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

_deploy_vars_is_single_quoted() {
    local key="$1"
    local q
    for q in "${CLOUD_RUN_YAML_SINGLE_QUOTED[@]}"; do
        if [ "$q" = "$key" ]; then
            return 0
        fi
    done
    return 1
}

_deploy_is_cloud_run_secret() {
    local key="$1"
    local s
    for s in "${CLOUD_RUN_SECRET_NAMES[@]}"; do
        if [ "$s" = "$key" ]; then
            return 0
        fi
    done
    return 1
}

_deploy_is_always_emit() {
    local key="$1"
    local a
    for a in "${CLOUD_RUN_ALWAYS_EMIT[@]}"; do
        if [ "$a" = "$key" ]; then
            return 0
        fi
    done
    return 1
}

_append_cloud_run_env_yaml() {
    local key="$1"
    local force="${2:-}"
    if _deploy_is_cloud_run_secret "$key"; then
        return 0
    fi
    local val="${!key:-}"
    local default_name="CLOUD_RUN_DEFAULT_${key}"
    if [ -z "$val" ] && [ -n "${!default_name:-}" ]; then
        val="${!default_name}"
    fi
    if [ -z "$val" ] && [ -z "$force" ]; then
        return 0
    fi
    if _deploy_vars_is_single_quoted "$key"; then
        printf '%s: '\''%s'\''\n' "$key" "$val"
    else
        printf '%s: "%s"\n' "$key" "$val"
    fi
}

# Use env-vars-file (YAML) so SECRET_MANAGER_SECRET_NAMES (value contains commas) is handled correctly
ENV_VARS_FILE=$(mktemp).yaml
trap 'rm -f "$ENV_VARS_FILE"' EXIT
{
    for key in "${CLOUD_RUN_ALWAYS_EMIT[@]}"; do
        _append_cloud_run_env_yaml "$key" force
    done
    for key in "${CLOUD_RUN_ENV_VAR_NAMES[@]}"; do
        if _deploy_is_always_emit "$key"; then
            continue
        fi
        _append_cloud_run_env_yaml "$key"
    done
} >> "$ENV_VARS_FILE"

_SECRET_RESOLVE=$(mktemp)
trap 'rm -f "$ENV_VARS_FILE" "$_SECRET_RESOLVE"' EXIT
python3 -c "
import os, sys
from pathlib import Path
sys.path.insert(0, '$(dirname "$0")')
from bigas.cloud_run_secrets import resolve_set_secrets_pairs_for_deploy
pairs, plain_names, warnings = resolve_set_secrets_pairs_for_deploy(
    os.environ,
    repo_root=Path('$(dirname "$0")'),
)
sync_failed = False
for message in warnings:
    print(message, file=sys.stderr)
    if message.startswith('ERROR:'):
        sync_failed = True
if sync_failed:
    sys.exit(1)
print(','.join(pairs))
print(','.join(plain_names))
" > "$_SECRET_RESOLVE"
SET_SECRETS_ARG="$(sed -n '1p' "$_SECRET_RESOLVE")"
PLAIN_SECRET_FALLBACK="$(sed -n '2p' "$_SECRET_RESOLVE")"
rm -f "$_SECRET_RESOLVE"

if [ -n "$PLAIN_SECRET_FALLBACK" ]; then
    # Missing Secret Manager secrets stay literals. --env-vars-file replaces
    # plain env, so these must be in the file or the new revision drops them.
    # json.dumps quoting keeps quotes, backslashes, and newlines valid YAML.
    BIGAS_PLAIN_SECRET_KEYS="$PLAIN_SECRET_FALLBACK" python3 -c "
import os, sys
sys.path.insert(0, '$(dirname "$0")')
from bigas.cloud_run_secrets import format_plain_secret_env_yaml
sys.stdout.write(
    format_plain_secret_env_yaml(
        os.environ.get('BIGAS_PLAIN_SECRET_KEYS', ''),
        os.environ,
    )
)
" >> "$ENV_VARS_FILE"
fi

_CLEAR_RESOLVE=$(mktemp)
trap 'rm -f "$ENV_VARS_FILE" "$_SECRET_RESOLVE" "$_CLEAR_RESOLVE"' EXIT
BIGAS_DEPLOY_MOUNT_PAIRS="$SET_SECRETS_ARG" \
BIGAS_DEPLOY_PLAIN_SECRETS="$PLAIN_SECRET_FALLBACK" \
python3 -c "
import json, os, subprocess, sys
sys.path.insert(0, '$(dirname "$0")')
from bigas.cloud_run_secrets import (
    container_env_from_service_describe,
    env_names_to_clear_before_deploy,
)
service = '${CLOUD_RUN_SERVICE}'
region = '${CLOUD_RUN_REGION}'
project = '${GOOGLE_PROJECT_ID}'
proc = subprocess.run(
    [
        'gcloud', 'run', 'services', 'describe', service,
        f'--project={project}',
        f'--region={region}',
        '--format=json',
    ],
    capture_output=True,
    text=True,
)
if proc.returncode != 0:
    sys.exit(0)
try:
    payload = json.loads(proc.stdout or '{}')
except json.JSONDecodeError:
    sys.exit(0)
mount_names = []
for pair in (os.environ.get('BIGAS_DEPLOY_MOUNT_PAIRS') or '').split(','):
    name = pair.split('=', 1)[0].strip()
    if name:
        mount_names.append(name)
plain_names = [
    name.strip()
    for name in (os.environ.get('BIGAS_DEPLOY_PLAIN_SECRETS') or '').split(',')
    if name.strip()
]
clear_plain, clear_secrets = env_names_to_clear_before_deploy(
    container_env_from_service_describe(payload),
    mount_names=mount_names,
    plain_names=plain_names,
)
print(','.join(clear_plain))
print(','.join(clear_secrets))
" > "$_CLEAR_RESOLVE" 2>/dev/null || true
CLEAR_PLAIN_VARS="$(sed -n '1p' "$_CLEAR_RESOLVE")"
CLEAR_SECRET_VARS="$(sed -n '2p' "$_CLEAR_RESOLVE")"
rm -f "$_CLEAR_RESOLVE"

if [ -n "$CLEAR_PLAIN_VARS" ] || [ -n "$CLEAR_SECRET_VARS" ]; then
    _cleared="${CLEAR_PLAIN_VARS}${CLEAR_PLAIN_VARS:+${CLEAR_SECRET_VARS:+,}}${CLEAR_SECRET_VARS}"
    echo "🔐 Clearing Cloud Run env bindings that must change type on ${CLOUD_RUN_SERVICE}: ${_cleared}"
    # --no-traffic keeps the live revision serving. Cloud Run rejects switching
    # a name between a literal and a secret reference in one update. The deploy
    # below sets the new type, then update-traffic sends traffic to that revision.
    CLEAR_ARGS=(
        gcloud run services update "$CLOUD_RUN_SERVICE"
        --project="$GOOGLE_PROJECT_ID"
        --region="$CLOUD_RUN_REGION"
        --no-traffic
    )
    if [ -n "$CLEAR_PLAIN_VARS" ]; then
        CLEAR_ARGS+=(--remove-env-vars="$CLEAR_PLAIN_VARS")
    fi
    if [ -n "$CLEAR_SECRET_VARS" ]; then
        CLEAR_ARGS+=(--remove-secrets="$CLEAR_SECRET_VARS")
    fi
    "${CLEAR_ARGS[@]}"
fi

DEPLOY_ARGS=(
    gcloud run deploy "$CLOUD_RUN_SERVICE"
    --project="$GOOGLE_PROJECT_ID"
    --image "$IMAGE"
    --platform managed
    --region "$CLOUD_RUN_REGION"
    --allow-unauthenticated
    --service-account="$GOOGLE_SERVICE_ACCOUNT_EMAIL"
    --timeout=900
    --env-vars-file="$ENV_VARS_FILE"
)
if [ -n "$SET_SECRETS_ARG" ]; then
    echo "🔐 Mounting $(echo "$SET_SECRETS_ARG" | tr ',' '\n' | wc -l) secrets via --set-secrets"
    DEPLOY_ARGS+=(--set-secrets="$SET_SECRETS_ARG")
else
    echo "⚠️  No secret values in the deploy env profile; Cloud Run revision will have no --set-secrets mounts."
    echo "    Run: python scripts/sync_env_to_secret_manager.py (after filling .env), then redeploy."
fi
"${DEPLOY_ARGS[@]}"

# A pinned revision keeps new deploys at 0% traffic. Always follow the revision just created.
gcloud run services update-traffic "$CLOUD_RUN_SERVICE" \
    --project="$GOOGLE_PROJECT_ID" \
    --region="$CLOUD_RUN_REGION" \
    --to-latest

echo "✅ Deployment completed successfully!"

if [ -x "$(dirname "$0")/scripts/record-prod-version.sh" ]; then
    "$(dirname "$0")/scripts/record-prod-version.sh" app || true
elif [ -x "./scripts/record-prod-version.sh" ]; then
    ./scripts/record-prod-version.sh app || true
else
    echo "⚠️  scripts/record-prod-version.sh missing — skipping version marker"
fi 