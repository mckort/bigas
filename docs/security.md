# Security

- Never commit `.env` or service account JSON — both are in `.gitignore`.
- **Access control:** Bigas defaults to `BIGAS_ACCESS_MODE=restricted` on Cloud Run and whenever `BIGAS_ENV` is not `local`. Only local setup (`python scripts/setup.py`, which writes `BIGAS_ENV=local`) defaults to open mode without an explicit override. `deploy.sh` refuses to deploy unless `BIGAS_ACCESS_MODE=restricted` and `BIGAS_ACCESS_KEYS` are set. Pass keys in `X-Bigas-Access-Key` or `Authorization: Bearer` headers only — query-string keys are rejected.
- Service accounts should use minimal required IAM roles (see [deploy/cloud-run.md](deploy/cloud-run.md)).
- All external communication is HTTPS.
- **Outside agent gateway:** per-agent levels, caps, and approval budget — [agent-gateway.md](agent-gateway.md).
- **Webhooks:** use shared secrets (`X-Bigas-Webhook-Secret`, GitHub HMAC, …) — see `env.example`.
- **Persistence:** default **SQLite** under `BIGAS_DATA_DIR`. Cloud Run uses `BIGAS_STORAGE=firestore`. Misconfigured Firestore fails startup. Migrate with `python scripts/storage_sync.py`.
- **API errors:** short generic HTTP messages; details are server-side logs.

Before a **public URL**, complete the hardening checklist in [setup/PLAYBOOK.md](setup/PLAYBOOK.md#security-before-public-url).