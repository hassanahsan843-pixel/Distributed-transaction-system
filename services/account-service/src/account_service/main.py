"""Commands: serve, relay, consume, migrate."""

from pathlib import Path

from dtps_kit.service import Resources, Service
from dtps_kit.settings import Settings

from account_service.api import router
from account_service.application import Accounts
from account_service.messaging import HANDLERS, TOPICS


class AccountSettings(Settings):
    ledger_url: str = "http://ledger:8000"


def configure(resources: Resources) -> None:
    settings = resources.settings
    assert isinstance(settings, AccountSettings)  # noqa: S101
    resources.extra["accounts"] = Accounts(resources.db, resources.client("ledger-service", settings.ledger_url))


service = Service(
    "account-service",
    AccountSettings,
    [router],
    Path(__file__).parent / "migrations",
    configure=configure,
    topics=TOPICS,
    handlers=HANDLERS,
)
