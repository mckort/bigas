"""Load version-controlled post catalogs from the repo."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CATALOG_DIR = _REPO_ROOT / "data" / "social_post_catalogs"


def load_catalog(series: str) -> Optional[Dict[str, Any]]:
    name = (series or "").strip()
    if not name:
        return None
    path = _CATALOG_DIR / f"{name}.json"
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        return None
    return data