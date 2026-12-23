"""Reads the published views of the Ledger and the Transaction database (ADR-012). Writes nothing there."""

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from dtps_kit.db import Database, execute, fetch_all
from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncConnection

from reconciliation_service.domain import (
    GRACE,
    LONGEST_LIFE,
    MOST_PER_CHECK,
    REVIEW_STUCK_AFTER,
    STUCK_AFTER,
    Difference,
    compare,
    first_id,
    orphans,
    unexpected,
)

BATCH = 2000
type Rows = Sequence[Row[Any]]
type Found = dict[str, list[Difference]]
_SIGNED = "sum(CASE side WHEN 'CREDIT' THEN amount ELSE -amount END)"
_CHANGED = """changed AS MATERIALIZED (
    SELECT ledger_account_id AS id FROM recon_v1.entries WHERE kind = 'CUSTOMER' AND journal_id >= :journals_since
    UNION SELECT ledger_account_id FROM recon_v1.holds WHERE id >= :holds_since AND updated_at >= :since
    UNION SELECT ledger_account_id FROM recon_v1.balances WHERE :everything)"""
# Constant text: every value is a parameter
_INSIDE_THE_LEDGER = {
    "R1": f"""WITH {_CHANGED}
        SELECT c.id AS entity, 'BALANCE_MISMATCH' AS type,
               jsonb_build_object('posted', coalesce(e.total, 0)::text) AS expected,
               jsonb_build_object('posted', b.posted::text) AS actual
          FROM changed c LEFT JOIN recon_v1.balances b ON b.ledger_account_id = c.id
          LEFT JOIN (SELECT ledger_account_id, {_SIGNED} AS total FROM recon_v1.entries
                      WHERE ledger_account_id IN (SELECT id FROM changed) GROUP BY 1) e ON e.ledger_account_id = c.id
         WHERE b.posted IS DISTINCT FROM coalesce(e.total, 0)""",
    "R2": f"""WITH {_CHANGED}
        SELECT c.id AS entity, 'HOLD_MISMATCH' AS type,
               jsonb_build_object('held', coalesce(h.total, 0)::text) AS expected,
               jsonb_build_object('held', b.held::text) AS actual
          FROM changed c JOIN recon_v1.balances b ON b.ledger_account_id = c.id
          LEFT JOIN (SELECT ledger_account_id, sum(amount) AS total FROM recon_v1.holds
                      WHERE status = 'ACTIVE' GROUP BY 1) h ON h.ledger_account_id = c.id
         WHERE b.held <> coalesce(h.total, 0)""",
    "R3": f"""SELECT j.id AS entity, 'UNBALANCED_JOURNAL' AS type,
               '{{"difference": "0", "lines": "2 or more"}}'::jsonb AS expected,
               jsonb_build_object('difference', coalesce({_SIGNED}, 0)::text, 'lines', count(e.id)) AS actual
          FROM recon_v1.journals j LEFT JOIN recon_v1.entries e ON e.journal_id = j.id
         WHERE :everything OR j.id >= :journals_since
         GROUP BY j.id HAVING count(e.id) < 2 OR count(DISTINCT e.currency) <> 1 OR {_SIGNED} <> 0""",
    "R4": f"""SELECT currency AS entity, 'TRIAL_BALANCE' AS type, '{{"difference": "0"}}'::jsonb AS expected,
               jsonb_build_object('difference', {_SIGNED}::text) AS actual
          FROM recon_v1.entries WHERE :everything GROUP BY currency HAVING {_SIGNED} <> 0""",
    "R7": """WITH recent AS (SELECT * FROM recon_v1.journals WHERE :everything OR id >= :journals_since)
        SELECT transaction_id AS entity, 'DUPLICATE_POSTING' AS type, '{"journals": 1}'::jsonb AS expected,
               jsonb_build_object('journals', count(*)) AS actual
          FROM recon_v1.journals WHERE transaction_id IN (SELECT transaction_id FROM recent)
         GROUP BY 1 HAVING count(*) > 1
        UNION ALL
        SELECT reverses_journal_id, 'DUPLICATE_POSTING', '{"reversals": 1}'::jsonb,
               jsonb_build_object('reversals', count(*))
          FROM recon_v1.journals WHERE reverses_journal_id IN (SELECT reverses_journal_id FROM recent)
         GROUP BY 1 HAVING count(*) > 1""",
    "R10": f"""WITH {_CHANGED}
        SELECT * FROM (
            SELECT DISTINCT ON (ledger_account_id) ledger_account_id AS entity, 'VERSION_GAP' AS type,
                   jsonb_build_object('entry_id', id, 'balance_after', running::text) AS expected,
                   jsonb_build_object('entry_id', id, 'balance_after', balance_after::text) AS actual
              FROM (SELECT *, {_SIGNED} OVER (PARTITION BY ledger_account_id ORDER BY account_version, id) AS running
                      FROM recon_v1.entries WHERE ledger_account_id IN (SELECT id FROM changed)) s
             WHERE balance_after IS DISTINCT FROM running ORDER BY ledger_account_id, account_version, id) first""",
}  # fmt: skip
_JOURNALS = """SELECT j.id, j.transaction_id, j.journal_type, j.currency,
                      (array_agg(e.ledger_account_id) FILTER (WHERE e.side = 'DEBIT'))[1] AS debit,
                      (array_agg(e.ledger_account_id) FILTER (WHERE e.side = 'CREDIT'))[1] AS credit,
                      coalesce(sum(e.amount) FILTER (WHERE e.side = 'DEBIT'), 0) AS amount
                 FROM recon_v1.journals j LEFT JOIN recon_v1.entries e ON e.journal_id = j.id
                WHERE j.transaction_id = ANY(:ids)
                GROUP BY j.id, j.transaction_id, j.journal_type, j.currency"""
_ACTIVE_HOLDS = "SELECT * FROM recon_v1.holds WHERE status = 'ACTIVE' AND updated_at < :cutoff"


@dataclass(frozen=True)
class Scope:
    cutoff: datetime
    since: datetime | None  # None compares everything


class Checks:
    def __init__(self, ledger: Database, transactions: Database, seconds: int = 600) -> None:
        self._ledger, self._transactions, self._seconds = ledger, transactions, seconds

    @asynccontextmanager
    async def _reading(self, database: Database, snapshot: bool = False) -> AsyncIterator[AsyncConnection]:
        async with database.transaction() as connection:
            level = "REPEATABLE READ" if snapshot else "READ COMMITTED"
            await execute(connection, f"SET TRANSACTION ISOLATION LEVEL {level}, READ ONLY")
            await execute(connection, f"SET LOCAL statement_timeout = '{self._seconds:d}s'")
            yield connection

    async def newest(self) -> datetime | None:
        """The last sign of life in both databases. After a restore, this is the time that was restored."""
        async with self._reading(self._transactions) as connection:
            one = await connection.scalar(text("SELECT max(updated_at) FROM recon_v1.transactions"))
        async with self._reading(self._ledger) as connection:
            two = await connection.scalar(text("SELECT max(posted_at) FROM recon_v1.journals"))
        return max((moment for moment in (one, two) if moment), default=None)

    async def run(self, scope: Scope) -> Found:
        found = await self._inside_the_ledger(scope)
        found["R5"] = await self._posted_transactions(scope)
        found["R6"] = await self._journals(scope)
        found["R8"] = await self._stuck(scope)
        found["R9"] = await self._holds(scope)
        return found

    async def _inside_the_ledger(self, scope: Scope) -> Found:
        """One snapshot, so that live traffic cannot look like a difference."""
        since = scope.since or scope.cutoff
        values = {
            "everything": scope.since is None,
            "since": since,
            "journals_since": first_id(since),
            "holds_since": first_id(since - LONGEST_LIFE),
        }
        found: Found = {}
        async with self._reading(self._ledger, snapshot=True) as connection:
            for check, statement in _INSIDE_THE_LEDGER.items():
                used = {k: v for k, v in values.items() if f":{k}" in statement}
                rows = await fetch_all(connection, f"{statement} LIMIT {MOST_PER_CHECK}", **used)
                found[check] = [Difference(r.type, r.entity, r.expected, r.actual) for r in rows]
        return found

    async def _batches(self, database: Database, statement: str, start: UUID, **values: Any) -> AsyncIterator[Rows]:
        """Short reads in the order of the primary key, so that no snapshot stays open for long."""
        after = start
        while True:
            async with self._reading(database) as connection:
                rows = await fetch_all(
                    connection, f"{statement} AND id > :after ORDER BY id LIMIT {BATCH}", after=after, **values
                )
            if rows:
                yield rows
            if len(rows) < BATCH:
                return
            after = rows[-1].id

    async def _transactions_of(self, ids: Sequence[UUID]) -> Rows:
        async with self._reading(self._transactions) as connection:
            return await fetch_all(connection, "SELECT * FROM recon_v1.transactions WHERE id = ANY(:ids)", ids=ids)

    async def _journals_of(self, ids: Sequence[UUID]) -> Rows:
        async with self._reading(self._ledger) as connection:
            return await fetch_all(connection, _JOURNALS, ids=ids)

    @staticmethod
    async def _confirmed(
        first: list[Difference], again: Callable[[list[UUID]], Awaitable[list[Difference]]]
    ) -> list[Difference]:
        """Two databases have no common snapshot. Only what is still wrong on a second look counts."""
        ids = [UUID(str(d.entity)) for d in first]
        return await again(ids) if ids else []

    def _start(self, scope: Scope) -> UUID:
        return first_id(scope.since - LONGEST_LIFE) if scope.since else UUID(int=0)

    async def _posted_transactions(self, scope: Scope) -> list[Difference]:
        async def again(ids: list[UUID]) -> list[Difference]:
            return compare(await self._transactions_of(ids), await self._journals_of(ids))

        found: list[Difference] = []
        statement = """SELECT * FROM recon_v1.transactions
                        WHERE status IN ('POSTED','COMPLETED','REVERSED') AND updated_at < :cutoff"""
        async for rows in self._batches(self._transactions, statement, self._start(scope), cutoff=scope.cutoff):
            found += await self._confirmed(compare(rows, await self._journals_of([r.id for r in rows])), again)
            if len(found) >= MOST_PER_CHECK:
                break
        return found[:MOST_PER_CHECK]

    async def _journals(self, scope: Scope) -> list[Difference]:
        async def again(ids: list[UUID]) -> list[Difference]:
            return unexpected(await self._journals_of(ids), await self._transactions_of(ids))

        found: list[Difference] = []
        statement = "SELECT * FROM recon_v1.journals WHERE posted_at < :cutoff"
        async for rows in self._batches(self._ledger, statement, self._start(scope), cutoff=scope.cutoff):
            transactions = await self._transactions_of([r.transaction_id for r in rows])
            found += await self._confirmed(unexpected(rows, transactions), again)
            if len(found) >= MOST_PER_CHECK:
                break
        return found[:MOST_PER_CHECK]

    async def _stuck(self, scope: Scope) -> list[Difference]:
        now = scope.cutoff + GRACE
        async with self._reading(self._transactions) as connection:
            rows = await fetch_all(
                connection,
                f"""SELECT t.id, t.status, t.updated_at, s.step, s.attempts
                      FROM recon_v1.transactions t LEFT JOIN recon_v1.sagas s ON s.transaction_id = t.id
                     WHERE t.status IN ('PENDING','VALIDATING','RISK_CHECK','UNDER_REVIEW','PROCESSING','POSTED')
                       AND t.updated_at < CASE t.status WHEN 'UNDER_REVIEW' THEN CAST(:review AS timestamptz)
                                                        ELSE CAST(:other AS timestamptz) END
                     ORDER BY t.id LIMIT {MOST_PER_CHECK}""",
                review=now - REVIEW_STUCK_AFTER,
                other=now - STUCK_AFTER,
            )
        return [
            Difference(
                "STUCK_TRANSACTION",
                r.id,
                {"finished": True},
                {"status": r.status, "step": r.step, "since": r.updated_at.isoformat()},
            )
            for r in rows
        ]

    async def _holds(self, scope: Scope) -> list[Difference]:
        async def look(only: list[UUID] | None = None) -> list[Difference]:
            async with self._reading(self._ledger) as connection:
                holds = await fetch_all(connection, _ACTIVE_HOLDS, cutoff=scope.cutoff)
            wanted = [h for h in holds if only is None or h.transaction_id in only]
            return orphans(wanted, await self._transactions_of([h.transaction_id for h in wanted]), scope.cutoff)

        return (await self._confirmed(await look(), look))[:MOST_PER_CHECK]
