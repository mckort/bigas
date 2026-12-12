"""``python -m bigas.plugins`` — list discovered plugin manifests."""
from __future__ import annotations

import argparse
import sys

from bigas.modules.registry import ManifestValidationError, load_manifest
from bigas.plugins.loader import list_plugin_manifest_dirs, resolve_plugins_path


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List Bigas private plugins")
    parser.parse_args(argv)
    root = resolve_plugins_path()
    if root is None:
        print("No plugins directory (set BIGAS_PLUGINS_PATH or create ./plugins)")
        return 0
    print(f"plugins path: {root}")
    failed = 0
    for directory in list_plugin_manifest_dirs():
        manifest_path = directory / "module.yaml"
        try:
            manifest = load_manifest(manifest_path)
        except ManifestValidationError as exc:
            print(f"  {directory.name}: INVALID — {exc}", file=sys.stderr)
            failed += 1
            continue
        print(
            f"  {manifest.name}: {manifest.title} "
            f"(tools={len(manifest.tools)}, blueprints={len(manifest.blueprints)})"
        )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(_cli())