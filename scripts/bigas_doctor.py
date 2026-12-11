#!/usr/bin/env python3
"""Check a Bigas setup: the instance config and every connected GitHub repo.

Usage (from the repo root, after `pip install -r requirements.txt`):

    python scripts/bigas_doctor.py              # human-readable report
    python scripts/bigas_doctor.py --json       # machine-readable, for AI agents
    python scripts/bigas_doctor.py --offline    # config only, no GitHub calls
    python scripts/bigas_doctor.py --env-file deploy.env

Exit code 0 when nothing failed, 1 when at least one check failed.
Every failing or warning check carries a `fix`: a command or setting.
The procedure these checks verify is docs/agent-setup.md.
"""
from __future__ import annotations

import argparse
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")  # library deprecation noise would hide the report

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env-file", default=str(ROOT / ".env"), help="env file to load (default: .env)")
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--offline", action="store_true", help="skip GitHub API checks")
    parser.add_argument("--module", metavar="NAME", help="run checks for one module only")
    args = parser.parse_args()

    from bigas.doctor import run_cli

    env_file = Path(args.env_file)
    if not env_file.is_file() and not args.json:
        print(f"! {env_file} not found; using the current environment only.\n")

    return run_cli(
        env_file=env_file,
        as_json=args.json,
        offline=args.offline,
        module=args.module,
    )


if __name__ == "__main__":
    sys.exit(main())