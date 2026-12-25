"""Read models built from events. Any order and any number of repeats give the same rows."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from dtps_kit.consumer import Envelope, Subscription
from dtps_kit.db import execute
from dtps_kit.ids import decode
from sqlalchemy.ext.asyncio import AsyncConnection


async def transaction_changed(connection: AsyncConnection, envelope: Envelope) -> None:
    """The newest version decides the status. The completion time comes from one event only, whenever it arrives."""
    data, at = envelope["data"], datetime.fromisoformat(envelope["occurred_at"])
    await execute(
        connection,
        """INSERT INTO fact_transactions AS f
                  (transaction_id, created_at, type, status, reason_code, amount, currency, source_account_id,
                   destination_account_id, completed_at, version)
           VALUES (:id, :created, :type, :status, :reason, :amount, :currency, :source, :destination, :completed,
                   :version)
           ON CONFLICT (transaction_id, created_at) DO UPDATE SET
               status = CASE WHEN f.version < excluded.version THEN excluded.status ELSE f.status END,
               reason_code = CASE WHEN f.version < excluded.version THEN excluded.reason_code ELSE f.reason_code END,
               completed_at = coalesce(f.completed_at, excluded.completed_at),
               version = greatest(f.version, excluded.version)""",
        id=decode("txn", data["transaction_id"]),
        created=datetime.fromisoformat(data["created_at"]),
        type=data["type"],
        status=data["status"],
        reason=data["reason_code"],
        amount=Decimal(data["amount"]),
        currency=data["currency"],
        source=decode("acc", data["source_account_id"]),
        destination=decode("acc", data["destination_account_id"]),
        completed=at if envelope["event_type"] == "transaction.completed" else None,
        version=envelope["aggregate_version"],
    )
    await execute(
        connection,
        "INSERT INTO rollup_dirty (bucket) VALUES (date_trunc('minute', CAST(:created AS timestamptz)))",
        created=datetime.fromisoformat(data["created_at"]),
    )


async def balance_changed(connection: AsyncConnection, envelope: Envelope) -> None:
    data = envelope["data"]
    await execute(
        connection,
        """INSERT INTO balance_history (account_id, version, posted, held, occurred_at)
           VALUES (:account, :version, :posted, :held, :at) ON CONFLICT DO NOTHING""",
        account=decode("acc", data["account_id"]),
        version=envelope["aggregate_version"],
        posted=Decimal(data["posted"]),
        held=Decimal(data["held"]),
        at=datetime.fromisoformat(envelope["occurred_at"]),
    )


async def account_created(connection: AsyncConnection, envelope: Envelope) -> None:
    data = envelope["data"]
    await execute(
        connection,
        """INSERT INTO dim_accounts (account_id, owner_id, currency) VALUES (:id, :owner, :currency)
           ON CONFLICT DO NOTHING""",
        id=decode("acc", data["account_id"]),
        owner=decode("usr", data["owner_id"]),
        currency=data["currency"],
    )


async def assessed(connection: AsyncConnection, envelope: Envelope) -> None:
    data = envelope["data"]
    await execute(
        connection,
        """INSERT INTO fact_assessments (transaction_id, kind, decision, score, reasons, occurred_at)
           VALUES (:id, :kind, :decision, :score, :reasons, :at) ON CONFLICT DO NOTHING""",
        id=decode("txn", data["transaction_id"]),
        kind=data["kind"],
        decision=data["decision"],
        score=None if data["score"] is None else Decimal(str(data["score"])),
        reasons=data["reasons"],
        at=datetime.fromisoformat(envelope["occurred_at"]),
    )


async def discrepancy_detected(connection: AsyncConnection, envelope: Envelope) -> None:
    data = envelope["data"]
    await execute(
        connection,
        """INSERT INTO fact_discrepancies (discrepancy_id, type, severity, occurred_at)
           VALUES (:id, :type, :severity, :at) ON CONFLICT DO NOTHING""",
        id=UUID(data["discrepancy_id"]),
        type=data["type"],
        severity=data["severity"],
        at=datetime.fromisoformat(envelope["occurred_at"]),
    )


TRANSACTION_EVENTS = [
    f"transaction.{name}"
    for name in (
        "created", "under_review", "posted", "completed", "rejected", "failed", "cancelled", "expired", "reversed",
    )
]  # fmt: skip
HANDLERS = {
    **dict.fromkeys(TRANSACTION_EVENTS, transaction_changed),
    "ledger.balance_changed": balance_changed,
    "account.created": account_created,
    "risk.assessment_completed": assessed,
    "reconciliation.discrepancy_detected": discrepancy_detected,
}
# Key columns of each table, for the rebuild. The version tells which of two rows is newer
TABLES = {
    "fact_transactions": ("transaction_id", "created_at"),
    "balance_history": ("account_id", "version"),
    "dim_accounts": ("account_id",),
    "fact_assessments": ("transaction_id", "kind"),
    "fact_discrepancies": ("discrepancy_id",),
}
VERSIONED = {"fact_transactions", "balance_history"}
SUBSCRIPTION = Subscription(
    [f"dtps.{name}.events.v1" for name in ("transaction", "ledger", "account", "risk", "reconciliation")],
    HANDLERS,
    patient=False,
    together=100,
)
