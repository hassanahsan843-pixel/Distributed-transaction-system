"""Use cases of the ledger.

Lock order for every command (Blueprint 6.4):
journal header, ledger accounts by ascending ID, hold, balances by ascending account ID.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from dtps_kit import audit
from dtps_kit.auth import Principal
from dtps_kit.db import Database, execute, fetch_all, fetch_one
from dtps_kit.errors import ApiError, not_found
from dtps_kit.events import Event, publish, timestamp
from dtps_kit.failpoints import failpoint
from dtps_kit.ids import encode, new_id
from dtps_kit.money import Money
from prometheus_client import Counter
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from ledger_service.domain import HoldResult, JournalType, LedgerAccount, Posting, PostResult, accounts_fit, usable

PRODUCER = "ledger-service"
COMMANDS = Counter("ledger_commands_total", "Commands by result", ["command", "result"])
REPLAYS = Counter("ledger_command_replayed_total", "Commands that had already been done", ["command"])
_ENTRY = """SELECT e.id, e.journal_id, j.journal_type AS type, j.transaction_id, e.line_no,
                   e.ledger_account_id AS account_id, e.side, e.amount, e.currency, e.balance_after, j.posted_at
              FROM journal_entries e JOIN journal_transactions j ON j.id = e.journal_id"""


@dataclass(frozen=True)
class Posted:
    result: PostResult
    journal_id: UUID | None = None
    posted_at: datetime | None = None
    replayed: bool = False


class Refusal(Exception):
    """A definite refusal. Leaves the unit of work, so everything in it is rolled back."""

    def __init__(self, result: str) -> None:
        super().__init__(result)
        self.result = result


async def lock_accounts(connection: AsyncConnection, *ids: UUID) -> dict[UUID, LedgerAccount]:
    rows = await fetch_all(
        connection,
        "SELECT id, kind, status, currency FROM ledger_accounts WHERE id = ANY(:ids) ORDER BY id FOR SHARE",
        ids=list(ids),
    )
    return {r.id: LedgerAccount(r.id, r.kind, r.status, r.currency) for r in rows}


async def guard_system_debit(connection: AsyncConnection, transaction_id: UUID) -> None:
    """Money from a system account has no hold to lock, so posting and releasing meet at this lock instead."""
    await execute(
        connection,
        "SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))",
        key=f"system-debit:{transaction_id}",
    )


def balance_changed(row: Any, transaction_id: UUID, cause: str, currency: str) -> Event:
    data = {
        "account_id": encode("acc", row.ledger_account_id),
        "transaction_id": encode("txn", transaction_id),
        "cause": cause,
        "currency": currency,
        "posted": str(Money(row.posted, currency)),
        "held": str(Money(row.held, currency)),
        "available": str(Money(row.available, currency)),
    }
    return Event("ledger.balance_changed", PRODUCER, "ledger_account", row.ledger_account_id, row.version, data, "acc")


async def end_hold(connection: AsyncConnection, hold: Any, status: Literal["RELEASED", "EXPIRED"]) -> None:
    """The caller has locked the hold and it is ACTIVE."""
    await execute(
        connection, "UPDATE holds SET status = :status, updated_at = now() WHERE id = :id", status=status, id=hold.id
    )
    balance = (
        await execute(
            connection,
            """UPDATE balance_projections b
                  SET held = b.held - :amount, version = b.version + 1, updated_at = now()
                 FROM ledger_accounts a WHERE b.ledger_account_id = :account AND a.id = b.ledger_account_id
               RETURNING b.*, a.currency""",
            amount=hold.amount,
            account=hold.ledger_account_id,
        )
    ).one()
    await publish(connection, balance_changed(balance, hold.transaction_id, f"HOLD_{status}", balance.currency))


class Ledger:
    def __init__(self, db: Database) -> None:
        self._db = db

    # Commands of the Transaction Service. Each is identified by its transaction ID and safe to repeat

    async def place_hold(
        self, transaction_id: UUID, kind: JournalType, account_id: UUID, money: Money, seconds: int
    ) -> tuple[HoldResult, bool]:
        """The result, and whether the hold already existed."""

        async def work(connection: AsyncConnection) -> tuple[HoldResult, bool]:
            account = (await lock_accounts(connection, account_id)).get(account_id)
            known = await self._known_hold(connection, transaction_id, account_id, money)
            if known:
                return known, True
            if account is None or account.kind != "CUSTOMER" or not usable(kind, account):
                return "ACCOUNT_NOT_ACTIVE", False
            if account.currency != money.currency:
                return "COMMAND_CONFLICT", False
            created = await fetch_one(
                connection,
                """INSERT INTO holds (id, transaction_id, ledger_account_id, amount, status, expires_at)
                   VALUES (:id, :transaction, :account, :amount, 'ACTIVE', now() + make_interval(secs => :seconds))
                   ON CONFLICT (transaction_id) DO NOTHING RETURNING id""",
                id=new_id(),
                transaction=transaction_id,
                account=account_id,
                amount=money.amount,
                seconds=seconds,
            )
            if created is None:  # the same command ran at the same moment
                known = await self._known_hold(connection, transaction_id, account_id, money)
                if known is None:
                    raise RuntimeError("the conflicting hold has disappeared")
                return known, True
            # Check and change are one statement, so two transfers cannot both use the same money (BR-01)
            balance = await fetch_one(
                connection,
                """UPDATE balance_projections SET held = held + :amount, version = version + 1, updated_at = now()
                    WHERE ledger_account_id = :account AND posted - held >= :amount RETURNING *""",
                amount=money.amount,
                account=account_id,
            )
            if balance is None:
                raise Refusal("INSUFFICIENT_FUNDS")
            await publish(connection, balance_changed(balance, transaction_id, "HOLD_PLACED", money.currency))
            return "ACTIVE", False

        try:
            result, replayed = await self._db.run(work)
        except Refusal:
            result, replayed = "INSUFFICIENT_FUNDS", False
        COMMANDS.labels("hold", result).inc()
        if replayed:
            REPLAYS.labels("hold").inc()
        failpoint("ledger.after_hold")
        return result, replayed

    @staticmethod
    async def _known_hold(
        connection: AsyncConnection, transaction_id: UUID, account_id: UUID, money: Money
    ) -> HoldResult | None:
        hold = await fetch_one(connection, "SELECT * FROM holds WHERE transaction_id = :id", id=transaction_id)
        if hold is None:
            return None
        if (hold.ledger_account_id, hold.amount) != (account_id, money.amount):
            return "COMMAND_CONFLICT"
        return "ACTIVE" if hold.status == "ACTIVE" else "HOLD_CLOSED"

    async def release_hold(
        self, transaction_id: UUID, account_id: UUID, money: Money
    ) -> tuple[Literal["RELEASED", "ALREADY_CAPTURED"], UUID | None]:
        async def work(connection: AsyncConnection) -> tuple[Literal["RELEASED", "ALREADY_CAPTURED"], UUID | None]:
            account = (await lock_accounts(connection, account_id)).get(account_id)
            if account is None:
                raise not_found()
            if account.kind == "SYSTEM":
                await guard_system_debit(connection, transaction_id)
                journal = await self._journal_of(connection, transaction_id)
                if journal:
                    return "ALREADY_CAPTURED", journal.id
            # A released hold that never was active: it blocks a command that is still on its way
            blocked = await fetch_one(
                connection,
                """INSERT INTO holds (id, transaction_id, ledger_account_id, amount, status, expires_at)
                   VALUES (:id, :transaction, :account, :amount, 'RELEASED', now())
                   ON CONFLICT (transaction_id) DO NOTHING RETURNING id""",
                id=new_id(),
                transaction=transaction_id,
                account=account_id,
                amount=money.amount,
            )
            if blocked:
                return "RELEASED", None
            hold = (
                await execute(
                    connection, "SELECT * FROM holds WHERE transaction_id = :id FOR UPDATE", id=transaction_id
                )
            ).one()
            if hold.status == "CAPTURED":
                journal = await self._journal_of(connection, transaction_id)
                return "ALREADY_CAPTURED", journal.id if journal else None
            if hold.status == "ACTIVE":
                await end_hold(connection, hold, "RELEASED")
            return "RELEASED", None

        result = await self._db.run(work)
        COMMANDS.labels("release", result[0]).inc()
        return result

    @staticmethod
    async def _journal_of(connection: AsyncConnection, transaction_id: UUID) -> Row[Any] | None:
        return await fetch_one(
            connection, "SELECT * FROM journal_transactions WHERE transaction_id = :id", id=transaction_id
        )

    async def expire_holds(self, limit: int = 100) -> int:
        """One hold in one unit of work, so that locks are short and follow the general order."""
        async with self._db.transaction() as connection:
            due = await fetch_all(
                connection,
                """SELECT id, ledger_account_id FROM holds WHERE status = 'ACTIVE' AND expires_at <= now()
                    ORDER BY expires_at LIMIT :limit""",
                limit=limit,
            )

        expired = 0
        for found in due:

            async def work(connection: AsyncConnection, found: Any = found) -> int:
                await lock_accounts(connection, found.ledger_account_id)
                hold = await fetch_one(
                    connection,
                    "SELECT * FROM holds WHERE id = :id AND status = 'ACTIVE' FOR UPDATE SKIP LOCKED",
                    id=found.id,
                )
                if hold is None:
                    return 0
                await end_hold(connection, hold, "EXPIRED")
                return 1

            expired += await self._db.run(work)
        return expired

    async def post(self, posting: Posting) -> Posted:
        async def work(connection: AsyncConnection) -> Posted:
            return await self._post(connection, posting)

        try:
            posted = await self._db.run(work)
        except Refusal as refusal:
            posted = Posted(refusal.result)  # type: ignore[arg-type]
        COMMANDS.labels("post", posted.result).inc()
        if posted.replayed:
            REPLAYS.labels("post").inc()
        failpoint("ledger.after_post")
        return posted

    async def _post(self, connection: AsyncConnection, posting: Posting) -> Posted:
        journal_id = new_id()
        journal = await fetch_one(
            connection,
            """INSERT INTO journal_transactions
                      (id, transaction_id, journal_type, currency, reverses_journal_id, correlation_id, description)
               SELECT :id, :transaction, :type, :currency, CAST(:reverses AS uuid), :correlation, :description
                WHERE CAST(:reverses AS uuid) IS NULL
                   OR EXISTS (SELECT 1 FROM journal_transactions WHERE id = CAST(:reverses AS uuid))
               ON CONFLICT DO NOTHING RETURNING posted_at""",
            id=journal_id,
            transaction=posting.transaction_id,
            type=posting.journal_type,
            currency=posting.money.currency,
            reverses=posting.reverses_journal_id,
            correlation=posting.correlation_id,
            description=posting.description,
        )
        if journal is None:
            return await self._replay(connection, posting)

        accounts = await lock_accounts(connection, posting.debit, posting.credit)
        debited, credited = accounts.get(posting.debit), accounts.get(posting.credit)
        if not usable(posting.journal_type, debited):
            raise Refusal("ACCOUNT_NOT_ACTIVE")
        if not usable(posting.journal_type, credited):
            raise Refusal("DESTINATION_UNAVAILABLE")
        if debited is None or credited is None:
            raise RuntimeError("unreachable: missing accounts are not usable")
        if (
            not accounts_fit(posting)
            or {debited.currency, credited.currency} != {posting.money.currency}
            or not await self._mirrors_original(connection, posting)
        ):
            raise Refusal("COMMAND_CONFLICT")

        await self._use_hold(connection, posting, debited)
        balances = await self._move(connection, posting, debited, credited)
        lines = [
            {
                "journal": journal_id,
                "line": number,
                "account": account.id,
                "side": side,
                "amount": posting.money.amount,
                "currency": posting.money.currency,
                "after": balances[account.id].posted if account.id in balances else None,
                "version": balances[account.id].version if account.id in balances else None,
            }
            for number, side, account in ((1, "DEBIT", debited), (2, "CREDIT", credited))
        ]
        await self._write_lines(connection, lines)
        await self._announce(connection, posting, journal_id, journal.posted_at, lines, balances)
        return Posted("POSTED", journal_id, journal.posted_at)

    async def _replay(self, connection: AsyncConnection, posting: Posting) -> Posted:
        journal = await self._journal_of(connection, posting.transaction_id)
        if journal is None:
            # The original journal is unknown, or another transaction has already reversed it
            return Posted("COMMAND_CONFLICT")
        lines = await self._lines(connection, journal.id)
        same = (journal.journal_type, journal.reverses_journal_id, lines) == (
            posting.journal_type,
            posting.reverses_journal_id,
            {("DEBIT", posting.debit, posting.money.amount), ("CREDIT", posting.credit, posting.money.amount)},
        )
        return Posted("POSTED", journal.id, journal.posted_at, True) if same else Posted("COMMAND_CONFLICT")

    @staticmethod
    async def _lines(connection: AsyncConnection, journal_id: UUID) -> set[tuple[str, UUID, Decimal]]:
        rows = await fetch_all(
            connection,
            "SELECT side, ledger_account_id, amount FROM journal_entries WHERE journal_id = :id",
            id=journal_id,
        )
        return {(r.side, r.ledger_account_id, r.amount) for r in rows}

    async def _mirrors_original(self, connection: AsyncConnection, posting: Posting) -> bool:
        """BR-04 and BR-13: the exact opposite of the original, which is not itself a reversal."""
        if (posting.journal_type == "REVERSAL") != (posting.reverses_journal_id is not None):
            return False
        if posting.reverses_journal_id is None:
            return True
        original = (
            await execute(
                connection,
                "SELECT journal_type FROM journal_transactions WHERE id = :id",
                id=posting.reverses_journal_id,
            )
        ).one()
        amount = posting.money.amount
        return original.journal_type != "REVERSAL" and await self._lines(connection, posting.reverses_journal_id) == {
            ("DEBIT", posting.credit, amount),
            ("CREDIT", posting.debit, amount),
        }

    @staticmethod
    async def _use_hold(connection: AsyncConnection, posting: Posting, debited: LedgerAccount) -> None:
        if debited.kind == "SYSTEM":
            await guard_system_debit(connection, posting.transaction_id)
            if await fetch_one(connection, "SELECT 1 FROM holds WHERE transaction_id = :id", id=posting.transaction_id):
                raise Refusal("HOLD_NOT_ACTIVE")  # the transaction was given up before this command arrived
            return
        captured = await fetch_one(
            connection,
            """UPDATE holds SET status = 'CAPTURED', updated_at = now()
                WHERE transaction_id = :id AND status = 'ACTIVE' AND ledger_account_id = :account AND amount = :amount
            RETURNING id""",
            id=posting.transaction_id,
            account=debited.id,
            amount=posting.money.amount,
        )
        if captured is None:
            raise Refusal("HOLD_NOT_ACTIVE")

    @staticmethod
    async def _move(
        connection: AsyncConnection, posting: Posting, debited: LedgerAccount, credited: LedgerAccount
    ) -> dict[UUID, Row[Any]]:
        amount = posting.money.amount
        # Account, change of posted, change of held. A debit reduces what the platform owes the customer
        changes = [(debited, -amount, -amount), (credited, amount, Decimal(0))]
        changes = [c for c in changes if c[0].kind == "CUSTOMER"]
        ids = [account.id for account, _, _ in changes]
        await execute(
            connection,
            """SELECT 1 FROM balance_projections WHERE ledger_account_id = ANY(:ids)
                ORDER BY ledger_account_id FOR UPDATE""",
            ids=ids,
        )
        rows = await fetch_all(
            connection,
            """UPDATE balance_projections b
                  SET posted = b.posted + c.posted, held = b.held + c.held, version = b.version + 1, updated_at = now()
                 FROM unnest(CAST(:ids AS uuid[]), CAST(:posted AS numeric[]), CAST(:held AS numeric[]))
                      AS c (id, posted, held)
                WHERE b.ledger_account_id = c.id RETURNING b.*""",
            ids=ids,
            posted=[posted for _, posted, _ in changes],
            held=[held for _, _, held in changes],
        )
        if len(rows) != len(changes):
            raise RuntimeError("a customer account has no balance row")
        return {r.ledger_account_id: r for r in rows}

    @staticmethod
    async def _write_lines(connection: AsyncConnection, lines: list[dict[str, Any]]) -> None:
        values = {f"{name}_{i}": value for i, line in enumerate(lines) for name, value in line.items()}
        rows = ", ".join(
            f"(:journal_{i}, :line_{i}, :account_{i}, :side_{i}, :amount_{i}, :currency_{i},"
            f" CAST(:after_{i} AS numeric), CAST(:version_{i} AS bigint))"
            for i in range(len(lines))
        )
        await execute(
            connection,
            f"""INSERT INTO journal_entries
                       (journal_id, line_no, ledger_account_id, side, amount, currency, balance_after, account_version)
                VALUES {rows}""",  # noqa: S608  only names of parameters
            **values,
        )

    @staticmethod
    async def _announce(
        connection: AsyncConnection,
        posting: Posting,
        journal_id: UUID,
        posted_at: datetime,
        lines: list[dict[str, Any]],
        balances: dict[UUID, Row[Any]],
    ) -> None:
        currency = posting.money.currency
        reverses = posting.reverses_journal_id
        journal = {
            "journal_id": encode("jrn", journal_id),
            "transaction_id": encode("txn", posting.transaction_id),
            "journal_type": posting.journal_type,
            "currency": currency,
            "reverses_journal_id": encode("jrn", reverses) if reverses else None,
            "posted_at": timestamp(posted_at),
            "entries": [
                {
                    "line_no": line["line"],
                    "account_id": encode("acc", line["account"]),
                    "side": line["side"],
                    "amount": str(posting.money),
                    "balance_after": str(Money(line["after"], currency)) if line["after"] is not None else None,
                }
                for line in lines
            ],
        }
        await publish(
            connection,
            Event(
                "ledger.journal_posted", PRODUCER, "journal", journal_id, 1, journal, "jrn", key=posting.transaction_id
            ),
            *(balance_changed(row, posting.transaction_id, "POSTING", currency) for row in balances.values()),
        )

    async def close_account(self, account_id: UUID) -> Literal["CLOSED", "BALANCE_NOT_ZERO"]:
        async with self._db.transaction() as connection:
            # Holds and postings lock this row FOR SHARE, so none can slip in between the check and the change
            account = await fetch_one(
                connection,
                "SELECT status FROM ledger_accounts WHERE id = :id AND kind = 'CUSTOMER' FOR UPDATE",
                id=account_id,
            )
            if account is None:
                raise not_found()
            if account.status == "CLOSED":
                return "CLOSED"
            empty = await fetch_one(
                connection,
                """SELECT 1 FROM balance_projections
                    WHERE ledger_account_id = :id AND posted = 0 AND held = 0 FOR UPDATE""",
                id=account_id,
            )
            if empty is None:
                return "BALANCE_NOT_ZERO"
            await execute(connection, "UPDATE ledger_accounts SET status = 'CLOSED' WHERE id = :id", id=account_id)
            return "CLOSED"

    async def recalculate(self) -> list[tuple[UUID, str]]:
        """Corrects stored balances that differ from their entries and holds, for example after someone changed them
        around the program (RB-01). The entries are never touched. Returns each account and what was done.
        """
        different = """SELECT b.ledger_account_id AS id, b.posted, b.held, e.total AS entries, h.total AS holds
              FROM balance_projections b
             CROSS JOIN LATERAL (SELECT coalesce(sum(CASE side WHEN 'CREDIT' THEN amount ELSE -amount END), 0) AS total
                                   FROM journal_entries WHERE ledger_account_id = b.ledger_account_id) e
             CROSS JOIN LATERAL (SELECT coalesce(sum(amount), 0) AS total FROM holds
                                  WHERE ledger_account_id = b.ledger_account_id AND status = 'ACTIVE') h
             WHERE (b.posted, b.held) IS DISTINCT FROM (e.total, h.total)"""
        async with self._db.transaction() as connection:
            suspects = await fetch_all(connection, f"{different} ORDER BY id")
        done = []
        for suspect in suspects:
            async with self._db.transaction() as connection:
                # With both locks no command can change this account. What it changed before is visible now
                for table, column in (("ledger_accounts", "id"), ("balance_projections", "ledger_account_id")):
                    statement = f"SELECT 1 FROM {table} WHERE {column} = :id FOR UPDATE"  # noqa: S608  constant names
                    await execute(connection, statement, id=suspect.id)
                row = await fetch_one(connection, f"{different} AND b.ledger_account_id = :id", id=suspect.id)
                if row is None:
                    continue
                if row.entries < row.holds:
                    done.append(
                        (row.id, f"NOT corrected: holds of {row.holds} are more than the entries, {row.entries}")
                    )
                    continue
                await execute(
                    connection,
                    """UPDATE balance_projections
                          SET posted = :posted, held = :held, version = version + 1, updated_at = now()
                        WHERE ledger_account_id = :id""",
                    posted=row.entries,
                    held=row.holds,
                    id=row.id,
                )
                amounts = {
                    "posted": {"before": str(row.posted), "after": str(row.entries)},
                    "held": {"before": str(row.held), "after": str(row.holds)},
                }
                await audit.record(
                    connection,
                    PRODUCER,
                    Principal("SERVICE", service=PRODUCER),
                    "balance.recalculate",
                    "account",
                    row.id,
                    details=amounts,
                )
                done.append((row.id, f"posted {row.posted} -> {row.entries}, held {row.held} -> {row.holds}"))
        return done

    # Queries

    async def balance(self, actor: Principal, account_id: UUID) -> Row[Any]:
        async with self._db.transaction() as connection:
            row = await fetch_one(
                connection,
                """SELECT a.id, a.owner_id, a.currency, b.posted, b.held, b.available, b.version, now() AS as_of
                     FROM ledger_accounts a JOIN balance_projections b ON b.ledger_account_id = a.id
                    WHERE a.id = :id""",
                id=account_id,
            )
        if row is None or (row.owner_id != actor.uid and not actor.sees_all("ledger:read-balance")):
            raise not_found()
        return row

    @staticmethod
    async def _existing(connection: AsyncConnection, account_id: UUID) -> Row[Any]:
        account = await fetch_one(connection, "SELECT * FROM ledger_accounts WHERE id = :id", id=account_id)
        if account is None:
            raise not_found()
        return account

    async def entries(
        self, account_id: UUID, start: datetime | None, end: datetime | None, before: int | None, limit: int
    ) -> Sequence[Row[Any]]:
        async with self._db.transaction() as connection:
            await self._existing(connection, account_id)
            return await fetch_all(
                connection,
                f"""{_ENTRY} WHERE e.ledger_account_id = :id
                       AND (CAST(:start AS timestamptz) IS NULL OR j.posted_at >= :start)
                       AND (CAST(:end AS timestamptz) IS NULL OR j.posted_at < :end)
                       AND (CAST(:before AS bigint) IS NULL OR e.id < :before) ORDER BY e.id DESC LIMIT :limit""",
                id=account_id,
                start=start,
                end=end,
                before=before,
                limit=limit + 1,
            )

    async def journal(self, journal_id: UUID) -> tuple[Row[Any], Sequence[Row[Any]]]:
        async with self._db.transaction() as connection:
            found = await fetch_one(connection, "SELECT * FROM journal_transactions WHERE id = :id", id=journal_id)
            if found is None:
                raise not_found()
            lines = await fetch_all(connection, f"{_ENTRY} WHERE e.journal_id = :id ORDER BY e.line_no", id=journal_id)
            return found, lines

    async def trial_balance(self) -> tuple[datetime, Sequence[Row[Any]]]:
        async with self._db.transaction() as connection:
            await execute(connection, "SET LOCAL statement_timeout = '30s'")
            rows = await fetch_all(
                connection,
                """SELECT currency, coalesce(sum(amount) FILTER (WHERE side = 'DEBIT'), 0) AS debits,
                          coalesce(sum(amount) FILTER (WHERE side = 'CREDIT'), 0) AS credits
                     FROM journal_entries GROUP BY currency ORDER BY currency""",
            )
            return (await execute(connection, "SELECT now() AS at")).one().at, rows

    async def statement(
        self, account_id: UUID, start: datetime, end: datetime, after: int | None, limit: int
    ) -> tuple[Row[Any], Decimal, Decimal, Sequence[Row[Any]]]:
        """Account, opening and closing balance, and the entries from oldest to newest.

        Entries are selected by the time of their journal but follow each other by account version. Two journals can
        commit in the opposite order of their times, so both balances are sums and not a neighbouring `balance_after`.
        """
        if start >= end:
            raise ApiError(422, "VALIDATION_ERROR", "The period must end after it starts")
        async with self._db.transaction() as connection:
            account = await self._existing(connection, account_id)
            if account.kind != "CUSTOMER":
                raise not_found()
            totals = (
                await execute(
                    connection,
                    """SELECT coalesce(sum(signed) FILTER (WHERE posted_at < :start), 0) AS opening,
                              coalesce(sum(signed), 0) AS closing
                         FROM (SELECT CASE e.side WHEN 'CREDIT' THEN e.amount ELSE -e.amount END AS signed, j.posted_at
                                 FROM journal_entries e JOIN journal_transactions j ON j.id = e.journal_id
                                WHERE e.ledger_account_id = :id AND j.posted_at < :end) s""",
                    id=account_id,
                    start=start,
                    end=end,
                )
            ).one()
            rows = await fetch_all(
                connection,
                f"""{_ENTRY} WHERE e.ledger_account_id = :id AND j.posted_at >= :start AND j.posted_at < :end
                       AND (CAST(:after AS bigint) IS NULL OR e.id > :after) ORDER BY e.id LIMIT :limit""",
                id=account_id,
                start=start,
                end=end,
                after=after,
                limit=limit + 1,
            )
            return account, totals.opening, totals.closing, rows
