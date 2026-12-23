"""Use cases of the ledger. Lock order: ledger account, then balance (Blueprint 6.4)."""

from typing import Any, Literal
from uuid import UUID

from dtps_kit.auth import Principal
from dtps_kit.db import Database, execute, fetch_one
from dtps_kit.errors import not_found
from sqlalchemy import Row


class Ledger:
    def __init__(self, db: Database) -> None:
        self._db = db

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
