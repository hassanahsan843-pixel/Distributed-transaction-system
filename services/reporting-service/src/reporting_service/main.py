"""Commands: serve, relay, consume, schedule, background, migrate, rebuild, backfill, check, verify-audit."""

import asyncio
import logging
import sys
from pathlib import Path

from dtps_kit.jobs import Job, run_jobs
from dtps_kit.service import Resources, Service
from dtps_kit.settings import Settings
from dtps_kit.storage import Storage, StorageSettings

from reporting_service import audit_heads, audit_log, dead_letters, projections
from reporting_service.analytics import Analytics
from reporting_service.api import router
from reporting_service.application import Reports
from reporting_service.documents import Documents
from reporting_service.monitoring import Monitoring
from reporting_service.rebuild import rebuild

log = logging.getLogger(__name__)


class ReportingSettings(Settings, StorageSettings):
    ledger_url: str = "http://ledger:8000"
    prometheus_url: str = "http://prometheus:9090"


def configure(resources: Resources) -> None:
    resources.extra["reports"] = Reports(resources.db)
    resources.extra["analytics"] = Analytics(resources.db)
    resources.extra["dead_letters"] = dead_letters.DeadLetters(resources.db)
    settings = resources.settings
    assert isinstance(settings, ReportingSettings)  # noqa: S101
    files = resources.extra.setdefault("files", Storage(settings))
    ledger = resources.client("ledger-service", settings.ledger_url)
    resources.extra["monitoring"] = Monitoring(resources.http, settings.prometheus_url)
    resources.extra["documents"] = Documents(resources.db, ledger, files)


async def schedule(resources: Resources, stop: asyncio.Event) -> None:
    documents: Documents = resources.extra["documents"]
    analytics: Analytics = resources.extra["analytics"]

    async def export() -> int:
        return await audit_heads.export(resources.db, resources.extra["files"])

    async def check() -> int:
        return sum((await analytics.check()).values())

    jobs = [
        Job("reports", 1, documents.work),
        Job("rollups", 5, analytics.refresh),
        Job("quality", 300, check),
        Job("expire", 3600, documents.expire),
        Job("audit_heads", 600, export),
    ]
    await run_jobs(resources.db, jobs, stop)


async def rebuild_command(resources: Resources) -> None:
    for table, count in (await rebuild(resources.db, resources.settings.kafka_servers)).items():
        print(f"{table}: {count} rows were different and are corrected")


async def backfill(resources: Resources) -> None:
    print(f"{await resources.extra['analytics'].backfill()} minutes are calculated again")


async def check(resources: Resources) -> None:
    """Of everything that is stored. Ends with 1 if something is wrong."""
    found = await resources.extra["analytics"].check(None)
    for name, problems in found.items():
        print(f"{name}: {problems}")
    if any(found.values()):
        sys.exit(1)


async def verify_audit(resources: Resources) -> None:
    count, broken = await audit_log.verify(resources.db)
    for found in broken:
        print(f"chain {found.chain}, record {found.seq}: {found.problem}")
    print(f"{count} records are intact, {len(broken)} chains are broken")
    copies, changed = await audit_heads.compare(resources.db, resources.extra["files"])
    for found in changed:
        print(f"chain {found.chain}, record {found.seq}: {found.problem}")
    print(f"{copies} copies outside the database were compared, {len(changed)} heads differ")
    broken += changed
    if broken:
        log.error("the audit log was changed", extra={"count": len(broken)})
        sys.exit(1)


service = Service(
    "reporting-service",
    ReportingSettings,
    [router],
    Path(__file__).parent / "migrations",
    configure=configure,
    subscriptions=[projections.SUBSCRIPTION, audit_log.SUBSCRIPTION, dead_letters.SUBSCRIPTION],
    loops={"schedule": schedule},
    commands={"rebuild": rebuild_command, "backfill": backfill, "check": check, "verify-audit": verify_audit},
)
