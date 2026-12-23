"""The one place that changes the status of a transaction (Blueprint 6.2), and the daily limit (6.3).

Lock order: original transaction, transaction, saga, approval, limits.
"""

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from dtps_kit.context import correlation_id
from dtps_kit.db import execute, fetch_all, fetch_one
from dtps_kit.events import Event, publish, timestamp
from dtps_kit.ids import encode, new_id
from dtps_kit.money import Money
from dtps_kit.tracing import current_headers
from prometheus_client import Counter
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from transaction_service.domain import ENDED, EVENTS, START_WITHIN, SYSTEM_ACCOUNTS, Status, Type, can_change

PRODUCER = "transaction-service"
TRANSITIONS = Counter("transaction_status_total", "Transactions that reached a status", ["type", "status", "reason"])
LimitKind = Literal["DAILY", "RISK_FALLBACK"]


class LostRace(Exception):
    """Someone else changed the transaction or its workflow first. Load it again and decide anew."""


async def _history(connection: AsyncConnection, transaction: UUID) -> list[dict[str, str]]:
    rows = await fetch_all(
        connection,
        "SELECT to_status, changed_at FROM transaction_status_history WHERE transaction_id = :id ORDER BY version",
        id=transaction,
    )
    return [{"status": row.to_status, "at": timestamp(row.changed_at)} for row in rows]


def status_event(row: Any, history: list[dict[str, str]] | None = None) -> Event | None:
    name = EVENTS.get(row.status)
    if name is None:
        return None
    owners = {"source_owner_id": row.source_owner_id, "destination_owner_id": row.destination_owner_id}
    data = {
        "transaction_id": encode("txn", row.id),
        "type": row.type,
        "status": row.status,
        "source_account_id": encode("acc", row.source_account_id),
        "destination_account_id": encode("acc", row.destination_account_id),
        "amount": str(Money(row.amount, row.currency)),
        "currency": row.currency,
        "journal_id": encode("jrn", row.journal_id) if row.journal_id else None,
        "reason_code": row.reason_code,
        "reverses_transaction_id": encode("txn", row.reverses_transaction_id) if row.reverses_transaction_id else None,
        "created_at": timestamp(row.created_at),
    } | {k: encode("usr", v) if v else None for k, v in owners.items()}
    if history:
        data["history"] = history
    return Event(name, PRODUCER, "transaction", row.id, row.version, data, "txn")


async def create(
    connection: AsyncConnection,
    identifier: UUID,
    kind: Type,
    source: UUID,
    destination: UUID,
    money: Money,
    initiated_by: UUID,
    description: str | None = None,
    source_owner: UUID | None = None,
    destination_owner: UUID | None = None,
    reverses: UUID | None = None,
    external_reference: str | None = None,
) -> Row[Any]:
    """The transaction and its workflow, ready for a worker."""
    row = (
        await execute(
            connection,
            """INSERT INTO transactions
                      (id, type, source_account_id, destination_account_id, source_owner_id, destination_owner_id,
                       amount, currency, description, reverses_transaction_id, external_reference, initiated_by,
                       correlation_id, expires_at)
               VALUES (:id, :type, :source, :destination, :source_owner, :destination_owner, :amount, :currency,
                       :description, :reverses, :reference, :by, :correlation, now() + :life) RETURNING *""",
            id=identifier,
            type=kind,
            source=source,
            destination=destination,
            source_owner=source_owner,
            destination_owner=destination_owner,
            amount=money.amount,
            currency=money.currency,
            description=description,
            reverses=reverses,
            reference=external_reference,
            by=initiated_by,
            correlation=correlation_id(),
            life=START_WITHIN,
        )
    ).one()
    await execute(
        connection,
        """INSERT INTO saga_instances (id, transaction_id, step, status, context)
           VALUES (:id, :transaction, 'START', 'RUNNING', CAST(:context AS jsonb))""",
        id=new_id(),
        transaction=identifier,
        context=json.dumps({"trace": current_headers()}),
    )
    created = status_event(row)
    if created:
        await publish(connection, created)
    TRANSITIONS.labels(kind, "PENDING", "").inc()
    return row


async def change_status(
    connection: AsyncConnection, row: Any, status: Status, reason: str | None = None, **values: Any
) -> Row[Any]:
    """Compare and set. `values` are further columns, for example `journal_id`."""
    if not can_change(row.status, status):
        raise LostRace(f"{row.status} to {status}")
    columns = "".join(f", {name} = :{name}" for name in values)
    changed = await fetch_one(
        connection,
        f"""UPDATE transactions
               SET status = :to, reason_code = :reason, version = version + 1, updated_at = now(){columns}
             WHERE id = :id AND status = :from AND version = :version RETURNING *""",  # noqa: S608  names from code
        to=status,
        reason=reason,
        id=row.id,
        version=row.version,
        **{"from": row.status},
        **values,
    )
    if changed is None:
        raise LostRace(f"{row.status} to {status}")
    # The audit log needs every status, also those that have no event of their own (FR-13.2)
    event = status_event(changed, await _history(connection, row.id) if status in ENDED else None)
    if event:
        await publish(connection, event)
    TRANSITIONS.labels(changed.type, status, reason or "").inc()
    return changed


async def assessed(connection: AsyncConnection, row: Any, risk_mode: str, risk_decision: str, **score: Any) -> Row[Any]:
    """Stores an assessment that asks for a review. The status changes later, when the money is held."""
    changed = await fetch_one(
        connection,
        """UPDATE transactions SET risk_mode = :mode, risk_decision = :decision, risk_score = :score,
                  version = version + 1, updated_at = now()
            WHERE id = :id AND status = 'RISK_CHECK' AND version = :version RETURNING *""",
        mode=risk_mode,
        decision=risk_decision,
        score=score.get("risk_score"),
        id=row.id,
        version=row.version,
    )
    if changed is None:
        raise LostRace("the transaction changed during its assessment")
    return changed


async def reserve_limit(
    connection: AsyncConnection, kind: LimitKind, row: Any, limit: Decimal, day: date | None = None
) -> bool:
    """False when the limit would be exceeded. The caller must then roll back (BR-11)."""
    day = day or datetime.now(UTC).date()
    values = {"kind": kind, "account": row.source_account_id, "day": day, "amount": row.amount}
    first = await fetch_one(
        connection,
        """INSERT INTO limit_reservations (transaction_id, kind, account_id, usage_date, amount)
           VALUES (:id, :kind, :account, :day, :amount) ON CONFLICT DO NOTHING RETURNING 1 AS one""",
        id=row.id,
        **values,
    )
    if first is None:
        return True
    # Check and change are one statement. The first use of the day must also be within the limit
    used = await fetch_one(
        connection,
        """INSERT INTO limit_usage AS u (kind, account_id, usage_date, used)
           SELECT :kind, :account, :day, :amount WHERE CAST(:amount AS numeric) <= :limit
           ON CONFLICT (kind, account_id, usage_date) DO UPDATE SET used = u.used + excluded.used
            WHERE u.used + excluded.used <= :limit RETURNING 1 AS one""",
        limit=limit,
        **values,
    )
    return used is not None


async def release_limits(connection: AsyncConnection, transaction: UUID) -> None:
    """Gives the amount back to the day on which it was reserved."""
    await execute(
        connection,
        """WITH released AS (
               UPDATE limit_reservations SET released_at = now()
                WHERE transaction_id = :id AND released_at IS NULL RETURNING kind, account_id, usage_date, amount)
           UPDATE limit_usage u SET used = u.used - r.amount FROM released r
            WHERE u.kind = r.kind AND u.account_id = r.account_id AND u.usage_date = r.usage_date""",
        id=transaction,
    )


def debits_system(row: Any) -> bool:
    return row.source_account_id in SYSTEM_ACCOUNTS
