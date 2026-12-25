"""Use cases: request a run, carry it out, and follow what it found."""

import json
import logging
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from dtps_kit import audit
from dtps_kit.auth import Principal
from dtps_kit.db import Database, execute, fetch_all, fetch_one
from dtps_kit.errors import conflict, not_found
from dtps_kit.events import Event, publish
from dtps_kit.ids import new_id
from dtps_kit.web import stale
from prometheus_client import Gauge, Histogram
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from reconciliation_service.checks import Checks, Found, Scope
from reconciliation_service.domain import GRACE, OVERLAP, SEVERITY, Difference

log = logging.getLogger(__name__)
PRODUCER = "reconciliation-service"
type Trigger = Literal["SCHEDULED", "MANUAL", "RECOVERY"]
type Remembered = Literal["NEW", "KNOWN", "ACCEPTED"]
LAST_SUCCESS = Gauge("reconciliation_last_success_timestamp", "Time of the last run that could compare everything")
OPEN = Gauge("reconciliation_discrepancies_open", "Discrepancies that nobody has closed", ["severity"])
SECONDS = Histogram("reconciliation_run_seconds", "Duration of a run", buckets=(0.1, 0.5, 1, 5, 15, 60, 300, 900))
TOO_LONG = timedelta(hours=1)


class Reconciliation:
    def __init__(self, db: Database, checks: Checks) -> None:
        self._db, self._checks = db, checks

    # Runs. The row with status RUNNING is also the order to carry it out, so a crash loses nothing

    async def request(self, trigger: Trigger, actor: Principal | None = None, ip: str | None = None) -> Row[Any]:
        async def work(connection: AsyncConnection) -> Row[Any]:
            if trigger == "RECOVERY":  # the restored database may remember a run that nobody carries out
                await execute(
                    connection,
                    """UPDATE reconciliation_runs SET status = 'FAILED', error = 'INTERRUPTED', finished_at = now()
                        WHERE status = 'RUNNING'""",
                )
            created = await fetch_one(
                connection,
                """INSERT INTO reconciliation_runs (id, trigger, status, cutoff_at, requested_by)
                   VALUES (:id, :trigger, 'RUNNING', :cutoff, :by) ON CONFLICT DO NOTHING RETURNING *""",
                id=new_id(),
                trigger=trigger,
                cutoff=datetime.now(UTC) - GRACE,
                by=actor.uid if actor else None,
            )
            if created is None:
                raise conflict("RUN_IN_PROGRESS", "A reconciliation is already running")
            if actor:
                await audit.record(
                    connection, PRODUCER, actor, "reconciliation.run", "reconciliation_run", created.id, source_ip=ip
                )
            return created

        return await self._db.run(work)

    async def schedule(self) -> int:
        async with self._db.transaction() as connection:
            running = await fetch_one(connection, "SELECT id FROM reconciliation_runs WHERE status = 'RUNNING'")
        if running is None:
            await self.request("SCHEDULED")
        return 0

    async def work(self) -> int:
        """Carries out the requested run, if there is one."""
        async with self._db.transaction() as connection:
            run = await fetch_one(connection, "SELECT * FROM reconciliation_runs WHERE status = 'RUNNING'")
        if run is None:
            await self.measure()
            return 0
        started = time.monotonic()
        try:
            if datetime.now(UTC) - run.started_at > TOO_LONG:
                raise TimeoutError("the run did not end within an hour")
            scope = await self._scope(run)
            found = await self._checks.run(scope)
            await self._finish(run, scope, found)
        except Exception as error:
            # Never PASSED without having compared everything
            log.exception("reconciliation failed", extra={"error_type": type(error).__name__})
            await self._fail(run, type(error).__name__)
        SECONDS.observe(time.monotonic() - started)
        await self.measure()
        return 1

    async def _scope(self, run: Row[Any]) -> Scope:
        """People and recoveries compare everything. The schedule does so once a day, and otherwise what changed."""
        if run.trigger == "RECOVERY":
            newest = await self._checks.newest()
            return Scope(min(run.cutoff_at, newest - GRACE) if newest else run.cutoff_at, None)
        if run.trigger == "MANUAL":
            return Scope(run.cutoff_at, None)
        async with self._db.transaction() as connection:
            last = await fetch_one(
                connection,
                """SELECT max(cutoff_at) AS any, max(cutoff_at) FILTER (WHERE checks->>'scope' = 'FULL') AS full
                     FROM reconciliation_runs WHERE status IN ('PASSED','DISCREPANCIES')""",
            )
        night = run.started_at.replace(hour=2, minute=0, second=0, microsecond=0)
        if night > run.started_at:
            night -= timedelta(days=1)
        if last is None or last.full is None or last.full + GRACE < night:
            return Scope(run.cutoff_at, None)
        return Scope(run.cutoff_at, last.any - OVERLAP)

    async def _finish(self, run: Row[Any], scope: Scope, found: Found) -> None:
        differences = [d for check in found.values() for d in check]

        async def work(connection: AsyncConnection) -> int:
            kinds = [await self._remember(connection, run.id, d) for d in differences]
            # What a person has accepted counts in `checks`, but does not fail every run from now on. Otherwise one old
            # entry that nobody may change would hide new problems, and no restore could be finished any more
            passed = all(kind == "ACCEPTED" for kind in kinds)
            checks = {"scope": "FULL" if scope.since is None else "CHANGES"} | {k: len(v) for k, v in found.items()}
            await self._end(connection, run, "PASSED" if passed else "DISCREPANCIES", checks, kinds.count("NEW"))
            return len(kinds) - kinds.count("ACCEPTED")

        if open_ := await self._db.run(work):
            log.error("the records do not agree", extra={"count": open_})

    @staticmethod
    async def _remember(connection: AsyncConnection, run: UUID, difference: Difference) -> Remembered:
        """One open case for each problem."""
        values = {
            "fingerprint": difference.fingerprint,
            "expected": json.dumps(dict(difference.expected)),
            "actual": json.dumps(dict(difference.actual)),
        }
        accepted = await fetch_one(
            connection,
            """SELECT 1 AS one FROM reconciliation_discrepancies WHERE fingerprint = :fingerprint
                  AND status = 'ACCEPTED' AND expected = CAST(:expected AS jsonb) AND actual = CAST(:actual AS jsonb)
                LIMIT 1""",
            **values,
        )
        if accepted:
            return "ACCEPTED"
        row = (
            await execute(
                connection,
                """INSERT INTO reconciliation_discrepancies
                          (id, fingerprint, first_run_id, last_run_id, type, severity, entity_id, expected, actual)
                   VALUES (:id, :fingerprint, :run, :run, :type, :severity, :entity,
                           CAST(:expected AS jsonb), CAST(:actual AS jsonb))
                   ON CONFLICT (fingerprint) WHERE status IN ('OPEN','INVESTIGATING') DO UPDATE
                      SET last_run_id = excluded.last_run_id, expected = excluded.expected, actual = excluded.actual,
                          severity = excluded.severity
                   RETURNING *""",
                id=new_id(),
                run=run,
                type=difference.type,
                severity=difference.level,
                entity=difference.entity if isinstance(difference.entity, UUID) else None,
                **values,
            )
        ).one()
        if row.first_run_id != run:
            return "KNOWN"
        data = {
            "discrepancy_id": str(row.id),
            "run_id": str(run),
            "type": row.type,
            "severity": row.severity,
            "entity_id": str(row.entity_id) if row.entity_id else None,
        }
        await publish(
            connection,
            Event("reconciliation.discrepancy_detected", PRODUCER, "discrepancy", row.id, 1, data, None, key=run),
        )
        return "NEW"

    async def _fail(self, run: Row[Any], error: str) -> None:
        async def work(connection: AsyncConnection) -> None:
            await self._end(connection, run, "FAILED", {}, 0, error)

        await self._db.run(work)

    @staticmethod
    async def _end(
        connection: AsyncConnection, run: Row[Any], status: str, checks: dict[str, Any], new: int, error: Any = None
    ) -> None:
        changed = await execute(
            connection,
            """UPDATE reconciliation_runs SET status = :status, checks = CAST(:checks AS jsonb), error = :error,
                      finished_at = now() WHERE id = :id AND status = 'RUNNING'""",
            status=status,
            checks=json.dumps(checks),
            error=error,
            id=run.id,
        )
        if changed.rowcount != 1:
            raise RuntimeError("the run was ended by another process")
        data = {
            "run_id": str(run.id),
            "trigger": run.trigger,
            "status": status,
            "found": sum(v for k, v in checks.items() if k != "scope"),
            "new": new,
        }
        await publish(connection, Event("reconciliation.run_completed", PRODUCER, "run", run.id, 1, data, None))

    async def measure(self) -> None:
        async with self._db.transaction() as connection:
            last = await fetch_one(
                connection,
                """SELECT max(finished_at) AS at FROM reconciliation_runs WHERE status IN ('PASSED','DISCREPANCIES')""",
            )
            rows = await fetch_all(
                connection,
                """SELECT severity, count(*) AS number FROM reconciliation_discrepancies
                    WHERE status IN ('OPEN','INVESTIGATING') GROUP BY severity""",
            )
        if last and last.at:
            LAST_SUCCESS.set(last.at.timestamp())
        counts = {r.severity: r.number for r in rows}
        for severity in {*SEVERITY.values()}:
            OPEN.labels(severity).set(counts.get(severity, 0))

    # Reading and following up

    async def runs(self, before: UUID | None, limit: int) -> Sequence[Row[Any]]:
        async with self._db.transaction() as connection:
            return await fetch_all(
                connection,
                """SELECT * FROM reconciliation_runs WHERE CAST(:before AS uuid) IS NULL OR id < :before
                    ORDER BY id DESC LIMIT :limit""",
                before=before,
                limit=limit + 1,
            )

    async def show(self, identifier: UUID) -> Row[Any]:
        async with self._db.transaction() as connection:
            run = await fetch_one(connection, "SELECT * FROM reconciliation_runs WHERE id = :id", id=identifier)
        if run is None:
            raise not_found()
        return run

    async def discrepancies(
        self, status: str | None, severity: str | None, before: UUID | None, limit: int
    ) -> Sequence[Row[Any]]:
        async with self._db.transaction() as connection:
            return await fetch_all(
                connection,
                """SELECT * FROM reconciliation_discrepancies
                    WHERE (CAST(:status AS text) IS NULL OR status = :status)
                      AND (CAST(:severity AS text) IS NULL OR severity = :severity)
                      AND (CAST(:before AS uuid) IS NULL OR id < :before) ORDER BY id DESC LIMIT :limit""",
                status=status,
                severity=severity,
                before=before,
                limit=limit + 1,
            )

    async def follow(
        self, actor: Principal, identifier: UUID, version: int, status: str, note: str, ip: str | None
    ) -> Row[Any]:
        """Closes a case or records progress. It never changes money: corrections are adjustments or reversals."""

        async def work(connection: AsyncConnection) -> Row[Any]:
            found = await fetch_one(
                connection, "SELECT * FROM reconciliation_discrepancies WHERE id = :id FOR UPDATE", id=identifier
            )
            if found is None:
                raise not_found()
            if found.version != version:
                raise stale()
            if found.status not in {"OPEN", "INVESTIGATING"}:
                raise conflict("INVALID_STATUS", f"The discrepancy is already {found.status}")
            entry = {"at": datetime.now(UTC).isoformat(), "by": f"usr_{actor.uid.hex}", "status": status, "note": note}
            await audit.record(
                connection,
                PRODUCER,
                actor,
                "reconciliation.follow_up",
                "discrepancy",
                identifier,
                reason=note,
                source_ip=ip,
                details={"from": found.status, "to": status, "type": found.type},
            )
            return (
                await execute(
                    connection,
                    """UPDATE reconciliation_discrepancies
                          SET status = :status, notes = notes || CAST(:entry AS jsonb), updated_by = :by,
                              version = version + 1,
                              resolved_at = CASE WHEN :status = 'INVESTIGATING' THEN NULL ELSE now() END
                        WHERE id = :id RETURNING *""",
                    status=status,
                    entry=json.dumps([entry]),
                    by=actor.uid,
                    id=identifier,
                )
            ).one()

        return await self._db.run(work)
