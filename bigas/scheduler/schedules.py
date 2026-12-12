"""Load manifest schedules for active modules."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, Optional, Tuple

from bigas.modules.registry import assign_schedule_job_ids, get_schedule_declarations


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
    decls = list(get_schedule_declarations(active_modules))
    job_ids = assign_schedule_job_ids(decls)
    rows: list[RunnableSchedule] = []
    for (module_name, decl), job_id in zip(decls, job_ids):
        body = dict(decl.body) if decl.body is not None else None
        rows.append(
            RunnableSchedule(
                job_id=job_id,
                module_name=module_name,
                path=decl.path,
                cron=decl.cron,
                body=body,
            )
        )
    return tuple(rows)