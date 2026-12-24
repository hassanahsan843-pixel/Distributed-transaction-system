"""Use cases of transactions: accepting them once, reading, cancelling, and approvals by a second person."""

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from dtps_kit import audit
from dtps_kit.auth import CUSTOMER, Principal
from dtps_kit.db import Database, execute, fetch_all, fetch_one
from dtps_kit.errors import ApiError, conflict, forbidden, invalid, not_found, unavailable
from dtps_kit.failpoints import failpoint
from dtps_kit.idempotency import claim, fingerprint, replay, save_response
from dtps_kit.ids import encode, new_id
from dtps_kit.money import Money
from prometheus_client import Counter, Gauge
from sqlalchemy import Row
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from transaction_service.domain import (
    ADJUSTMENTS,
    APPROVAL_LIFE,
    CANCELLABLE,
    CASH_CLEARING,
    DEPOSIT_WITHOUT_APPROVAL,
    REVERSAL_WINDOW,
    SYSTEM_ACCOUNTS,
    VISIBLE_TO_RECIPIENT,
    Type,
)
from transaction_service.saga import Clients, NotNow
from transaction_service.store import PRODUCER, LostRace, change_status, create, release_limits

SHED = Counter("load_shed_total", "New transactions refused because too many are unfinished")
OLDEST = Gauge("saga_oldest_open_seconds", "Longest time without progress of a workflow that waits for nobody")

_APPROVAL = """SELECT id, kind, payload, reason, requested_by, decided_by, decision_note, transaction_id, expires_at,
                      created_at, CASE WHEN status = 'PENDING' AND expires_at <= now() THEN 'EXPIRED' ELSE status END
                      AS status FROM approval_requests"""
_LIVE_REVERSAL = """SELECT id FROM transactions WHERE reverses_transaction_id = :id
                       AND status NOT IN ('REJECTED','FAILED','CANCELLED','EXPIRED')"""

type Kind = Literal["transaction", "approval"]
type Render = Callable[[Any], str]


@dataclass(frozen=True)
class Accepted:
    body: Any
    kind: Kind
    resource: UUID
    replayed: bool


@dataclass(frozen=True)
class Filters:
    account: UUID | None = None
    status: str | None = None
    type: str | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None


@dataclass(frozen=True)
class Detail:
    row: Row[Any]
    history: Sequence[Row[Any]]
    reversal: UUID | None
    can_cancel: bool
    staff: bool


class OwnerUnknown(Exception):
    """The local copy of an account has not arrived yet. Leaves the unit of work to ask the Account Service."""

    def __init__(self, account: UUID) -> None:
        super().__init__("unknown account")
        self.account = account


class Transactions:
    def __init__(self, db: Database, clients: Clients, wake: Callable[[], None], max_open: int) -> None:
        self._db, self._clients, self._wake, self._max_open = db, clients, wake, max_open
        self._open, self._counted = 0, float("-inf")

    # Accepting

    async def _accept(
        self,
        actor: Principal,
        key: str,
        digest: bytes,
        kind: Kind,
        render: Render,
        work: Callable[[AsyncConnection, UUID, dict[UUID, UUID | None]], Any],
    ) -> Accepted:
        """Runs `work` at most once for each key. A repeat gets the stored answer (Blueprint 6.1)."""
        owners: dict[UUID, UUID | None] = {}
        await self._shed_load()

        async def unit(connection: AsyncConnection) -> Accepted:
            resource = new_id()
            if not await claim(connection, actor.uid, key, digest, kind, resource, 202):
                known = await replay(connection, actor.uid, key, digest)
                if known is None:
                    raise RuntimeError("the claimed key has disappeared")
                _, body, existing = known
                return Accepted(
                    body or json.loads(render(await self._reload(connection, kind, existing))), kind, existing, True
                )
            body = render(await work(connection, resource, owners))
            await save_response(connection, actor.uid, key, body)
            return Accepted(json.loads(body), kind, resource, False)

        while True:
            try:
                accepted = await self._db.run(unit)
                break
            except OwnerUnknown as unknown:
                if unknown.account in owners:
                    raise not_found() from unknown
                owners[unknown.account] = await self._ask_owner(unknown.account)
        failpoint("transaction.after_accept")
        if not accepted.replayed and kind == "transaction":
            self._wake()
        return accepted

    @staticmethod
    async def _reload(connection: AsyncConnection, kind: Kind, identifier: UUID) -> Row[Any]:
        if kind == "transaction":
            return (await execute(connection, "SELECT * FROM transactions WHERE id = :id", id=identifier)).one()
        return (await execute(connection, f"{_APPROVAL} WHERE id = :id", id=identifier)).one()

    async def _shed_load(self) -> None:
        """Refuses new work while too much is unfinished, instead of getting slower without end."""
        if time.monotonic() - self._counted > 1:
            self._counted = time.monotonic()
            async with self._db.transaction() as connection:
                row = await execute(
                    connection, "SELECT count(*) AS n FROM saga_instances WHERE status IN ('RUNNING','COMPENSATING')"
                )
                self._open = row.one().n
        if self._open >= self._max_open:
            SHED.inc()
            raise unavailable("The system is busy. Try again in a moment")

    async def _ask_owner(self, account: UUID) -> UUID | None:
        """Only for an account whose `account.created` event has not arrived yet."""
        try:
            answer = await self._clients.validate("ADJUSTMENT", account, account, None, Money(Decimal("0.01"), "USD"))
        except NotNow as error:
            raise unavailable() from error
        owner = answer["source_owner_id"]
        return UUID(hex=owner.removeprefix("usr_")) if owner else None

    @staticmethod
    async def _owner(connection: AsyncConnection, account: UUID, asked: dict[UUID, UUID | None]) -> UUID:
        """System accounts and unknown accounts look the same to a caller."""
        if account in SYSTEM_ACCOUNTS:
            raise not_found()
        known = await fetch_one(connection, "SELECT owner_id FROM account_refs WHERE account_id = :id", id=account)
        if known:
            return known.owner_id  # type: ignore[no-any-return]
        owner = asked.get(account)
        if owner is None:
            raise OwnerUnknown(account)
        return owner

    async def transfer(
        self,
        actor: Principal,
        key: str,
        source: UUID,
        destination: UUID,
        money: Money,
        text: str | None,
        render: Render,
    ) -> Accepted:
        if source == destination:
            raise invalid("destination_account_id", "SAME_ACCOUNT", "Choose another account as recipient")
        digest = fingerprint(
            "create_transfer",
            {"source": source.hex, "destination": destination.hex, "money": [str(money), money.currency], "text": text},
        )

        async def work(connection: AsyncConnection, identifier: UUID, asked: dict[UUID, UUID | None]) -> Any:
            if await self._owner(connection, source, asked) != actor.uid:
                raise not_found()
            row = await create(
                connection, identifier, "TRANSFER", source, destination, money, actor.uid, text, source_owner=actor.uid
            )
            await audit.record(connection, PRODUCER, actor, "transaction.create", "transaction", identifier)
            return row

        return await self._accept(actor, key, digest, "transaction", render, work)

    async def deposit(
        self, actor: Principal, key: str, account: UUID, money: Money, reference: str, reason: str, render: Render
    ) -> Accepted:
        """Small deposits run at once. Above 10,000.00 a second person decides (BR-14)."""
        payload = {
            "account_id": encode("acc", account),
            "amount": str(money),
            "currency": money.currency,
            "external_reference": reference,
        }
        digest = fingerprint("create_deposit", payload | {"reason": reason})
        waits = money.amount > DEPOSIT_WITHOUT_APPROVAL

        async def work(connection: AsyncConnection, identifier: UUID, asked: dict[UUID, UUID | None]) -> Any:
            owner = await self._owner(connection, account, asked)
            await self._refuse_known_reference(connection, reference)
            if waits:
                return await self._request(connection, actor, identifier, "DEPOSIT", payload, reason)
            row = await create(
                connection,
                identifier,
                "DEPOSIT",
                CASH_CLEARING,
                account,
                money,
                actor.uid,
                reason[:140],
                destination_owner=owner,
                external_reference=reference,
            )
            await audit.record(
                connection, PRODUCER, actor, "transaction.deposit", "transaction", identifier, reason=reason
            )
            return row

        try:
            return await self._accept(actor, key, digest, "approval" if waits else "transaction", render, work)
        except IntegrityError as error:  # the same reference at the same moment
            raise self._duplicate_reference() from error

    @staticmethod
    def _duplicate_reference() -> ApiError:
        return conflict("DUPLICATE_REFERENCE", "This external reference was already used for a deposit")

    async def _refuse_known_reference(self, connection: AsyncConnection, reference: str) -> None:
        if await fetch_one(
            connection, "SELECT 1 AS one FROM transactions WHERE external_reference = :reference", reference=reference
        ):
            raise self._duplicate_reference()

    async def adjust(
        self,
        actor: Principal,
        key: str,
        account: UUID,
        direction: Literal["CREDIT_CUSTOMER", "DEBIT_CUSTOMER"],
        money: Money,
        reason: str,
        render: Render,
    ) -> Accepted:
        payload = {
            "account_id": encode("acc", account),
            "direction": direction,
            "amount": str(money),
            "currency": money.currency,
        }

        async def work(connection: AsyncConnection, identifier: UUID, asked: dict[UUID, UUID | None]) -> Any:
            await self._owner(connection, account, asked)
            return await self._request(connection, actor, identifier, "ADJUSTMENT", payload, reason)

        digest = fingerprint("request_adjustment", payload | {"reason": reason})
        return await self._accept(actor, key, digest, "approval", render, work)

    async def reverse(self, actor: Principal, key: str, transaction_id: UUID, reason: str, render: Render) -> Accepted:
        async def work(connection: AsyncConnection, identifier: UUID, _: dict[UUID, UUID | None]) -> Any:
            original = await self._reversible(connection, transaction_id)
            waiting = await fetch_one(
                connection,
                """SELECT 1 AS one FROM approval_requests WHERE kind = 'REVERSAL' AND status = 'PENDING'
                      AND expires_at > now() AND payload ->> 'transaction_id' = :id LIMIT 1""",
                id=encode("txn", transaction_id),
            )
            if waiting:
                raise conflict("REVERSAL_PENDING", "Another request for this reversal is waiting for approval")
            payload = {
                "transaction_id": encode("txn", transaction_id),
                "amount": str(Money(original.amount, original.currency)),
                "currency": original.currency,
            }
            return await self._request(connection, actor, identifier, "REVERSAL", payload, reason)

        digest = fingerprint("request_reversal", {"transaction": transaction_id.hex, "reason": reason})
        return await self._accept(actor, key, digest, "approval", render, work)

    @staticmethod
    async def _reversible(connection: AsyncConnection, transaction_id: UUID) -> Row[Any]:
        """The locked original (BR-13). The lock makes requests and decisions about it wait for each other."""
        original = await fetch_one(
            connection, "SELECT * FROM transactions WHERE id = :id FOR UPDATE", id=transaction_id
        )
        if original is None:
            raise not_found()
        if original.type == "REVERSAL":
            raise conflict("NOT_REVERSIBLE", "A reversal cannot be reversed")
        if original.status == "REVERSED" or await fetch_one(connection, _LIVE_REVERSAL, id=transaction_id):
            raise conflict("ALREADY_REVERSED", "The transaction is already reversed, or its reversal is running")
        if original.status != "COMPLETED":
            raise conflict("NOT_REVERSIBLE", f"The transaction is {original.status}")
        if datetime.now(UTC) - original.completed_at > REVERSAL_WINDOW:
            raise conflict("REVERSAL_WINDOW_CLOSED", "Transactions can be reversed within 30 days")
        return original

    @staticmethod
    async def _request(
        connection: AsyncConnection,
        actor: Principal,
        identifier: UUID,
        kind: Type,
        payload: dict[str, Any],
        reason: str,
    ) -> Row[Any]:
        await execute(
            connection,
            """INSERT INTO approval_requests (id, kind, payload, reason, requested_by, expires_at)
               VALUES (:id, :kind, CAST(:payload AS jsonb), :reason, :by, now() + :life)""",
            id=identifier,
            kind=kind,
            payload=json.dumps(payload),
            reason=reason,
            by=actor.uid,
            life=APPROVAL_LIFE,
        )
        await audit.record(
            connection,
            PRODUCER,
            actor,
            f"transaction.request_{kind.lower()}",
            "approval",
            identifier,
            reason=reason,
            details=payload,
        )
        return (await execute(connection, f"{_APPROVAL} WHERE id = :id", id=identifier)).one()

    # Approvals

    async def approvals(self, status: str | None, before: UUID | None, limit: int) -> Sequence[Row[Any]]:
        async with self._db.transaction() as connection:
            return await fetch_all(
                connection,
                f"""SELECT * FROM ({_APPROVAL}) a WHERE (CAST(:status AS text) IS NULL OR status = :status)
                       AND (CAST(:before AS uuid) IS NULL OR id < :before) ORDER BY id DESC LIMIT :limit""",  # noqa: S608  constant text
                status=status,
                before=before,
                limit=limit + 1,
            )

    async def decide(self, actor: Principal, approval_id: UUID, approve: bool, note: str) -> Row[Any]:
        async def work(connection: AsyncConnection) -> Row[Any]:
            found = await fetch_one(
                connection, "SELECT kind, payload FROM approval_requests WHERE id = :id", id=approval_id
            )
            if found is None:
                raise not_found()
            original = None
            if found.kind == "REVERSAL":
                original = UUID(hex=found.payload["transaction_id"].removeprefix("txn_"))
                await execute(connection, "SELECT 1 FROM transactions WHERE id = :id FOR UPDATE", id=original)
            await execute(connection, "SELECT 1 FROM approval_requests WHERE id = :id FOR UPDATE", id=approval_id)
            request = (await execute(connection, f"{_APPROVAL} WHERE id = :id", id=approval_id)).one()
            if request.requested_by == actor.uid:
                raise forbidden("Another person must decide your request")
            if request.status != "PENDING":
                raise conflict("INVALID_STATUS", f"The request is {request.status}")
            created = await self._execute(connection, request, original) if approve else None
            await execute(
                connection,
                """UPDATE approval_requests SET status = :status, decided_by = :by, decided_at = now(),
                          decision_note = :note, transaction_id = :transaction WHERE id = :id""",
                status="APPROVED" if approve else "REJECTED",
                by=actor.uid,
                note=note,
                transaction=created,
                id=approval_id,
            )
            action = "transaction.approve" if approve else "transaction.reject"
            await audit.record(connection, PRODUCER, actor, action, "approval", approval_id, reason=note)
            return (await execute(connection, f"{_APPROVAL} WHERE id = :id", id=approval_id)).one()

        try:
            decided = await self._db.run(work)
        except IntegrityError as error:
            raise self._duplicate_reference() from error
        if approve:
            self._wake()
        return decided

    async def _execute(self, connection: AsyncConnection, request: Row[Any], original_id: UUID | None) -> UUID:
        """Creates the approved transaction. The person who asked for it remains its initiator."""
        payload, identifier = request.payload, new_id()
        if original_id:
            original = await self._reversible(connection, original_id)
            await create(
                connection,
                identifier,
                "REVERSAL",
                original.destination_account_id,
                original.source_account_id,
                Money(original.amount, original.currency),
                request.requested_by,
                source_owner=original.destination_owner_id,
                destination_owner=original.source_owner_id,
                reverses=original.id,
            )
            return identifier
        money = Money.parse(payload["amount"], payload["currency"])
        account = UUID(hex=payload["account_id"].removeprefix("acc_"))
        known = await fetch_one(connection, "SELECT owner_id FROM account_refs WHERE account_id = :id", id=account)
        owner = known.owner_id if known else None
        if request.kind == "DEPOSIT":
            await self._refuse_known_reference(connection, payload["external_reference"])
            await create(
                connection,
                identifier,
                "DEPOSIT",
                CASH_CLEARING,
                account,
                money,
                request.requested_by,
                destination_owner=owner,
                external_reference=payload["external_reference"],
            )
        elif payload["direction"] == "CREDIT_CUSTOMER":
            await create(
                connection,
                identifier,
                "ADJUSTMENT",
                ADJUSTMENTS,
                account,
                money,
                request.requested_by,
                destination_owner=owner,
            )
        else:
            await create(
                connection,
                identifier,
                "ADJUSTMENT",
                account,
                ADJUSTMENTS,
                money,
                request.requested_by,
                source_owner=owner,
            )
        return identifier

    # Cancelling

    async def cancel(self, actor: Principal, transaction_id: UUID, reason: str) -> Detail:
        async def work(connection: AsyncConnection) -> None:
            row = await fetch_one(connection, "SELECT * FROM transactions WHERE id = :id FOR UPDATE", id=transaction_id)
            staff = actor.sees_all("transactions:cancel")
            if row is None or not (staff or row.source_owner_id == actor.uid or row.destination_owner_id == actor.uid):
                raise not_found()
            if not staff and (row.source_owner_id != actor.uid or row.type != "TRANSFER"):
                # The recipient may see a finished transfer but not cancel it
                raise (
                    not_found()
                    if row.status not in VISIBLE_TO_RECIPIENT
                    else conflict("NOT_CANCELLABLE", "This transaction cannot be cancelled")
                )
            if row.status not in CANCELLABLE:
                raise conflict("NOT_CANCELLABLE", f"The transaction is {row.status}")
            code = "CANCELLED_BY_ADMIN" if staff else "CANCELLED_BY_CUSTOMER"
            await change_status(connection, row, "CANCELLED", code)
            await end_workflow(connection, row)
            await audit.record(
                connection, PRODUCER, actor, "transaction.cancel", "transaction", transaction_id, reason=reason
            )

        try:
            await self._db.run(work)
        except LostRace as error:
            raise conflict("NOT_CANCELLABLE", "The transaction is already being processed") from error
        return await self.get(actor, transaction_id, "transactions:cancel")

    async def expire(self, limit: int = 100) -> int:
        """Ends transactions that nobody started or reviewed in time (Blueprint 6.12)."""
        async with self._db.transaction() as connection:
            due = await fetch_all(
                connection,
                """SELECT id FROM transactions WHERE status IN ('PENDING','UNDER_REVIEW') AND expires_at <= now()
                    ORDER BY expires_at LIMIT :limit""",
                limit=limit,
            )
        expired = 0
        for found in due:

            async def work(connection: AsyncConnection, found: Any = found) -> int:
                row = await fetch_one(
                    connection,
                    """SELECT * FROM transactions WHERE id = :id AND status IN ('PENDING','UNDER_REVIEW')
                          AND expires_at <= now() FOR UPDATE SKIP LOCKED""",
                    id=found.id,
                )
                if row is None:
                    return 0
                reason = "NOT_STARTED_IN_TIME" if row.status == "PENDING" else "REVIEW_TIMEOUT"
                await change_status(connection, row, "EXPIRED", reason)
                await end_workflow(connection, row)
                return 1

            expired += await self._db.run(work)
        return expired

    async def measure_oldest(self) -> int:
        """How long the slowest workflow has been without progress. One that waits for a person is not slow."""
        async with self._db.transaction() as connection:
            row = await fetch_one(
                connection,
                """SELECT coalesce(max(extract(epoch FROM now() - h.changed_at)), 0) AS age
                     FROM saga_instances s CROSS JOIN LATERAL
                          (SELECT max(changed_at) AS changed_at FROM transaction_status_history
                            WHERE transaction_id = s.transaction_id) h
                    WHERE s.status IN ('RUNNING','COMPENSATING')""",
            )
        OLDEST.set(max(float(row.age), 0) if row else 0)
        return 0

    # Reading

    async def list(self, actor: Principal, filters: Filters, before: UUID | None, limit: int) -> Sequence[Row[Any]]:
        async with self._db.transaction() as connection:
            own = None
            if not actor.sees_all("transactions:read"):
                refs = await fetch_all(
                    connection, "SELECT account_id FROM account_refs WHERE owner_id = :id", id=actor.uid
                )
                own = [r.account_id for r in refs]
            return await fetch_all(
                connection,
                """SELECT * FROM transactions
                    WHERE (CAST(:own AS uuid[]) IS NULL OR source_account_id = ANY(:own)
                           OR (destination_account_id = ANY(:own) AND status = ANY(:visible)))
                      AND (CAST(:account AS uuid) IS NULL OR :account IN (source_account_id, destination_account_id))
                      AND (CAST(:status AS text) IS NULL OR status = :status)
                      AND (CAST(:type AS text) IS NULL OR type = :type)
                      AND (CAST(:start AS timestamptz) IS NULL OR created_at >= :start)
                      AND (CAST(:end AS timestamptz) IS NULL OR created_at < :end)
                      AND (CAST(:min AS numeric) IS NULL OR amount >= :min)
                      AND (CAST(:max AS numeric) IS NULL OR amount <= :max)
                      AND (CAST(:before AS uuid) IS NULL OR id < :before)
                    ORDER BY id DESC LIMIT :limit""",
                own=own,
                visible=list(VISIBLE_TO_RECIPIENT),
                account=filters.account,
                status=filters.status,
                type=filters.type,
                start=filters.created_from,
                end=filters.created_to,
                min=filters.min_amount,
                max=filters.max_amount,
                before=before,
                limit=limit + 1,
            )

    async def get(self, actor: Principal, transaction_id: UUID, permission: str = "transactions:read") -> Detail:
        async with self._db.transaction() as connection:
            row = await fetch_one(connection, "SELECT * FROM transactions WHERE id = :id", id=transaction_id)
            staff = actor.sees_all(permission)
            sender = row is not None and row.source_owner_id == actor.uid
            recipient = row is not None and row.destination_owner_id == actor.uid and row.status in VISIBLE_TO_RECIPIENT
            if row is None or not (staff or sender or recipient):
                raise not_found()
            history = await fetch_all(
                connection,
                """SELECT to_status AS status, reason_code, changed_at FROM transaction_status_history
                    WHERE transaction_id = :id ORDER BY version""",
                id=transaction_id,
            )
            reversal = await fetch_one(connection, _LIVE_REVERSAL, id=transaction_id)
        may_cancel = actor.sees_all("transactions:cancel") or (
            sender and row.type == "TRANSFER" and CUSTOMER in actor.roles
        )
        return Detail(row, history, reversal.id if reversal else None, may_cancel and row.status in CANCELLABLE, staff)


async def review_decided(connection: AsyncConnection, transaction_id: UUID, approved: bool, details: Any) -> None:
    """The decision of an analyst. After a cancellation or expiry it has no effect and is recorded (UC-06)."""
    row = await fetch_one(connection, "SELECT * FROM transactions WHERE id = :id FOR UPDATE", id=transaction_id)
    if row is None or row.status != "UNDER_REVIEW":
        await audit.record(
            connection,
            PRODUCER,
            Principal("SERVICE", service=PRODUCER),
            "transaction.review_ignored",
            "transaction",
            transaction_id,
            outcome="FAILURE",
            reason=row.status if row else "UNKNOWN",
            details=details,
        )
        return
    if not approved:
        await change_status(connection, row, "REJECTED", "REVIEW_REJECTED")
        await end_workflow(connection, row)
        return
    await change_status(connection, row, "PROCESSING")
    await execute(
        connection,
        """UPDATE saga_instances
              SET step = 'POST', status = 'RUNNING', post_attempted = true, version = version + 1, attempts = 0,
                  next_attempt_at = now(), locked_until = NULL, locked_by = NULL, updated_at = now()
            WHERE transaction_id = :id""",
        id=transaction_id,
    )


async def end_workflow(connection: AsyncConnection, row: Any) -> None:
    """After a cancellation or expiry. `row` is the transaction before the change.

    A pending transaction has reserved nothing. A reviewed one gives its hold back in the workflow. The new version
    makes a worker that still holds the lease lose its next save.
    """
    await release_limits(connection, row.id)
    reserved = row.status == "UNDER_REVIEW"
    await execute(
        connection,
        """UPDATE saga_instances
              SET step = :step, status = :status, version = version + 1, attempts = 0, next_attempt_at = now(),
                  locked_until = NULL, locked_by = NULL, updated_at = now()
            WHERE transaction_id = :id""",
        step="COMPENSATE" if reserved else "DONE",
        status="COMPENSATING" if reserved else "COMPENSATED",
        id=row.id,
    )
