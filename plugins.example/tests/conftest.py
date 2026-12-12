"""pytest setup for plugins.example tests."""
from __future__ import annotations

import sys
from pathlib import Path

_plugins_root = Path(__file__).resolve().parent.parent
_root = str(_plugins_root)
if _root not in sys.path:
    sys.path.insert(0, _root)