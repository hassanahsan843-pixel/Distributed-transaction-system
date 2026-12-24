"""Commands: serve, relay, consume, saga, schedule, migrate."""

import asyncio
from pathlib import Path

from dtps_kit.jobs import Job, run_jobs
from dtps_kit.service import Resources, Service
from dtps_kit.settings import Settings
from pydantic import Field

from transaction_service.api import router
from transaction_service.application import Transactions
from transaction_service.messaging import HANDLERS, TOPICS
from transaction_service.saga import Clients, Orchestrator, Worker


class TransactionSettings(Settings):
    account_url: str = "http://account:8000"
    ledger_url: str = "http://ledger:8000"
    risk_url: str = "http://risk:8000"
    transfers_per_minute: int = Field(default=30, ge=1)
    max_open_transactions: int = Field(default=5000, ge=1)
    # Workflows at once in the API process, which starts new transfers without waiting. 0 leaves them to `saga`
    api_workers: int = Field(default=16, ge=0)
    saga_workers: int = Field(default=32, ge=1)


def settings_of(resources: Resources) -> TransactionSettings:
    assert isinstance(resources.settings, TransactionSettings)  # noqa: S101
    return resources.settings


def configure(resources: Resources) -> None:
    settings = settings_of(resources)
    clients = Clients(
        resources.client("account-service", settings.account_url),
        resources.client("ledger-service", settings.ledger_url),
        resources.client("risk-service", settings.risk_url),
    )
    orchestrator = Orchestrator(resources.db, clients)
    worker = Worker(resources.db, orchestrator, settings.api_workers or settings.saga_workers)
    resources.extra["orchestrator"], resources.extra["worker"] = orchestrator, worker
    resources.extra["transactions"] = Transactions(
        resources.db, clients, worker.wake.set, settings.max_open_transactions
    )


async def beside_api(resources: Resources, stop: asyncio.Event) -> None:
    if settings_of(resources).api_workers:
        await resources.extra["worker"].run(stop)


async def saga(resources: Resources, stop: asyncio.Event) -> None:
    worker = Worker(resources.db, resources.extra["orchestrator"], settings_of(resources).saga_workers)
    await worker.run(stop)


async def schedule(resources: Resources, stop: asyncio.Event) -> None:
    transactions: Transactions = resources.extra["transactions"]
    await run_jobs(
        resources.db,
        [Job("expire_transactions", 5, transactions.expire), Job("measure_oldest", 15, transactions.measure_oldest)],
        stop,
    )


service = Service(
    "transaction-service",
    TransactionSettings,
    [router],
    Path(__file__).parent / "migrations",
    configure=configure,
    topics=TOPICS,
    handlers=HANDLERS,
    loops={"saga": saga, "schedule": schedule},
    beside_api=beside_api,
)
