"""Commands: serve, relay, consume, migrate."""

from pathlib import Path

from dtps_kit.service import Resources, Service
from dtps_kit.settings import Settings

from ledger_service.api import router
from ledger_service.application import Ledger
from ledger_service.messaging import HANDLERS, TOPICS


def configure(resources: Resources) -> None:
    resources.extra["ledger"] = Ledger(resources.db)


service = Service(
    "ledger-service",
    Settings,
    [router],
    Path(__file__).parent / "migrations",
    configure=configure,
    topics=TOPICS,
    handlers=HANDLERS,
)
