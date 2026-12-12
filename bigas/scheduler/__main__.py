"""CLI: list manifest schedules or trigger one job via loopback HTTP."""
from __future__ import annotations

import argparse
import sys
from dataclasses import replace

from bigas.modules.active import get_active_modules
from bigas.scheduler.config import get_scheduler_mode, get_scheduler_timezone
from bigas.scheduler.lock import SchedulerLock
from bigas.scheduler.runner import SchedulerRunner
from bigas.scheduler.schedules import runnable_schedules_for_modules


class _ReadOnlyLock(SchedulerLock):
    """Lock stand-in for ``list``. Does not create the locks directory."""

    def acquire(self, job_id: str, bucket: str, *, ttl_seconds: int = 1800) -> bool:
        return False


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bigas internal scheduler helpers")
    sub = parser.add_subparsers(dest="command", required=True)

    list_parser = sub.add_parser("list", help="Show active manifest schedules")
    list_parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON",
    )

    run_parser = sub.add_parser("run", help="POST one schedule once (loopback)")
    run_parser.add_argument("job_id", help="Job id from list (e.g. bigas-monday-okr-pulse)")
    run_parser.add_argument(
        "--path",
        help="Override path (default: resolve job id from manifests)",
    )

    args = parser.parse_args(argv)
    active = get_active_modules()
    schedules = runnable_schedules_for_modules(active)
    if args.command == "list":
        mode = get_scheduler_mode()
        tz = get_scheduler_timezone()
        runner = SchedulerRunner(active_modules=active, lock=_ReadOnlyLock())
        next_runs = runner.next_runs()
        if args.json:
            import json

            payload = [
                {
                    "job_id": s.job_id,
                    "module": s.module_name,
                    "path": s.path,
                    "cron": s.cron,
                    "next_run": (
                        next_runs[s.job_id].isoformat() if s.job_id in next_runs else None
                    ),
                }
                for s in schedules
            ]
            print(json.dumps({"mode": mode, "timezone": str(tz), "schedules": payload}))
        else:
            print(f"BIGAS_SCHEDULER={mode} timezone={tz}")
            for s in schedules:
                nxt = next_runs.get(s.job_id)
                nxt_s = nxt.isoformat() if nxt else "(invalid cron)"
                print(f"{s.job_id}\t{s.cron}\t{s.path}\tnext={nxt_s}")
        return 0

    if args.command == "run":
        match = [s for s in schedules if s.job_id == args.job_id]
        if args.path:
            from bigas.scheduler.schedules import RunnableSchedule

            if match:
                item = replace(match[0], path=args.path)
            else:
                item = RunnableSchedule(
                    job_id=args.job_id,
                    module_name="manual",
                    path=args.path,
                    cron="* * * * *",
                    body={},
                )
        elif match:
            item = match[0]
        else:
            print(f"Unknown job_id {args.job_id!r}", file=sys.stderr)
            return 1
        runner = SchedulerRunner(active_modules=active)
        ok = runner._dispatch(item)  # noqa: SLF001 — intentional debug helper
        return 0 if ok else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli())