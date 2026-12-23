"""Events that the Account Service listens to."""

from dtps_kit.consumer import Envelope
from dtps_kit.db import execute, fetch_one
from dtps_kit.ids import decode
from sqlalchemy.ext.asyncio import AsyncConnection

from account_service.application import change_status

TOPICS = ["dtps.identity.events.v1", "dtps.ledger.events.v1"]


async def user_known(connection: AsyncConnection, envelope: Envelope) -> None:
    """`user.verified` and `user.profile_changed` carry the full state that this service needs."""
    data = envelope["data"]
    user = decode("usr", data["user_id"])
    changed = await execute(
        connection,
        """INSERT INTO verified_users (user_id, status, masked_name, version) VALUES (:id, :status, :name, :version)
           ON CONFLICT (user_id) DO UPDATE SET status = excluded.status, masked_name = excluded.masked_name,
                                               version = excluded.version
            WHERE verified_users.version < excluded.version""",
        id=user,
        status=data["status"],
        name=data["masked_name"],
        version=envelope["aggregate_version"],
    )
    if changed.rowcount:
        await execute(
            connection,
            "UPDATE accounts SET owner_masked_name = :name WHERE owner_id = :id AND owner_masked_name <> :name",
            name=data["masked_name"],
            id=user,
        )


async def user_status_changed(connection: AsyncConnection, envelope: Envelope) -> None:
    # A user who never verified has no row here. The later `user.verified` event carries the status
    await execute(
        connection,
        "UPDATE verified_users SET status = :status, version = :version WHERE user_id = :id AND version < :version",
        id=decode("usr", envelope["data"]["user_id"]),
        status=envelope["data"]["status"],
        version=envelope["aggregate_version"],
    )


async def ledger_account_opened(connection: AsyncConnection, envelope: Envelope) -> None:
    account = await fetch_one(
        connection,
        "SELECT * FROM accounts WHERE id = :id AND status = 'PENDING_ACTIVATION' FOR UPDATE",
        id=decode("acc", envelope["data"]["account_id"]),
    )
    if account is not None:
        await change_status(connection, account, "ACTIVE", "Ledger account opened", account.owner_id)


HANDLERS = {
    "user.verified": user_known,
    "user.profile_changed": user_known,
    "user.status_changed": user_status_changed,
    "user.role_changed": user_status_changed,
    "ledger.account_opened": ledger_account_opened,
}
