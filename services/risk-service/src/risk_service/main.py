"""Commands: serve, relay, consume, schedule, background, migrate."""

import asyncio
from pathlib import Path

from dtps_kit.jobs import Job, run_jobs
from dtps_kit.service import Resources, Service
from dtps_kit.settings import Settings

from risk_service.api import router
from risk_service.application import Risk
from risk_service.messaging import SUBSCRIPTION
from risk_service.registry import Registry


def configure(resources: Resources) -> None:
    resources.extra["registry"] = registry = Registry(resources.db)
    resources.extra["risk"] = Risk(resources.db, registry)


async def schedule(resources: Resources, stop: asyncio.Event) -> None:
    risk: Risk = resources.extra["risk"]
    registry: Registry = resources.extra["registry"]
    jobs = [
        Job("register-models", 60, registry.register),
        Job("rescore", 15, risk.rescore),
        Job("drift", 300, registry.measure_drift),
        Job("clean", 3600, risk.clean),
    ]
    await run_jobs(resources.db, jobs, stop)


service = Service(
    "risk-service",
    Settings,
    [router],
    Path(__file__).parent / "migrations",
    configure=configure,
    subscriptions=[SUBSCRIPTION],
    loops={"schedule": schedule},
)
