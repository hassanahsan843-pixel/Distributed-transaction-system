"""Repeats jobs in the background. Only one process of a service does it at a time (Blueprint 6.11)."""

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from prometheus_client import Counter
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from dtps_kit.db import Database

log = logging.getLogger(__name__)
RUNS = Counter("job_runs_total", "Runs of scheduled jobs", ["job", "result"])
LOCK = 7302


@dataclass
class Job:
    name: str
    seconds: float
    run: Callable[[], Awaitable[int]]
    due: float = field(default=0, compare=False)


async def _run_due(jobs: Sequence[Job]) -> None:
    for job in jobs:
        if time.monotonic() < job.due:
            continue
        try:
            count = await job.run()
            RUNS.labels(job.name, "ok").inc()
            if count:
                log.info("job finished", extra={"step": job.name, "count": count})
        except Exception:
            RUNS.labels(job.name, "failed").inc()
            log.exception("job failed", extra={"step": job.name})
        job.due = time.monotonic() + job.seconds


async def run_jobs(database: Database, jobs: Sequence[Job], stop: asyncio.Event) -> None:
    """The lock belongs to a connection of its own. If it is lost, the lock is taken again before the next run."""
    while not stop.is_set():
        with contextlib.suppress(SQLAlchemyError):
            async with database.engine.connect() as raw:
                connection = await raw.execution_options(isolation_level="AUTOCOMMIT")
                while not stop.is_set():
                    if await connection.scalar(text("SELECT pg_try_advisory_lock(:lock)"), {"lock": LOCK}):
                        await _run_due(jobs)
                        await connection.execute(text("SELECT pg_advisory_unlock(:lock)"), {"lock": LOCK})
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop.wait(), min(1, *(job.seconds for job in jobs), 1))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), 1)
