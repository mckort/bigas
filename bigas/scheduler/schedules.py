"""Load manifest schedules for active modules."""
from __future__ import annotations

from dataclasses import dataclass
from typing import AbstractSet, Dict, Iterable, Optional, Tuple

from bigas.modules.registry import get_schedule_declarations, schedule_job_id


@dataclass(frozen=True)
class RunnableSchedule:
    job_id: str
    module_name: str
    path: str
    cron: str
    body: Optional[Dict]


def runnable_schedules_for_modules(
    active_modules: Iterable[str],
) -> Tuple[RunnableSchedule, ...]:
    rows: list[RunnableSchedule] = []
    for module_name, decl in get_schedule_declarations(active_modules):
        body = dict(decl.body) if decl.body is not None else None
        rows.append(
            RunnableSchedule(
                job_id=schedule_job_id(module_name, decl.path),
                module_name=module_name,
                path=decl.path,
                cron=decl.cron,
                body=body,
            )
        )
    return tuple(rows)