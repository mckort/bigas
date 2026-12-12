# Extending Bigas: modules, providers, and plugins

Bigas separates **what ships in the open-source repo** from **what a single deployment wires up**.

## Modules (first-party)

Shipped under `bigas/modules/<name>/module.yaml`. Each manifest declares:

- `blueprints` — Flask blueprints registered when the module is active
- `tools` — MCP tool names owned by the module
- `schedules` — Cloud Scheduler paths and cron rows
- `env` — variables documented in `env.example`
- `requires` — other modules that must load first

Enable modules with `BIGAS_MODULES` (unset = all). The registry loads manifests from `bigas/modules/` at startup.

## Providers (integrations)

Under `bigas/providers/`: LLM vendors, Git host clients, issue trackers, analytics APIs, and similar shared clients. Providers are libraries core and modules import; they do not have their own `module.yaml`.

## Plugins (private / instance-specific)

**Plugins** are optional packages outside AGPL core: customer pipelines, proprietary eval packs, or jobs that should not live in the public tree.

### Layout

```text
plugins/                 # or path from BIGAS_PLUGINS_PATH
  my_plugin/
    module.yaml          # same schema as bigas/modules/*
    __init__.py
    ...                  # Python package named after the folder
```

At startup Bigas:

1. Resolves `BIGAS_PLUGINS_PATH` (env) or `./plugins` when that directory exists
2. Prepends it to `sys.path` (`sys.path.insert(0, ...)`)
3. Merges each subdirectory’s `module.yaml` into the module registry (same validation, `BIGAS_MODULES` gating, tool uniqueness, and dependency graph as core modules)

If the path is missing or empty, startup continues with no errors.

### Local development

Copy example plugins into the placeholder directory, or replace that directory with a symlink. `plugins/` is tracked and only contains `.gitkeep`. `ln -sfn` onto that existing directory nests the link inside it (`plugins/plugins.example`) instead of replacing `plugins/`.

```bash
cp -a plugins.example/* plugins/
# or:
rm -rf plugins && ln -sfn "$(pwd)/plugins.example" plugins
```

List manifests:

```bash
python -m bigas.plugins
```

### Production deploy

`bigas.me` clones the private repo **`mckort/bigas-plugins`** into `./plugins` before `docker build`:

| Variable | Purpose |
|----------|---------|
| `BIGAS_PLUGINS_PATH` | Runtime path inside the container (default `./plugins`) |
| `BIGAS_PLUGINS_REPO` | `owner/repo` for `deploy.sh` local clone |
| `BIGAS_PLUGINS_REF` | Git ref (default `main`) |
| `BIGAS_PLUGINS_TOKEN` | GitHub Actions secret (read-only PAT) for the private repo |

Core keeps reference copies under `plugins.example/` for bootstrapping the private repository.

### Eval packs in plugins

Plugins may ship YAML under `<plugin>/packs/`. Those directories are appended to eval pack search paths automatically. Generic packs remain in `eval/` (for example `okr-goal-loop`).

## Scaffold checklist

1. Create `plugins/<name>/` with `name` matching `module.yaml` `name`
2. Declare `requires` for modules you depend on (`development`, `marketing`, `eval`, …)
3. Register routes via `blueprints` and MCP tools via manifest `tools` + `get_manifest()` on the blueprint module when needed
4. Add schedules for Cloud Scheduler paths your blueprint exposes
5. Verify with `python -m bigas.modules.registry --validate` (core modules only) and `python -m bigas.plugins`

See also [architecture.md](architecture.md) and [agent-gateway.md](agent-gateway.md) for tool tiers on outside-agent tools declared in plugin manifests.