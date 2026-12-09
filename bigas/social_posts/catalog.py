"""Load version-controlled post catalogs from the repo."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Optional

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CATALOG_DIR = _REPO_ROOT / "data" / "social_post_catalogs"
# Slug only: rejects "..", slashes, and any other path segments.
_SERIES_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def valid_series_name(series: str) -> bool:
    return bool(_SERIES_RE.fullmatch((series or "").strip()))


def load_catalog(series: str) -> Optional[Dict[str, Any]]:
    name = (series or "").strip()
    if not valid_series_name(name):
        return None
    path = _CATALOG_DIR / f"{name}.json"
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        return None
    return data