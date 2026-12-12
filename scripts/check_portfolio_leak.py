#!/usr/bin/env python3
"""Fail if proprietary portfolio literals appear under bigas/ or eval/."""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATTERN = re.compile(
    r"\b(VFA|GPWW|GPW-PROD|FRI|POF|AURA|FYDA|MYL|015106-B9A502-8317B4)\b"
)
SCAN_DIRS = [ROOT / "bigas", ROOT / "eval"]


def main() -> int:
    hits: list[str] = []
    for base in SCAN_DIRS:
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix in {".pyc", ".png", ".jpg", ".woff", ".woff2"}:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for lineno, line in enumerate(text.splitlines(), start=1):
                if PATTERN.search(line):
                    hits.append(f"{path.relative_to(ROOT)}:{lineno}:{line.strip()[:120]}")
    if hits:
        print("Portfolio leak check failed — banned literals found:", file=sys.stderr)
        for row in hits:
            print(row, file=sys.stderr)
        return 1
    print("Portfolio leak check passed (0 matches).")
    return 0


if __name__ == "__main__":
    sys.exit(main())