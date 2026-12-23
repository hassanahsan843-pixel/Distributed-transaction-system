"""Commands: serve, relay, consume, schedule, migrate."""

import asyncio
from pathlib import Path

from dtps_kit.jobs import Job, run_jobs
from dtps_kit.service import Resources, Service
from dtps_kit.settings import Settings

from ledger_service.api import router
from ledger_service.application import Ledger
from ledger_service.messaging import HANDLERS, TOPICS


def configure(resources: Resources) -> None:
    resources.extra["ledger"] = Ledger(resources.db)


async def schedule(resources: Resources, stop: asyncio.Event) -> None:
    ledger: Ledger = resources.extra["ledger"]
    await run_jobs(resources.db, [Job("expire_holds", 5, ledger.expire_holds)], stop)


service = Service(
    "ledger-service",
    Settings,
    [router],
    Path(__file__).parent / "migrations",
    configure=configure,
    topics=TOPICS,
    handlers=HANDLERS,
    loops={"schedule": schedule},
)
