"""Events that people hear about."""

from datetime import datetime

from dtps_kit.consumer import Envelope, Subscription
from dtps_kit.events import event_uuid
from sqlalchemy.ext.asyncio import AsyncConnection

from notification_service.application import remember
from notification_service.domain import messages


async def tell(connection: AsyncConnection, envelope: Envelope) -> None:
    found = messages(envelope["event_type"], envelope["data"])
    await remember(connection, event_uuid(envelope), found, datetime.fromisoformat(envelope["occurred_at"]))


EVENTS = [
    *(
        f"transaction.{name}"
        for name in ("completed", "rejected", "failed", "cancelled", "expired", "reversed", "under_review")
    ),
    "account.activated",
    "account.status_changed",
    "account.limits_changed",
    "session.revoked",
    "user.status_changed",
    "user.role_changed",
    "user.registration_repeated",
    "user.action_token_requested",
]
SUBSCRIPTION = Subscription(
    ["dtps.transaction.events.v1", "dtps.account.events.v1", "dtps.identity.events.v1"],
    dict.fromkeys(EVENTS, tell),
    patient=False,
    together=100,
)
