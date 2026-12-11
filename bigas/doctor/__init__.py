"""Modular Bigas doctor (used by ``python -m bigas doctor`` and ``scripts/bigas_doctor.py``)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from bigas.doctor.modules_map import module_for_check
from bigas.modules.registry import load_all_manifests
from bigas.setup_check import run_checks

ICONS = {"ok": "✓", "warn": "!", "fail": "✗", "info": "·"}


def _attach_modules(checks: List[Dict[str, Any]]) -> None:
    for check in checks:
        check["module"] = module_for_check(
            check.get("id") or "", check.get("project") or ""
        )


def _filter_module(checks: List[Dict[str, Any]], module: str) -> List[Dict[str, Any]]:
    return [c for c in checks if c.get("module") == module]


def _summarize(checks: List[Dict[str, Any]]) -> Dict[str, int]:
    counts = {s: 0 for s in ("ok", "warn", "fail", "info")}
    for check in checks:
        status = check.get("status") or "fail"
        if status not in counts:
            status = "fail"
        counts[status] += 1
    return counts


def run_doctor_report(
    *,
    offline: bool = False,
    module: Optional[str] = None,
) -> Dict[str, Any]:
    if module is not None:
        module = module.strip()
        if module not in load_all_manifests():
            raise KeyError(module)

    report = run_checks(offline=offline)
    checks = report["checks"]
    _attach_modules(checks)
    if module is not None:
        checks = _filter_module(checks, module)

    counts = _summarize(checks)
    ok = counts["fail"] == 0
    return {
        "ok": ok,
        "counts": counts,
        "summary": {
            "passed": counts["ok"],
            "warnings": counts["warn"],
            "failed": counts["fail"],
        },
        "checks": checks,
        "projects": report.get("projects", []),
    }


def prepare_environment(env_file: Path) -> str:
    """Load env file if present; return path string for reports."""
    if env_file.is_file():
        from dotenv import load_dotenv

        load_dotenv(env_file, override=True)
    os.environ.setdefault(
        "CHAT_STORAGE_MODE", os.environ.get("CHAT_STORAGE_MODE") or "memory"
    )
    return str(env_file) if env_file.is_file() else ""


def doctor_exit_code(report: Dict[str, Any]) -> int:
    return 0 if report.get("ok") else 1


def print_human_report(report: Dict[str, Any]) -> None:
    print("Bigas doctor")
    current = None
    for check in report["checks"]:
        section = check.get("project") or "instance"
        if section != current:
            current = section
            print(f"\n[{section}]")
        status = check.get("status", "?")
        print(f"  {ICONS.get(status, '?')} {check.get('message', '')}")
        fix = check.get("fix") or ""
        if fix and status in ("fail", "warn", "info"):
            print(f"      fix: {fix}")
    c = report["counts"]
    print(f"\n{c['ok']} ok · {c['warn']} warnings · {c['fail']} failed")


def run_cli(
    *,
    env_file: Path,
    as_json: bool = False,
    offline: bool = False,
    module: Optional[str] = None,
) -> int:
    env_path_note = prepare_environment(env_file)
    try:
        report = run_doctor_report(offline=offline, module=module)
    except KeyError as exc:
        bad = exc.args[0] if exc.args else module
        msg = f"Unknown module {bad!r}."
        print(msg, file=sys.stderr)
        if as_json:
            print(json.dumps({"ok": False, "error": msg, "checks": []}))
        return 2
    report["env_file"] = env_path_note

    if as_json:
        print(json.dumps(report, indent=2))
    else:
        if not env_file.is_file():
            print(f"! {env_file} not found; using the current environment only.\n")
        print_human_report(report)
    return doctor_exit_code(report)