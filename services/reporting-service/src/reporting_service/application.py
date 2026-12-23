"""Questions about history and the audit log."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from dtps_kit.auth import Principal
from dtps_kit.db import Database, fetch_all, fetch_one
from dtps_kit.errors import not_found
from sqlalchemy import Row


@dataclass(frozen=True)
class AuditFilter:
    actor_id: str | None = None
    target_id: str | None = None
    action: str | None = None
    correlation_id: UUID | None = None
    outcome: str | None = None
    occurred_from: datetime | None = None
    occurred_to: datetime | None = None


class Reports:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def balance_history(
        self, actor: Principal, account: UUID, before: int | None, limit: int
    ) -> tuple[str, Sequence[Row[Any]], datetime | None]:
        """Currency, points, and the time of the newest balance in this database."""
        async with self._db.transaction() as connection:
            known = await fetch_one(connection, "SELECT * FROM dim_accounts WHERE account_id = :id", id=account)
            if known is None or not (known.owner_id == actor.uid or actor.sees_all("reports:read-balances")):
                raise not_found()
            rows = await fetch_all(
                connection,
                """SELECT version AS id, * FROM balance_history
                    WHERE account_id = :id AND (CAST(:before AS bigint) IS NULL OR version < :before)
                    ORDER BY version DESC LIMIT :limit""",
                id=account,
                before=before,
                limit=limit + 1,
            )
            newest = await fetch_one(
                connection,
                "SELECT occurred_at FROM balance_history WHERE account_id = :id ORDER BY version DESC LIMIT 1",
                id=account,
            )
        return known.currency, rows, newest.occurred_at if newest else None

    async def audit(self, wanted: AuditFilter, before: UUID | None, limit: int) -> Sequence[Row[Any]]:
        """Newest first. Event IDs grow with time, so they are the cursor."""
        async with self._db.transaction() as connection:
            return await fetch_all(
                connection,
                """SELECT event_id AS id, * FROM audit.audit_logs
                    WHERE (CAST(:actor_id AS text) IS NULL OR actor_id = :actor_id)
                      AND (CAST(:target_id AS text) IS NULL OR target_id = :target_id)
                      AND (CAST(:action AS text) IS NULL OR action = :action)
                      AND (CAST(:correlation_id AS uuid) IS NULL OR correlation_id = :correlation_id)
                      AND (CAST(:outcome AS text) IS NULL OR outcome = :outcome)
                      AND (CAST(:occurred_from AS timestamptz) IS NULL OR occurred_at >= :occurred_from)
                      AND (CAST(:occurred_to AS timestamptz) IS NULL OR occurred_at < :occurred_to)
                      AND (CAST(:before AS uuid) IS NULL OR event_id < :before)
                    ORDER BY event_id DESC LIMIT :limit""",
                **wanted.__dict__,
                before=before,
                limit=limit,
            )

    async def transaction_audit(self, target: str) -> Sequence[Row[Any]]:
        """Also finds what happened under the same correlation ID, such as limits or approvals."""
        async with self._db.transaction() as connection:
            rows = await fetch_all(
                connection,
                """SELECT event_id AS id, * FROM audit.audit_logs
                    WHERE target_id = :target OR correlation_id IN
                          (SELECT correlation_id FROM audit.audit_logs WHERE target_id = :target)
                    ORDER BY occurred_at, event_id LIMIT 500""",
                target=target,
            )
        if not rows:
            raise not_found()
        return rows
