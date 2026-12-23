"""Commands: serve, relay, consume, background, migrate, rebuild, verify-audit."""

import logging
import sys
from pathlib import Path

from dtps_kit.service import Resources, Service
from dtps_kit.settings import Settings

from reporting_service import audit_log, dead_letters, projections
from reporting_service.api import router
from reporting_service.application import Reports
from reporting_service.rebuild import rebuild

log = logging.getLogger(__name__)


def configure(resources: Resources) -> None:
    resources.extra["reports"] = Reports(resources.db)
    resources.extra["dead_letters"] = dead_letters.DeadLetters(resources.db)


async def rebuild_command(resources: Resources) -> None:
    for table, count in (await rebuild(resources.db, resources.settings.kafka_servers)).items():
        print(f"{table}: {count} rows were different and are corrected")


async def verify_audit(resources: Resources) -> None:
    count, broken = await audit_log.verify(resources.db)
    for found in broken:
        print(f"chain {found.chain}, record {found.seq}: {found.problem}")
    print(f"{count} records are intact, {len(broken)} chains are broken")
    if broken:
        log.error("the audit log was changed", extra={"count": len(broken)})
        sys.exit(1)


service = Service(
    "reporting-service",
    Settings,
    [router],
    Path(__file__).parent / "migrations",
    configure=configure,
    subscriptions=[projections.SUBSCRIPTION, audit_log.SUBSCRIPTION, dead_letters.SUBSCRIPTION],
    commands={"rebuild": rebuild_command, "verify-audit": verify_audit},
)
