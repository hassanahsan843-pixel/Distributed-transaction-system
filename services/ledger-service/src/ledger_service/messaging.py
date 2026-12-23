"""Events that the Ledger Service listens to."""

from dtps_kit.consumer import Envelope
from dtps_kit.db import execute, fetch_one
from dtps_kit.events import Event, event_uuid, publish
from dtps_kit.ids import decode
from sqlalchemy.ext.asyncio import AsyncConnection

TOPICS = ["dtps.account.events.v1"]


async def account_created(connection: AsyncConnection, envelope: Envelope) -> None:
    data = envelope["data"]
    account = decode("acc", data["account_id"])
    created = await fetch_one(
        connection,
        """INSERT INTO ledger_accounts (id, kind, code, owner_id, normal_side, currency, source_version)
           VALUES (:id, 'CUSTOMER', :code, :owner, 'CREDIT', :currency, :version)
           ON CONFLICT (id) DO NOTHING RETURNING id""",
        id=account,
        code=f"CUSTOMER_{account.hex}",
        owner=decode("usr", data["owner_id"]),
        currency=data["currency"],
        version=envelope["aggregate_version"],
    )
    if created is None:
        return
    await execute(connection, "INSERT INTO balance_projections (ledger_account_id) VALUES (:id)", id=account)
    opened = {"account_id": data["account_id"], "currency": data["currency"]}
    await publish(
        connection,
        Event(
            "ledger.account_opened",
            "ledger-service",
            "ledger_account",
            account,
            0,
            opened,
            "acc",
            causation_id=event_uuid(envelope),
        ),
    )


async def account_status_changed(connection: AsyncConnection, envelope: Envelope) -> None:
    """Closing is decided here and never by an event, so CLOSED is neither set nor left."""
    status = envelope["data"]["status"]
    if status not in {"ACTIVE", "SUSPENDED"}:
        return
    await execute(
        connection,
        """UPDATE ledger_accounts SET status = :status, source_version = :version
            WHERE id = :id AND source_version < :version AND status <> 'CLOSED'""",
        id=decode("acc", envelope["data"]["account_id"]),
        status=status,
        version=envelope["aggregate_version"],
    )


HANDLERS = {
    "account.created": account_created,
    "account.activated": account_status_changed,
    "account.status_changed": account_status_changed,
}
