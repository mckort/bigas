"""``python -m bigas`` — setup status, modules, and doctor."""
from __future__ import annotations

import sys

from bigas.cli.main import main

if __name__ == "__main__":
    raise SystemExit(main())