"""Commands: serve, relay, schedule, background, migrate, recover."""

import asyncio
import sys
from pathlib import Path

from dtps_kit.db import Database
from dtps_kit.jobs import Job, run_jobs
from dtps_kit.service import Resources, Service
from dtps_kit.settings import Settings
from pydantic import SecretStr

from reconciliation_service.api import router
from reconciliation_service.application import Reconciliation
from reconciliation_service.checks import Checks


class ReconciliationSettings(Settings):
    # The role may read the views of the schema `recon_v1` there, and nothing else
    ledger_database_url: SecretStr
    transaction_database_url: SecretStr


def configure(resources: Resources) -> None:
    settings = resources.settings
    assert isinstance(settings, ReconciliationSettings)  # noqa: S101
    ledger = Database(settings.ledger_database_url.get_secret_value(), 1)
    transactions = Database(settings.transaction_database_url.get_secret_value(), 1)
    resources.closing += [ledger.close, transactions.close]
    resources.extra["reconciliation"] = Reconciliation(resources.db, Checks(ledger, transactions))


async def schedule(resources: Resources, stop: asyncio.Event) -> None:
    cases: Reconciliation = resources.extra["reconciliation"]
    await run_jobs(resources.db, [Job("schedule", 300, cases.schedule), Job("reconcile", 1, cases.work)], stop)


async def recover(resources: Resources) -> None:
    """After a restore, before the system opens again (RB-06). Compares everything up to the restored time."""
    cases: Reconciliation = resources.extra["reconciliation"]
    run = await cases.request("RECOVERY")
    await cases.work()
    done = await cases.show(run.id)
    print(f"{done.status} {done.checks} {done.error or ''}")
    if done.status != "PASSED":
        sys.exit(1)


service = Service(
    "reconciliation-service",
    ReconciliationSettings,
    [router],
    Path(__file__).parent / "migrations",
    configure=configure,
    loops={"schedule": schedule},
    commands={"recover": recover},
)
