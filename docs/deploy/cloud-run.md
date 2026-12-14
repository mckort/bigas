# Deploy to Google Cloud Run

Cloud Run is the path Bigas is most often run on in production (e.g. [bigas.me](https://bigas.me)): one container image, scale-to-zero, and native integration with Firestore, GCS, and Cloud Scheduler.

**Do not use SQLite on Cloud Run.** Instances are ephemeral and the service can scale beyond one container. Set durable storage and scheduling explicitly:

| Variable | Cloud Run value | Why |
| --- | --- | --- |
| `BIGAS_STORAGE` | `firestore` | Boards, chat, gateway state in Firestore |
| `STORAGE_BUCKET_NAME` | Your GCS bucket | Report and file blobs |
| `BIGAS_SCHEDULER` | `external` | In-process cron does not survive scale-to-zero; use [Cloud Scheduler](../scheduler.md) or another HTTP cron |

If `BIGAS_STORAGE` is unset, the app defaults to `sqlite`, which is wrong for Cloud Run.

Override the deploy target without editing `deploy.sh`:

```bash
export CLOUD_RUN_SERVICE=my-bigas      # default: mcp-marketing
export CLOUD_RUN_REGION=us-central1    # default: europe-north1
./deploy.sh
```

Artifact Registry image URLs use the same region as `CLOUD_RUN_REGION` (`${REGION}-docker.pkg.dev/...`).

An agent (or you) can run the same steps with `python scripts/setup_cloud.py --project acme-bigas` (add `--apply` to create resources, `--apply --deploy` to run `./deploy.sh`). Billing, `gcloud auth login`, and the Firebase web app stay manual. The long form is below.

---

## Why Google Cloud Run?

Bigas is built to sit mostly idle and burst occasionally: a weekly analytics report, a Jira card being dragged across a board a few times a day, an occasional PR review. That usage pattern is exactly what **Cloud Run** is priced for:

- **Scale to zero.** `deploy.sh` does not set `--min-instances`, so Cloud Run defaults to zero — you pay nothing while no request is in flight.
- **Pay only for actual request time**, billed per fraction of a second of CPU/memory, not per hour of a reserved VM.
- **One container image, one deploy command.** `deploy.sh` builds the image, pushes it to Artifact Registry, and runs `gcloud run deploy`.
- **Fits the rest of the Google stack**: Cloud Scheduler triggers HTTP endpoints on a cron, Secret Manager mounts secrets at deploy time, and GCS stores reports.

The Flask app also runs on a VPS ([docker-server.md](docker-server.md)) or [Fly.io](fly.md) with SQLite and `BIGAS_SCHEDULER=internal`. Cloud Run is the opinionated path when you want Firebase sign-in, Firestore, and pay-per-use hosting.

---

## Tutorial: first Cloud Run deploy

This walkthrough uses `acme-bigas` as a stand-in for your Google Cloud project ID.

### 1. Prerequisites

- [`gcloud` CLI](https://cloud.google.com/sdk/docs/install) installed and authenticated (`gcloud auth login`)
- Docker installed locally (`deploy.sh` builds the image on your machine and pushes it)
- A Google Cloud project (`gcloud projects create acme-bigas` if needed)

### 2. Enable APIs and create plumbing

```bash
gcloud config set project acme-bigas

REGION="${CLOUD_RUN_REGION:-europe-north1}"

gcloud services enable run.googleapis.com \
  analyticsdata.googleapis.com \
  artifactregistry.googleapis.com \
  storage.googleapis.com \
  secretmanager.googleapis.com \
  firestore.googleapis.com \
  identitytoolkit.googleapis.com

gcloud artifacts repositories create bigas-repo \
  --repository-format=docker --location="$REGION"
gcloud auth configure-docker "${REGION}-docker.pkg.dev"

gcloud iam service-accounts create bigas-runner \
  --display-name="Bigas Cloud Run runtime"

gcloud projects add-iam-policy-binding acme-bigas \
  --member="serviceAccount:bigas-runner@acme-bigas.iam.gserviceaccount.com" \
  --role="roles/analyticsdata.reader"
gcloud projects add-iam-policy-binding acme-bigas \
  --member="serviceAccount:bigas-runner@acme-bigas.iam.gserviceaccount.com" \
  --role="roles/storage.objectAdmin"
gcloud projects add-iam-policy-binding acme-bigas \
  --member="serviceAccount:bigas-runner@acme-bigas.iam.gserviceaccount.com" \
  --role="roles/datastore.user"
```

| Role | Why the runtime service account needs it |
| --- | --- |
| `roles/analyticsdata.reader` | Read from the GA4 Data API |
| `roles/storage.objectAdmin` | Read/write/delete reports in the GCS bucket |
| `roles/datastore.user` | Read/write Firestore (boards, chat, gateway) |
| `roles/secretmanager.secretAccessor` | On each Secret Manager secret `deploy.sh` mounts via `--set-secrets`. Run `python scripts/sync_env_to_secret_manager.py` to grant `bigas-runner` per secret. |

You (or CI) also need permission to deploy — typically `roles/run.admin` and `roles/iam.serviceAccountUser` on `bigas-runner`.

Create a GCS bucket for reports if you do not have one:

```bash
gsutil mb -l "$REGION" "gs://bigas-analytics-reports-acme-bigas"
```

### 3. Configure environment variables

```bash
git clone https://github.com/mckort/bigas.git
cd bigas
cp env.example .env.acme-bigas
ln -sfn .env.acme-bigas .env
chmod 600 .env
```

Edit `.env`. At minimum:

```bash
GOOGLE_PROJECT_ID=acme-bigas
GOOGLE_SERVICE_ACCOUNT_EMAIL=bigas-runner@acme-bigas.iam.gserviceaccount.com
GA4_PROPERTY_ID=123456789
GEMINI_API_KEY=your_gemini_api_key           # or OPENAI_API_KEY
DOCKER_REPO=bigas-repo
IMAGE_NAME=bigas
IMAGE_TAG=latest

BIGAS_STORAGE=firestore
STORAGE_BUCKET_NAME=bigas-analytics-reports-acme-bigas
BIGAS_SCHEDULER=external

BIGAS_ACCESS_MODE=restricted
BIGAS_ACCESS_KEYS=your_access_key
BIGAS_AGENT_GATEWAY=off                      # or on — must be explicit for deploy.sh
```

For the web UI with Firebase Auth, also set `CHAT_AUTH_MODE=firebase`, `CHAT_STORAGE_MODE=firestore`, `VITE_FIREBASE_*`, and related keys — see [Chat web interface — Production](../reference/chat-web.md).

`deploy.sh` requires `BIGAS_ACCESS_MODE=restricted` and non-empty `BIGAS_ACCESS_KEYS`.

`deploy.sh` mounts a secret with `--set-secrets` only when Secret Manager already has a latest version. If the version is missing, that value stays a plain Cloud Run env var and the deploy still routes traffic. Create the secret with `python scripts/sync_env_to_secret_manager.py`, then redeploy, to switch it off the plain env var.

Full variable reference: [environment.md](../reference/environment.md), [`env.md`](../reference/env.md).

### Portfolio on Cloud Run

Multi-project settings (repos, sites, deploy maps, usage caps, staging) live in `bigas.portfolio.yaml` locally. That file is gitignored and is **not** baked into the Docker image. When you run `./deploy.sh`, if `bigas.portfolio.yaml` (or `BIGAS_PORTFOLIO_FILE`) exists on your machine, the script uploads it to Google Secret Manager as `BIGAS_PORTFOLIO_CONFIG` (new versions only when the YAML changes) and mounts that secret on the Cloud Run revision. GitHub Actions deploys have no local portfolio file; they reuse the secret already in Secret Manager when `gcloud secrets versions access` succeeds. `python scripts/sync_env_to_secret_manager.py` performs the same portfolio upload when the file is present.

### 4. Deploy

```bash
./deploy.sh
```

Optional overrides:

```bash
CLOUD_RUN_SERVICE=acme-bigas CLOUD_RUN_REGION=europe-west1 ./deploy.sh
```

On success, `gcloud` prints the service URL. Set `SERVER_URL` and `BIGAS_PUBLIC_URL` to that URL for webhooks and `scripts/connect_repo.py`.

### 5. Cloud Scheduler

With `BIGAS_SCHEDULER=external`, recurring jobs are not run inside the container. Create HTTP jobs that POST manifest paths (see [scheduler.md](../scheduler.md)). Cloud Scheduler does not support every Cloud Run region (e.g. use `europe-west1` for the scheduler job even when the service is in `europe-north1`).

### 6. Smoke test

```bash
curl -X POST "https://YOUR-SERVICE-URL/mcp/tools/weekly_analytics_report" \
  -H "X-Bigas-Access-Key: YOUR_KEY"
```

From here: connect repos ([setup/PLAYBOOK.md](../setup/PLAYBOOK.md)), Jira automation, and scheduler jobs per [walkthroughs](../walkthroughs/README.md).

---

## Related guides

- [Docker on any server](docker-server.md) — SQLite, Caddy, local auth
- [Fly.io](fly.md) — single machine + volume
- [Scheduler](../scheduler.md) — external cron on Cloud Run