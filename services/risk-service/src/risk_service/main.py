"""Commands: serve, relay, consume, schedule, background, migrate."""

import asyncio
from pathlib import Path

from dtps_kit.jobs import Job, run_jobs
from dtps_kit.service import Resources, Service
from dtps_kit.settings import Settings

from risk_service.api import router
from risk_service.application import Risk
from risk_service.messaging import SUBSCRIPTION


def configure(resources: Resources) -> None:
    resources.extra["risk"] = Risk(resources.db)


async def schedule(resources: Resources, stop: asyncio.Event) -> None:
    risk: Risk = resources.extra["risk"]
    await run_jobs(resources.db, [Job("rescore", 15, risk.rescore), Job("clean", 3600, risk.clean)], stop)


service = Service(
    "risk-service",
    Settings,
    [router],
    Path(__file__).parent / "migrations",
    configure=configure,
    subscriptions=[SUBSCRIPTION],
    loops={"schedule": schedule},
)
