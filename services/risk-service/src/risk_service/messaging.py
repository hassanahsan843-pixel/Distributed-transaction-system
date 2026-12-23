"""History for the rules, and the review queue. Any order and any number of repeats give the same rows."""

import json
from datetime import datetime
from decimal import Decimal

from dtps_kit.consumer import Envelope, Subscription
from dtps_kit.db import execute
from dtps_kit.ids import decode, new_id
from sqlalchemy.ext.asyncio import AsyncConnection

from risk_service.domain import REVIEW_LIFE


async def transaction_changed(connection: AsyncConnection, envelope: Envelope) -> None:
    data = envelope["data"]
    transaction = decode("txn", data["transaction_id"])
    await execute(
        connection,
        """INSERT INTO risk_transactions AS t (transaction_id, type, source_account_id, destination_account_id, amount,
                                               status, version, created_at)
           VALUES (:id, :type, :source, :destination, :amount, :status, :version, :created)
           ON CONFLICT (transaction_id) DO UPDATE SET status = excluded.status, version = excluded.version
            WHERE t.version < excluded.version""",
        id=transaction,
        type=data["type"],
        source=decode("acc", data["source_account_id"]),
        destination=decode("acc", data["destination_account_id"]),
        amount=Decimal(data["amount"]),
        status=data["status"],
        version=envelope["aggregate_version"],
        created=datetime.fromisoformat(data["created_at"]),
    )
    if data["status"] == "UNDER_REVIEW":
        names = ("type", "source_account_id", "destination_account_id", "amount", "currency", "created_at")
        await execute(
            connection,
            """INSERT INTO risk_reviews (id, transaction_id, transaction_summary, expires_at)
               VALUES (:id, :transaction, CAST(:summary AS jsonb), :expires) ON CONFLICT DO NOTHING""",
            id=new_id(),
            transaction=transaction,
            summary=json.dumps({name: data[name] for name in names}),
            expires=datetime.fromisoformat(envelope["occurred_at"]) + REVIEW_LIFE,
        )
    # Cancelled or expired, also when that news arrived before the review itself
    await execute(
        connection,
        """UPDATE risk_reviews r SET status = 'CLOSED', version = r.version + 1 FROM risk_transactions t
            WHERE r.transaction_id = :id AND t.transaction_id = :id AND r.status IN ('OPEN','ESCALATED')
              AND t.status <> 'UNDER_REVIEW'""",
        id=transaction,
    )


async def account_created(connection: AsyncConnection, envelope: Envelope) -> None:
    await execute(
        connection,
        "INSERT INTO risk_accounts (account_id, opened_at) VALUES (:id, :at) ON CONFLICT DO NOTHING",
        id=decode("acc", envelope["data"]["account_id"]),
        at=datetime.fromisoformat(envelope["occurred_at"]),
    )


STATUSES = (
    "created", "under_review", "posted", "completed", "rejected", "failed", "cancelled", "expired", "reversed",
)  # fmt: skip
SUBSCRIPTION = Subscription(
    ["dtps.transaction.events.v1", "dtps.account.events.v1"],
    {f"transaction.{s}": transaction_changed for s in STATUSES} | {"account.created": account_created},
    patient=False,
)
