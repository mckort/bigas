# Local development

**Recommended:** [quickstart-mvp.md](quickstart-mvp.md) (`python scripts/setup.py` + `docker compose up`).

Manual setup:

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt

cd frontend && npm install && npm run build && cd ..

python scripts/setup.py
# or: cp env.example .env   # then set GEMINI_API_KEY or OPENAI_API_KEY

python run_core.py
# http://localhost:8080 — dev token from CHAT_DEV_TOKEN (setup.py writes bigas-dev-token)
```

Dev chat uses `CHAT_AUTH_MODE=dev` and in-memory or SQLite storage unless you point at Firestore.

```bash
python -m pytest tests/ -q
python scripts/bigas_doctor.py --offline
python -m bigas setup status --json
```

AI agents: [AGENTS.md](../AGENTS.md). API schema when deployed: `https://your-host/openapi.json`.