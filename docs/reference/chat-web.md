## Chat web interface

Bigas includes a **clean, brand-aligned web chat UI** (when the frontend is built). Signed-out visitors see a one-page **marketing landing** at `/` (fork-and-run quickstart, product surfaces, FAQ); sign in at `/login`. After login, `/` is the cockpit and chat is at `/chat`. Static SEO assets live in `frontend/public/` (`robots.txt`, `sitemap.xml`) and `frontend/index.html` (Open Graph, Twitter cards, SoftwareApplication JSON-LD). The interface uses the Bigas logo palette (white, `#73cdfb` blue, and black). Chat with your **Chief of Staff** agent, or talk directly to **Marketing**, **Product**, **CTO**, **CFO**, and **DevOps** specialists — each with their own icon. The UI is **mobile-responsive** (phones and small tablets): use the bottom tab bar to switch between Cockpit, Chat, Board and Objectives. On iOS/Android you can **Add to Home Screen** (PWA) for a standalone app experience.

| Feature | Description |
|---|---|
| **Chief of Staff** | Answers general questions via your configured LLM; knows the full Jira/GitHub/site catalog; **live Objectives and KR health are injected into every session**; can file Jira Task/Bug issues; delegates domain tasks to specialists |
| **Direct agent chat** | Start a thread with any specialist; they use the same MCP tools as Discord/cron workflows. Product and Marketing also receive the live OKR scoreboard so they cannot plan a week without knowing which KRs are red |
| **Agent settings** | Edit each agent's name and goals/responsibilities from the UI |
| **Activity feed** | Discord notifications (PR reviews, uptime alerts, reports) are mirrored into a sidebar timeline. PR review, autofix, and pipeline cards (Ready to merge, Final approval, auto-merge) stay in Activity and Discord — they are not posted into the CTO chat thread. Events older than 7 days are deleted by a weekly `cleanup_old_activity` job, which also deletes chat messages older than 7 days. |
| **Unread dots** | A small black dot appears next to a specialist when that thread has incoming messages since you last opened it (including from another browser tab). Your own messages do not light it up. The first visit seeds “seen” so existing history does not mark everything unread. |
| **Starter prompts** | When the last hour is empty, the thread shows clickable example questions (e.g. summarize PRs, draft a tweet, GA4 traffic). If older messages remain, it also offers “Get 5 latest messages” |
| **Kanban board** | Native task pipeline at `/board` — multiple boards per project plus a personal list. Project boards mirror Jira AI columns (research, design, implement); personal boards use a simple To Do → Done flow without agent automation |
| **Objectives** | Quarterly OKR dashboard at `/objectives`. Each Objective has Key Results you sign off; tasks on the board link to a KR. Open an Objective or KR on the board to filter the work that moves the number |
| **Persistent history** | Threads and messages stored in Firestore (or in-memory for local dev). Opening a chat loads the last hour; messages older than 7 days are deleted |

### Setup

**Local**

1. Run `python scripts/setup.py` (or set `CHAT_ENABLED=true`, `CHAT_AUTH_MODE=dev`, `CHAT_DEV_TOKEN=bigas-dev-token`, `CHAT_STORAGE_MODE=memory` manually).
2. Build the UI: `cd frontend && npm install && npm run build` (the Dockerfile does this automatically on deploy).
3. `python run_core.py` or `docker compose up` → http://localhost:8080 (any email + the dev token).

**Production (Firebase Auth + Firestore)**

Use the same GCP project as Cloud Run.

1. [Firebase Console](https://console.firebase.google.com/) → add Firebase to the existing GCP project → add a **Web** app. Copy API key, auth domain (`<project>.firebaseapp.com`), and project ID.
2. Authentication → Sign-in method: enable **Email/Password** and/or **Google**. Create a user (or use Google sign-in).
3. Authentication → Settings → Authorized domains: add your Cloud Run host (e.g. `your-service-xxxxx.region.run.app`). Do not include `https://`.
4. Firestore Database → **Create database**, mode **Native** (not Datastore). Prefer the same region as Cloud Run (e.g. `europe-north1`). Collections are created on first use. Deploy the composite indexes in `firestore.indexes.json` (`messages` on `thread_id` + `created_at`, ascending and descending, `tickets` on `board_id` + `updated_at`, `gateway_agent_runs` on `agent_id`, `card_id`, `status`, or `outcome` — including the combined filters — with `started_at` descending, and `gateway_audit` on `ts` + `id` descending for both a single collection and the collection group) before incremental chat, board polls, agent-run lists, and the audit log. Keep client rules locked down — the browser does not talk to Firestore; Cloud Run does via the runtime service account.
5. Enable APIs and grant the Cloud Run service account Firestore access:
   ```bash
   gcloud services enable firestore.googleapis.com identitytoolkit.googleapis.com
   gcloud projects add-iam-policy-binding "$GOOGLE_PROJECT_ID" \
     --member="serviceAccount:$GOOGLE_SERVICE_ACCOUNT_EMAIL" \
     --role="roles/datastore.user"
   ```
   On Cloud Run, Firebase Admin uses ADC — you do not need `FIREBASE_SERVICE_ACCOUNT_JSON`.
6. Set in `.env`, then `./deploy.sh`:
   ```bash
   CHAT_ENABLED=true
   CHAT_AUTH_MODE=firebase
   CHAT_STORAGE_MODE=firestore
   CHAT_ALLOWED_EMAILS=you@example.com
   CHAT_ADMIN_EMAILS=you@example.com
   FIREBASE_PROJECT_ID=acme-bigas
   FIREBASE_WEB_API_KEY=your_web_api_key
   VITE_FIREBASE_API_KEY=your_web_api_key
   VITE_FIREBASE_AUTH_DOMAIN=acme-bigas.firebaseapp.com
   VITE_FIREBASE_PROJECT_ID=acme-bigas
   ```
   `VITE_*` must be in `.env` at deploy time (baked into the frontend image). The Firebase web API key is a public client key; keep it in `.env` (and optionally Secret Manager as `FIREBASE_WEB_API_KEY`, matching the env var name). If Firestore is missing or the SA lacks `datastore.user`, the app falls back to in-memory storage and chat history is lost when Cloud Run scales to zero.

**Self-hosted VPS (local password, no Firebase)**

For a standalone server without Firebase/GCP auth:

1. Set durable storage (SQLite is the default when `BIGAS_STORAGE=sqlite` and `BIGAS_DATA_DIR` points at a writable path).
2. In `.env`:
   ```bash
   CHAT_ENABLED=true
   CHAT_AUTH_MODE=local
   CHAT_ADMIN_EMAILS=you@example.com
   BIGAS_SESSION_SECRET=   # generate: python -c "import secrets; print(secrets.token_urlsafe(32))"
   BIGAS_STORAGE=sqlite
   BIGAS_DATA_DIR=./data
   ```
3. Bootstrap the first owner password on the server (stdin is hidden):
   ```bash
   python -m bigas auth set-password you@example.com
   ```
4. Build the UI and start the app (`python run_core.py` or your process manager). Sign in at `/login` with that email and password.

Sessions are server-side (`auth_sessions` in storage), with an HttpOnly cookie and CSRF protection on cookie-authenticated writes. The cookie is marked `Secure` on Cloud Run, when `BIGAS_ENV` is not `local` or `test`, and whenever the request is HTTPS (`X-Forwarded-Proto: https` behind a reverse proxy). The browser keeps that cookie and does not store the session token in `localStorage`. Expired sessions and stale login rate-limit rows are deleted daily (`POST /tasks/auth/prune-expired`, scheduler access key). Magic-link email sign-in can be added later when SMTP is configured.

**Recommended production security**

The login page has no “create account” button, but that is not enough on its own. Any valid Firebase user can use chat, and chat agents call the same tools as Discord/cron (Jira, GitHub, GA4). `CHAT_ADMIN_EMAILS` only gates agent settings, not chat access. Authorized domains only control where the Google popup may run, not which Google accounts can sign in.

1. **Email allowlist** — set `CHAT_ALLOWED_EMAILS` to the addresses that may use chat (falls back to `CHAT_ADMIN_EMAILS` if unset). Unknown accounts get 403 even with a valid Firebase token.
2. **Disable public signup** — Firebase Console → Authentication → Settings → User actions → turn off **Enable create (sign-up)**. Otherwise anyone can create an Email/Password user via the Identity Toolkit API using the public web API key from `GET /api/auth/config`.
3. **Google sign-in** — keep **Continue with Google** only if the allowlist is in place. If you only log in with Email/Password, disable the Google provider in Authentication → Sign-in method.
4. **2FA on your Google account** — protects *your* mailbox/password; it does not stop other Google accounts. Rely on the allowlist for that.

### Chat API (authenticated)

| Endpoint | Description |
|---|---|
| `GET /api/auth/config` | Public auth config for the SPA (mode, Firebase keys when used, modules) |
| `GET /api/auth/mode` | Auth mode summary (`local`, `firebase`, or `dev`) |
| `POST /api/auth/login` | Local mode: email + password → session cookie and bearer token |
| `POST /api/auth/logout` | Local mode: revoke session |
| `GET /api/auth/session` | Local mode: current cookie session and CSRF token |
| `POST /api/auth/verify` | Verify token; upsert user profile |
| `GET /api/agents` | List agents and icons |
| `PUT /api/agents/<id>` | Update agent name and goals |
| `POST /api/chat/threads` | Create thread (`agent_id`: chief, marketing, product, cto, cfo, devops) |
| `GET /api/chat/threads` | List the user's threads (`last_incoming_at` / `last_message_role` used for unread dots) |
| `GET/POST /api/chat/threads/<id>/messages` | Fetch the last hour (`?since=` polls newer messages, `?latest=5` loads the five newest) / send message |
| `POST /api/chat/callback` | Sub-agents report async completion (`X-Bigas-Chat-Callback` header) |
| `GET /api/feed` | Activity feed (Discord mirror) |
| `POST /mcp/tools/cleanup_old_activity` | Delete activity events and chat messages older than 7 days (Cloud Scheduler) |

Sub-agents can call `POST /api/chat/callback` with `{thread_id, content, agent_id}` when a delegated task finishes asynchronously.

---
