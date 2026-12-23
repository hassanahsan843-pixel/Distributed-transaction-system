"""Events that the Transaction Service listens to."""

from dtps_kit.consumer import Envelope
from dtps_kit.db import execute
from dtps_kit.ids import decode
from sqlalchemy.ext.asyncio import AsyncConnection

from transaction_service.application import review_decided

TOPICS = ["dtps.account.events.v1", "dtps.risk.events.v1"]


async def account_known(connection: AsyncConnection, envelope: Envelope) -> None:
    """Every account event carries the full state, so a missed or late one does no harm."""
    data = envelope["data"]
    await execute(
        connection,
        """INSERT INTO account_refs (account_id, owner_id, status, currency, version)
           VALUES (:id, :owner, :status, :currency, :version)
           ON CONFLICT (account_id) DO UPDATE SET status = excluded.status, version = excluded.version
            WHERE account_refs.version < excluded.version""",
        id=decode("acc", data["account_id"]),
        owner=decode("usr", data["owner_id"]),
        status=data["status"],
        currency=data["currency"],
        version=envelope["aggregate_version"],
    )


async def review_finished(connection: AsyncConnection, envelope: Envelope) -> None:
    data = envelope["data"]
    details = {k: data[k] for k in ("review_id", "decision", "decided_by")}
    await review_decided(connection, decode("txn", data["transaction_id"]), data["decision"] == "APPROVE", details)


HANDLERS = dict.fromkeys(
    ("account.created", "account.activated", "account.status_changed", "account.limits_changed"), account_known
) | {"risk.review_decided": review_finished}
