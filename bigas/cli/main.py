"""CLI entry: ``python -m bigas setup|modules|doctor``."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _default_env_path() -> Path:
    return REPO_ROOT / ".env"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m bigas",
        description="Setup status, module toggles, and per-module doctor checks.",
    )
    parser.add_argument(
        "--env",
        dest="env_path",
        type=Path,
        default=None,
        help="Path to .env (default: .env in the repo root)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    setup = sub.add_parser("setup", help="Installation inspection")
    setup_sub = setup.add_subparsers(dest="setup_cmd", required=True)
    p_status = setup_sub.add_parser("status", help="Report configured modules and next step")
    p_status.add_argument("--json", action="store_true")

    mod = sub.add_parser("modules", help="Enable or disable capability modules")
    mod_sub = mod.add_subparsers(dest="modules_cmd", required=True)
    p_list = mod_sub.add_parser("list", help="List known modules and active state")
    p_list.add_argument("--json", action="store_true")
    p_enable = mod_sub.add_parser("enable", help="Activate a module in BIGAS_MODULES")
    p_enable.add_argument("name")
    p_enable.add_argument("--dry-run", action="store_true")
    p_disable = mod_sub.add_parser("disable", help="Deactivate a module in BIGAS_MODULES")
    p_disable.add_argument("name")
    p_disable.add_argument("--dry-run", action="store_true")

    doc = sub.add_parser("doctor", help="Health checks (see also scripts/bigas_doctor.py)")
    doc.add_argument("--json", action="store_true")
    doc.add_argument("--offline", action="store_true", help="Skip GitHub API checks")
    doc.add_argument("--module", metavar="NAME", help="Run checks for one module only")

    auth = sub.add_parser("auth", help="Owner password management (CHAT_AUTH_MODE=local)")
    auth_sub = auth.add_subparsers(dest="auth_cmd", required=True)
    p_set_pw = auth_sub.add_parser("set-password", help="Set or reset an owner password")
    p_set_pw.add_argument("email")

    args = parser.parse_args(argv)
    env_path = args.env_path or _default_env_path()

    if args.command == "setup":
        if args.setup_cmd != "status":
            parser.error("unknown setup subcommand")
        from bigas.cli.status import run_status

        from dotenv import load_dotenv

        if env_path.is_file():
            load_dotenv(env_path, override=True)
        return run_status(env_path=env_path, as_json=args.json)

    if args.command == "modules":
        from bigas.cli import modules_cmd

        if args.modules_cmd == "list":
            return modules_cmd.run_modules_list(env_path=env_path, as_json=args.json)
        if args.modules_cmd == "enable":
            return modules_cmd.run_modules_enable(
                env_path=env_path, name=args.name, dry_run=args.dry_run
            )
        if args.modules_cmd == "disable":
            return modules_cmd.run_modules_disable(
                env_path=env_path, name=args.name, dry_run=args.dry_run
            )
        parser.error("unknown modules subcommand")

    if args.command == "auth":
        from dotenv import load_dotenv

        if env_path.is_file():
            load_dotenv(env_path, override=True)
        from bigas.auth.cli import run_set_password

        if args.auth_cmd == "set-password":
            return run_set_password(args.email)
        parser.error("unknown auth subcommand")

    if args.command == "doctor":
        from bigas.doctor import run_cli

        return run_cli(
            env_file=env_path,
            as_json=args.json,
            offline=args.offline,
            module=args.module,
        )

    parser.error(f"unknown command {args.command!r}")
    return 2


if __name__ == "__main__":
    sys.exit(main())