# Eval packs

Drop a YAML pack. Bigas runs the models. A pack may fetch a public URL and optionally web-search on a step. That is Bigas-side research, not an API in your product.

`okr-goal-loop` runs the production OKR tool loop against a frozen Acme Shop snapshot (no live GA4 or board). Baseline is `gemini:gemini-3.8-flash`.

Instance-specific packs (for example VC Field Assistant living analysis) live in private plugins under `BIGAS_PLUGINS_PATH`; see [docs/extending.md](../docs/extending.md).

```bash
python scripts/run_eval.py --pack okr-goal-loop --dry-run
```

Minimal third-party pack: `id`, `fixture.input` or `fixture.url`, and `steps[].prompt`. `research` and `prompt_from` are optional.
