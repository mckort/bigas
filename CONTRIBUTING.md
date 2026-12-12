# Contributing to Bigas

First off, thank you for considering contributing to Bigas! It's people like you that make open source such a great community. We welcome any and all contributions.

For **architecture**, **service design**, and **API implementation details** (including ads caching, storage layout, and data flow), see [docs/architecture.md](docs/architecture.md).

## Fork to contribute

The first step to contributing is to fork the repository on GitHub:

[![Fork](https://img.shields.io/badge/Fork-Repo-blue?logo=github)](https://github.com/mckort/bigas/fork) [Fork Bigas on GitHub](https://github.com/mckort/bigas/fork)

Then clone your fork and add `upstream` so you can sync with the main project:

```bash
git clone https://github.com/<your-username>/bigas.git
cd bigas
git remote add upstream https://github.com/mckort/bigas.git
```

Create a feature branch from `main` before you change code:

```bash
git checkout main
git pull upstream main
git checkout -b feature/<short-description>
```

To run Bigas on your machine, use the [5-minute quickstart](README.md#try-it-in-5-minutes-only-an-llm-key) in the README (`python scripts/setup.py`, then `docker compose up --build`). For a fuller tour of the product, see [docs/tutorial-set-up-a-virtual-ai-team.md](docs/tutorial-set-up-a-virtual-ai-team.md).

When you use **git worktrees** or keep a local **`bigas-core-archive/`** (or similar) copy for experiments, create those directories **next to** the clone, not inside the repo root. Nested copies confuse tooling and automated agents.

If you are keeping a **private fork** with custom MCP tools or proprietary integrations, see [Fork to add custom tools and integrations](docs/agent-gateway.md#fork-to-add-custom-tools-and-integrations) in the agent gateway docs (tool wiring and staying in sync with upstream).

## How Can I Contribute?

There are many ways to contribute, from writing tutorials or blog posts, improving the documentation, submitting bug reports and feature requests or writing code which can be incorporated into Bigas itself.

A great place to start is our [GitHub Project Board](https://github.com/users/mckort/projects/1). You can find issues that are ready for development, planned features, and bugs that need fixing. Look for issues tagged with `help wanted` or `good first issue`.

### Reporting Bugs

If you find a bug, please open an issue on GitHub. Please include as much information as possible, including:
- A clear and descriptive title
- A detailed description of the bug
- Steps to reproduce the bug
- Any relevant error messages or logs

### Suggesting Enhancements

If you have an idea for a new feature or an enhancement to an existing one, please open an issue on GitHub. Please include:
- A clear and descriptive title
- A detailed description of the enhancement
- Any mockups or examples that might help illustrate your idea

### Submitting Pull Requests

1. Ensure you have forked the repo and created a feature branch from `main` as described in [Fork to contribute](#fork-to-contribute).
2. If you've added code that should be tested, add tests.
3. If you've changed APIs, update the documentation.
4. Ensure the test suite passes locally: `python -m pytest tests/ -q`.
5. CI must be green before merge. The **CI** workflow runs pytest, `pip-audit`, frontend build, and `npm audit` on every pull request and push to `main`.
6. Make sure your code lints.
7. Issue that pull request!

## Adding New Data Providers

See **[docs/extending.md](docs/extending.md)** for modules, plugins, and the provider layout. Summary:

Bigas supports a **provider-based architecture** so you can add new finance, ads, analytics, or notification sources by dropping a single file into `bigas/providers/...` without changing existing code.

### Provider basics

- **Finance providers**: implement `FinanceProvider` in `bigas/providers/finance/base.py`
- **Ads providers**: implement `AdsProvider` in `bigas/providers/ads/base.py`
- **Analytics providers**: implement `AnalyticsProvider` in `bigas/providers/analytics/base.py`
- **Notification channels**: implement `NotificationChannel` in `bigas/providers/notifications/base.py` (Discord, X, …)
- **Usage / cost sources**: implement `UsageProvider` in `bigas/providers/usage/base.py`, then list the `name` in `BIGAS_USAGE_PROVIDERS` (see [docs/extending.md](docs/extending.md) and [docs/architecture.md](docs/architecture.md))

Each concrete provider:

- Declares a short `name` (e.g. `quickbooks`, `tiktok`)
- Implements `display_name`
- Implements `is_configured() @classmethod` to check required env vars
- Implements the domain methods (e.g. `get_revenue`, `get_campaign_performance`, `send`)

The global registry in `bigas/registry.py`:

- Discovers providers under `bigas/providers/**` at startup
- Instantiates only those where `is_configured()` returns `True`
- Exposes active providers via `GET /mcp/providers`

A new MCP tool is not picked up from `@register_tool` alone: `combined_manifest()` does not read `_TOOL_REGISTRY` today. You still need a blueprint route and a matching entry in that area’s `get_manifest()`. For the full pattern (including fork-only tools), see [Fork to add custom tools and integrations](docs/agent-gateway.md#fork-to-add-custom-tools-and-integrations).

### Example: QuickBooks finance provider

To add QuickBooks as a finance provider (see [docs/extending.md](docs/extending.md) and the archived [docs/archive/DESIGN_SPEC.md](docs/archive/DESIGN_SPEC.md) for the full example):

1. **Create the provider file**

   Add `bigas/providers/finance/quickbooks.py`:

   ```python
   import os
   import requests
   from typing import List
   from bigas.providers.finance.base import FinanceProvider, PeriodSummary, Transaction


   class QuickBooksProvider(FinanceProvider):
       name = "quickbooks"
       display_name = "QuickBooks Online"

       @classmethod
       def is_configured(cls) -> bool:
           return all(
               [
                   os.getenv("QUICKBOOKS_CLIENT_ID"),
                   os.getenv("QUICKBOOKS_CLIENT_SECRET"),
                   os.getenv("QUICKBOOKS_REFRESH_TOKEN"),
                   os.getenv("QUICKBOOKS_REALM_ID"),
               ]
           )

       # Implement get_revenue, get_expenses, get_transactions
       # using the QuickBooks API and return PeriodSummary/Transaction objects.
   ```

2. **Configure environment variables**

   In your `.env` or secret manager:

   ```bash
   QUICKBOOKS_CLIENT_ID=your_client_id
   QUICKBOOKS_CLIENT_SECRET=your_client_secret
   QUICKBOOKS_REFRESH_TOKEN=your_refresh_token
   QUICKBOOKS_REALM_ID=your_realm_id
   ```

3. **Restart Bigas**

- On startup, `registry.discover()` finds `QuickBooksProvider`
- `is_configured()` gates activation on the four env vars
- `GET /mcp/providers` will now include:

  ```json
  {
    "finance": ["quickbooks"],
    "ads": [...],
    "analytics": [...],
    "notifications": [...]
  }
  ```

If you remove or unset the QuickBooks env vars and restart, the provider silently disappears from `/mcp/providers` without affecting any other tools.

## Code of Conduct

### Our Pledge

In the interest of fostering an open and welcoming environment, we as contributors and maintainers pledge to making participation in our project and our community a harassment-free experience for everyone, regardless of age, body size, disability, ethnicity, sex characteristics, gender identity and expression, level of experience, education, socio-economic status, nationality, personal appearance, race, religion, or sexual identity and orientation.

### Our Standards

Examples of behavior that contributes to creating a positive environment include:
- Using welcoming and inclusive language
- Being respectful of differing viewpoints and experiences
- Gracefully accepting constructive criticism
- Focusing on what is best for the community
- Showing empathy towards other community members

Examples of unacceptable behavior by participants include:
- The use of sexualized language or imagery and unwelcome sexual attention or advances
- Trolling, insulting/derogatory comments, and personal or political attacks
- Public or private harassment
- Publishing others' private information, such as a physical or electronic address, without explicit permission
- Other conduct which could reasonably be considered inappropriate in a professional setting

### Our Responsibilities

Project maintainers are responsible for clarifying the standards of acceptable behavior and are expected to take appropriate and fair corrective action in response to any instances of unacceptable behavior.

Project maintainers have the right and responsibility to remove, edit, or reject comments, commits, code, wiki edits, issues, and other contributions that are not aligned to this Code of Conduct, or to ban temporarily or permanently any contributor for other behaviors that they deem inappropriate, threatening, offensive, or harmful.

### Scope

This Code of Conduct applies both within project spaces and in public spaces when an individual is representing the project or its community.

### Enforcement

Instances of abusive, harassing, or otherwise unacceptable behavior may be reported by contacting the project team at [INSERT CONTACT METHOD]. All complaints will be reviewed and investigated and will result in a response that is deemed necessary and appropriate to the circumstances. The project team is obligated to maintain confidentiality with regard to the reporter of an incident.

### Attribution

This Code of Conduct is adapted from the [Contributor Covenant](https://www.contributor-covenant.org), version 2.0, available at https://www.contributor-covenant.org/version/2/0/code_of_conduct.html. 