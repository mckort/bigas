# Private Bigas plugins (example)

Copy these folders into a private checkout of [mckort/bigas-plugins](https://github.com/mckort/bigas-plugins), or symlink them as `./plugins` while developing Bigas locally.

Each subdirectory is one plugin module:

| Folder | `module.yaml` name | Purpose |
|--------|-------------------|---------|
| `gpw_staging/` | `gpw_staging` | GPW staging rehearsal pipeline |
| `passorfund_blog/` | `passorfund_blog` | Pass or Fund case blog job |
| `vfa_eval/` | `vfa_eval` | `vfa-living-analysis` eval pack + schedule |

Production (`bigas.me`) clones `mckort/bigas-plugins` into `./plugins` at deploy time (`BIGAS_PLUGINS_REPO`). Local open-source installs omit `plugins/` and start without these capabilities.

See [docs/extending.md](../docs/extending.md).