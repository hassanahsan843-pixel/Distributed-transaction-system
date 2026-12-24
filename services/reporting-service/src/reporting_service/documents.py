"""Statements and reports as files, made in the background (FR-12)."""

import csv
import io
import json
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final, Literal, Protocol
from urllib.parse import urlencode
from uuid import UUID

from dtps_kit import audit
from dtps_kit.auth import Principal
from dtps_kit.db import Database, execute, fetch_all, fetch_one
from dtps_kit.errors import invalid, not_found
from dtps_kit.http import Refused, ServiceClient, UnknownOutcome
from dtps_kit.ids import encode, new_id
from dtps_kit.storage import StorageError
from prometheus_client import Counter
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from reporting_service.pdf import document

log = logging.getLogger(__name__)
REPORTS = Counter("reports_total", "Finished statements and reports", ["kind", "result"])
BUCKET: Final = "dtps-reports"
LINK_LIFE: Final = timedelta(minutes=5)
KEPT: Final = timedelta(days=7)
GIVE_UP_AFTER: Final = timedelta(hours=1)
# A journal gets its time when its transaction starts, which can be this long before others can see it
SETTLED: Final = timedelta(seconds=15)
MOST_ENTRIES: Final = 50_000
type Kind = Literal["STATEMENT", "DAILY_SUMMARY", "FAILURES", "RISK"]
type Format = Literal["PDF", "CSV"]


class Files(Protocol):
    async def put(self, bucket: str, key: str, content: bytes, media_type: str, name: str | None = None) -> None: ...
    async def get(self, bucket: str, key: str) -> bytes: ...
    async def keys(self, bucket: str, prefix: str = "") -> list[str]: ...
    async def delete(self, bucket: str, key: str) -> None: ...
    def link(self, bucket: str, key: str, life: timedelta) -> str: ...


class Impossible(Exception):
    """The report can never be made. The message is a code that people may see."""


@dataclass(frozen=True)
class File:
    content: bytes
    media_type: str
    ending: str
    data_as_of: datetime | None


def as_csv(header: Sequence[str], rows: Iterable[Sequence[Any]]) -> bytes:
    file = io.StringIO()
    writer = csv.writer(file)
    writer.writerow(header)
    writer.writerows(rows)
    return file.getvalue().encode()


def moments(start: str, end: str, now: datetime) -> tuple[datetime, datetime]:
    """Whole days in UTC, both included. The present day counts until just before now."""
    begin = datetime.combine(date.fromisoformat(start), time(), UTC)
    finish = datetime.combine(date.fromisoformat(end) + timedelta(days=1), time(), UTC)
    return begin, max(begin + timedelta(microseconds=1), min(finish, now - SETTLED))


def statement_file(account: str, currency: str, opening: Decimal, closing: Decimal, entries: list[dict[str, Any]],
                   start: datetime, end: datetime, kind: Format) -> File:  # fmt: skip
    balance, rows = opening, []
    for entry in entries:
        amount = Decimal(entry["amount"])
        balance += amount if entry["side"] == "CREDIT" else -amount
        paid_in, paid_out = (amount, None) if entry["side"] == "CREDIT" else (None, amount)
        rows.append((entry["posted_at"], entry["type"], entry["transaction_id"], paid_out, paid_in, balance))
    if balance != closing:
        # A statement that does not agree with the ledger must not leave the system (FR-12, acceptance 1)
        raise Impossible("BALANCES_DO_NOT_AGREE")

    def money(value: Decimal | None) -> str:
        return "" if value is None else f"{value:.2f}"

    if kind == "CSV":
        table = [
            (start.isoformat(), "OPENING_BALANCE", "", "", "", money(opening), currency),
            *((at, name, tx, money(out), money(into), money(left), currency) for at, name, tx, out, into, left in rows),
            (end.isoformat(), "CLOSING_BALANCE", "", "", "", money(closing), currency),
        ]
        header = ("time", "type", "transaction_id", "paid_out", "paid_in", "balance", "currency")
        return File(as_csv(header, table), "text/csv", "csv", end)
    lines = [
        f"{at[:19].replace('T', ' ')}  {name:<10} {tx} {money(out):>13} {money(into):>13} {money(left):>14}"
        for at, name, tx, out, into, left in rows
    ]
    facts = [
        f"Account          {account}",
        f"Period           {start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M} UTC",
        f"Currency         {currency}",
        f"Opening balance  {opening:,.2f}",
        f"Closing balance  {closing:,.2f}",
    ]
    titles = f"{'Time (UTC)':<19}  {'Type':<10} {'Transaction':<36} {'Paid out':>13} {'Paid in':>13} {'Balance':>14}"
    footer = f"DTPS simulation, no real money. Data as of {end:%Y-%m-%d %H:%M:%S} UTC."
    content = document("Account statement", facts, titles, lines or ["No entries in this period"], footer)
    return File(content, "application/pdf", "pdf", end)


class Documents:
    def __init__(self, db: Database, ledger: ServiceClient, files: Files) -> None:
        self._db, self._ledger, self._files = db, ledger, files

    @staticmethod
    def _period(start: date, end: date) -> dict[str, str]:
        if start > end:
            raise invalid("period_to", "INVALID_PERIOD", "The period must end after it starts")
        if end > datetime.now(UTC).date():
            raise invalid("period_to", "INVALID_PERIOD", "The period must not end in the future")
        if end - start > timedelta(days=366):
            raise invalid("period_from", "INVALID_PERIOD", "The period must not be longer than a year")
        return {"period_from": start.isoformat(), "period_to": end.isoformat()}

    async def request_statement(
        self, actor: Principal, account: UUID, start: date, end: date, kind: Format, ip: str | None
    ) -> Row[Any]:
        period = self._period(start, end)
        async with self._db.transaction() as connection:
            known = await fetch_one(connection, "SELECT * FROM dim_accounts WHERE account_id = :id", id=account)
            if known is None or not (known.owner_id == actor.uid or actor.sees_all("reports:statement")):
                raise not_found()
            values = {"account_id": encode("acc", account), "format": kind} | period
            return await self._queue(connection, actor, "STATEMENT", values, account, ip)

    async def request(self, actor: Principal, kind: Kind, start: date, end: date, ip: str | None) -> Row[Any]:
        values = {"format": "CSV"} | self._period(start, end)
        async with self._db.transaction() as connection:
            return await self._queue(connection, actor, kind, values, None, ip)

    @staticmethod
    async def _queue(
        connection: AsyncConnection, actor: Principal, kind: Kind, values: dict[str, str], account: UUID | None,
        ip: str | None,
    ) -> Row[Any]:  # fmt: skip
        row = await execute(
            connection,
            """INSERT INTO report_jobs (id, kind, parameters, requested_by)
               VALUES (:id, :kind, CAST(:parameters AS jsonb), :by) RETURNING *""",
            id=new_id(),
            kind=kind,
            parameters=json.dumps(values),
            by=actor.uid,
        )
        job = row.one()
        await audit.record(
            connection,
            "reporting-service",
            actor,
            "report.request",
            "account" if account else "report",
            account or job.id,
            source_ip=ip,
            details={"report_id": str(job.id), "kind": kind},
        )
        return job

    async def show(self, actor: Principal, identifier: UUID) -> tuple[Row[Any], str | None, datetime | None]:
        """A report belongs to the person who asked for it. The link is new each time and ends soon."""
        async with self._db.transaction() as connection:
            job = await fetch_one(
                connection,
                "SELECT * FROM report_jobs WHERE id = :id AND requested_by = :by",
                id=identifier,
                by=actor.uid,
            )
        if job is None:
            raise not_found()
        if job.status != "READY":
            return job, None, None
        return job, self._files.link(BUCKET, job.object_key, LINK_LIFE), datetime.now(UTC) + LINK_LIFE

    # Background. One process works at a time, so a job that is RUNNING at the start was interrupted

    async def work(self) -> int:
        async with self._db.transaction() as connection:
            jobs = await fetch_all(
                connection,
                """UPDATE report_jobs SET status = 'RUNNING' WHERE id IN
                          (SELECT id FROM report_jobs WHERE status IN ('QUEUED','RUNNING') ORDER BY created_at LIMIT 10)
                   RETURNING *""",
            )
        for job in jobs:
            try:
                await self._make(job)
                result = "READY"
            except (UnknownOutcome, StorageError) as error:
                result = "FAILED" if datetime.now(UTC) - job.created_at > GIVE_UP_AFTER else "QUEUED"
                await self._end(job, result, "DEPENDENCY_UNAVAILABLE" if result == "FAILED" else None)
                log.warning("a report must wait", extra={"error_type": type(error).__name__})
            except Exception as error:
                result = "FAILED"
                await self._end(job, result, str(error) if isinstance(error, Impossible) else "GENERATION_FAILED")
                log.exception("a report failed", extra={"error_type": type(error).__name__})
            if result != "QUEUED":
                REPORTS.labels(job.kind, result).inc()
        return len(jobs)

    async def _end(self, job: Row[Any], status: str, error: str | None = None, **done: Any) -> None:
        async with self._db.transaction() as connection:
            await execute(
                connection,
                """UPDATE report_jobs SET status = :status, error = :error, object_key = :key, data_as_of = :at,
                          finished_at = CASE WHEN :status = 'QUEUED' THEN NULL ELSE now() END WHERE id = :id""",
                status=status,
                error=error,
                key=done.get("key"),
                at=done.get("at"),
                id=job.id,
            )

    async def _make(self, job: Row[Any]) -> None:
        start, end = moments(job.parameters["period_from"], job.parameters["period_to"], datetime.now(UTC))
        if job.kind == "STATEMENT":
            file = await self._statement(job.parameters["account_id"], start, end, job.parameters["format"])
        elif job.kind == "RISK":
            file = await self._risk(start, end)
        else:
            file = await self._summary(job.kind, start, end)
        # The same key after a crash, so an unfinished attempt is overwritten
        key = f"{job.id}.{file.ending}"
        name = f"{job.kind.lower()}_{job.parameters['period_from']}_{job.parameters['period_to']}.{file.ending}"
        await self._files.put(BUCKET, key, file.content, file.media_type, name)
        await self._end(job, "READY", key=key, at=file.data_as_of)

    async def _statement(self, account: str, start: datetime, end: datetime, kind: Format) -> File:
        entries: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            query = {"posted_from": start.isoformat(), "posted_to": end.isoformat(), "limit": "100"}
            path = f"/internal/v1/ledger-accounts/{account}/statement"
            try:
                part = await self._ledger.call(
                    "GET",
                    f"{path}?{urlencode(query | ({'cursor': cursor} if cursor else {}))}",
                    "ledger:read-statement",
                    within=10,
                    attempts=2,
                )
            except Refused as error:
                raise Impossible(error.code) from error
            entries += part["entries"]
            cursor = part["next_cursor"]
            if cursor is None:
                break
            if len(entries) >= MOST_ENTRIES:
                raise Impossible("TOO_MANY_ENTRIES")
        opening, closing = Decimal(part["opening_balance"]), Decimal(part["closing_balance"])
        return statement_file(account, part["currency"], opening, closing, entries, start, end, kind)

    async def _summary(self, kind: Kind, start: datetime, end: datetime) -> File:
        """From the read model, so the newest seconds can be missing. The time of the data is in every line."""
        by = "reason_code" if kind == "FAILURES" else "status"
        only = "AND status IN ('REJECTED','FAILED','CANCELLED','EXPIRED')" if kind == "FAILURES" else ""
        async with self._db.transaction() as connection:
            newest = await fetch_one(
                connection, "SELECT max(greatest(created_at, completed_at)) AS at FROM fact_transactions"
            )
            rows = await fetch_all(
                connection,
                f"""SELECT CAST(created_at AS date) AS day, type, {by} AS label, currency, count(*) AS number,
                           sum(amount) AS total, avg(amount) AS average
                      FROM fact_transactions WHERE created_at >= :start AND created_at < :end {only}
                     GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4""",  # noqa: S608  constant text
                start=start,
                end=end,
            )
        at = newest.at if newest else None
        header = ("day", "type", by, "currency", "transactions", "total", "average", "data_as_of")
        table = [
            (r.day, r.type, r.label, r.currency, r.number, f"{r.total:.2f}", f"{r.average:.2f}", at and at.isoformat())
            for r in rows
        ]
        return File(as_csv(header, table), "text/csv", "csv", at)

    async def _risk(self, start: datetime, end: datetime) -> File:
        """How many transfers got each decision, and how often each rule was a reason. One can have several reasons."""
        async with self._db.transaction() as connection:
            newest = await fetch_one(connection, "SELECT max(occurred_at) AS at FROM fact_assessments")
            rows = await fetch_all(
                connection,
                """WITH a AS (SELECT CAST(occurred_at AS date) AS day, * FROM fact_assessments
                               WHERE occurred_at >= :start AND occurred_at < :end)
                   SELECT day, kind, 'decision' AS measure, decision AS value, count(*) AS number, avg(score) AS score
                     FROM a GROUP BY 1, 2, 4
                   UNION ALL
                   SELECT day, kind, 'reason', r.reason, count(*), avg(score)
                     FROM a, unnest(a.reasons) AS r (reason) GROUP BY 1, 2, 4
                   ORDER BY 1, 2, 3, 4""",
                start=start,
                end=end,
            )
        at = newest.at if newest else None
        header = ("day", "kind", "measure", "value", "assessments", "average_score", "data_as_of")
        table = [
            (r.day, r.kind, r.measure, r.value, r.number, "" if r.score is None else f"{r.score:.4f}",
             at and at.isoformat())
            for r in rows
        ]  # fmt: skip
        return File(as_csv(header, table), "text/csv", "csv", at)

    async def expire(self) -> int:
        """Files contain financial data, so they do not stay longer than people need them."""
        async with self._db.transaction() as connection:
            jobs = await fetch_all(
                connection,
                """SELECT id, object_key FROM report_jobs WHERE status IN ('READY','FAILED')
                      AND finished_at < :before ORDER BY id LIMIT 100""",
                before=datetime.now(UTC) - KEPT,
            )
        for job in jobs:
            if job.object_key:
                await self._files.delete(BUCKET, job.object_key)
            async with self._db.transaction() as connection:
                await execute(connection, "DELETE FROM report_jobs WHERE id = :id", id=job.id)
        return len(jobs)
