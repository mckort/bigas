# Set up Bigas with an AI agent

This page is a **compatibility stub**. The full procedure lives in **[docs/setup/PLAYBOOK.md](setup/PLAYBOOK.md)**.

If you were sent here from an older link:

| Topic | Where |
|---|---|
| Full setup decision tree, CLI loops, troubleshooting | [setup/PLAYBOOK.md](setup/PLAYBOOK.md) |
| Release models (development / production / staging) | [setup/PLAYBOOK.md#4-release-models](setup/PLAYBOOK.md#4-release-models) |
| Add another GitHub project | [setup/PLAYBOOK.md#add-a-project-checklist](setup/PLAYBOOK.md#add-a-project-checklist) |
| Connect one repo (tables) | [setup/connect-github-repo.md](setup/connect-github-repo.md) |
| Coding agents in this repository | [AGENTS.md](../AGENTS.md) |

Quick validation:

```bash
python -m bigas setup status --json
python scripts/bigas_doctor.py --json
```