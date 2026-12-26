"""Commands: serve, relay, consume, deliver, background, migrate."""

import asyncio
import contextlib
import logging
from functools import partial
from pathlib import Path

from dtps_kit.service import Resources, Service
from dtps_kit.settings import Settings

from notification_service.api import router
from notification_service.application import Notifications, SmtpMailer
from notification_service.messaging import SECURITY, SUBSCRIPTION

log = logging.getLogger(__name__)


class NotificationSettings(Settings):
    smtp_host: str = "mail"
    smtp_port: int = 1025
    smtp_starttls: bool = False
    mail_from: str = "DTPS <no-reply@dtps.local>"
    # Address of the customer application, for links in emails
    public_url: str = "http://localhost:8080"


def configure(resources: Resources) -> None:
    settings = resources.settings
    assert isinstance(settings, NotificationSettings)  # noqa: S101
    mailer = resources.extra.get("mailer") or SmtpMailer(settings.smtp_host, settings.smtp_port, settings.smtp_starttls)
    identity = resources.client("identity-service", settings.identity_url)
    resources.extra["notifications"] = Notifications(
        resources.db, identity, mailer, settings.mail_from, settings.public_url
    )


async def deliver(resources: Resources, stop: asyncio.Event, links: bool = False) -> None:
    notifications: Notifications = resources.extra["notifications"]
    while not stop.is_set():
        try:
            tried = await notifications.deliver(links=links)
        except Exception:
            log.exception("emails were not delivered, trying again")
            tried = 0
        if not tried:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), 1)


service = Service(
    "notification-service",
    NotificationSettings,
    [router],
    Path(__file__).parent / "migrations",
    configure=configure,
    subscriptions=[SUBSCRIPTION, SECURITY],
    # Somebody waits for an email with a link, so it does not wait behind all the others
    loops={"deliver": deliver, "deliver-links": partial(deliver, links=True)},
)
