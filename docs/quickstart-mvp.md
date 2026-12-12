## MVP Quickstart (under 5 minutes)

Try Bigas locally with **only an LLM API key** — no Google Cloud, Firebase, or Discord required.

**Blog-style walkthrough (fork → local MVP):** [docs/tutorial-set-up-a-virtual-ai-team.md](docs/tutorial-set-up-a-virtual-ai-team.md)

```bash
git clone https://github.com/mckort/bigas.git
cd bigas
python scripts/setup.py          # interactive wizard → writes .env
docker compose up --build        # or: pip install -r requirements.txt && python run_core.py
```

Open **http://localhost:8080**, sign in with any email and dev token **`bigas-dev-token`**. You land on the cockpit; chat is at `/chat`.

The setup wizard configures:

| Setting | Value | Why |
|---|---|---|
| `CHAT_STORAGE_MODE` | `memory` | No Firestore — chat history stays in-process |
| `CHAT_AUTH_MODE` | `dev` | No Firebase — use the dev token above |
| `CHAT_ENABLED` | `true` | Web app: cockpit at `/`, chat at `/chat` |
| LLM key | Gemini or OpenAI | Required — powers all agents |

Optional integrations are offered during setup; skip them to explore the cockpit, chat and `/board` first. The **native Kanban board is the default** — Jira is never required. Re-run `python scripts/setup.py` anytime, or add keys by hand, following [module capabilities](reference/module-capabilities.md).

**Without Docker:** after `python scripts/setup.py`, build the frontend once (`cd frontend && npm install && npm run build && cd ..`), then `python run_core.py`.

For production, see [deploy guides](deploy/cloud-run.md).

---
