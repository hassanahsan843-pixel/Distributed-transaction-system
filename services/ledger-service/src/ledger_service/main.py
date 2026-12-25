"""Commands: serve, relay, consume, schedule, migrate, recalculate."""

import asyncio
import sys
from pathlib import Path

from dtps_kit.ids import encode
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


async def recalculate(resources: Resources) -> None:
    """Ends with 1 if a balance could not be corrected."""
    done = await resources.extra["ledger"].recalculate()
    for account, result in done:
        print(f"{encode('acc', account)}: {result}")
    print(f"{len(done)} balances differed")
    if any(result.startswith("NOT") for _, result in done):
        sys.exit(1)


service = Service(
    "ledger-service",
    Settings,
    [router],
    Path(__file__).parent / "migrations",
    configure=configure,
    topics=TOPICS,
    handlers=HANDLERS,
    loops={"schedule": schedule},
    commands={"recalculate": recalculate},
)
