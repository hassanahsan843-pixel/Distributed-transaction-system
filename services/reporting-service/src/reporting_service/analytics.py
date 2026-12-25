"""Totals for each minute, calculated again from the facts whenever something changed (FR-16, Blueprint 8.2)."""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal

from dtps_kit.db import Database, execute, fetch_all, fetch_one
from dtps_kit.errors import invalid
from prometheus_client import Gauge
from sqlalchemy import Row

log = logging.getLogger(__name__)
PROBLEMS = Gauge("analytics_quality_problems", "Rows that failed a data-quality check", ["check"])
type Step = Literal["minute", "hour", "day"]
LONGEST: Final = {"minute": timedelta(days=1), "hour": timedelta(days=31), "day": timedelta(days=366)}
AT_ONCE: Final = 2000
RECENT: Final = timedelta(days=2)
# One meaning of each number, for the rollups and for the direct count that checks them
MEASURES: Final = """count(*) AS created_count,
    count(*) FILTER (WHERE f.status IN ('COMPLETED','REVERSED')) AS completed_count,
    count(*) FILTER (WHERE f.status = 'REJECTED') AS rejected_count,
    count(*) FILTER (WHERE f.status = 'FAILED') AS failed_count,
    coalesce(sum(f.amount) FILTER (WHERE f.status IN ('COMPLETED','REVERSED')), 0) AS completed_value,
    CAST(percentile_disc(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM f.completed_at - f.created_at) * 1000)
         AS integer) AS latency_p95_ms"""
COLUMNS: Final = (
    "bucket", "currency", "created_count", "completed_count", "rejected_count", "failed_count", "completed_value",
    "latency_p95_ms",
)  # fmt: skip
CHECKS: Final = {
    # A change and its mark become visible together, so a minute without a mark must agree exactly
    "rollup_differs": f"""WITH direct AS (
            SELECT date_trunc('minute', f.created_at) AS bucket, f.currency, {MEASURES}
              FROM fact_transactions f WHERE f.created_at >= :since GROUP BY 1, 2),
          stored AS (SELECT {", ".join(COLUMNS)} FROM rollup_minute WHERE bucket >= :since)
        SELECT count(*) FROM direct d FULL JOIN stored s USING (bucket, currency)
         WHERE ROW({", ".join(f"d.{c}" for c in COLUMNS[2:])}) IS DISTINCT FROM ROW({
        ", ".join(f"s.{c}" for c in COLUMNS[2:])
    })
           AND bucket NOT IN (SELECT bucket FROM rollup_dirty)""",  # noqa: S608  constant text
    "impossible_values": """SELECT count(*) FROM fact_transactions WHERE created_at >= :since AND
          (amount <= 0 OR completed_at < created_at - interval '1 second'
           OR (status IN ('COMPLETED','REVERSED') AND completed_at IS NULL)
           OR created_at > now() + interval '1 minute')""",
    "stored_twice": """SELECT count(*) - count(DISTINCT transaction_id) FROM fact_transactions
         WHERE created_at >= :since""",
    # The risk event and the transaction event travel apart, so the younger ones may still be on their way
    "transaction_missing": """SELECT count(*) FROM fact_assessments a WHERE a.occurred_at >= :since
           AND a.occurred_at < now() - interval '10 minutes'
           AND NOT EXISTS (SELECT 1 FROM fact_transactions f WHERE f.transaction_id = a.transaction_id)""",
    "waiting_too_long": "SELECT count(DISTINCT bucket) FROM rollup_dirty WHERE since < now() - interval '1 minute'",
}


class Analytics:
    def __init__(self, db: Database) -> None:
        self._db = db

    # Background

    async def refresh(self) -> int:
        """Recalculates the minutes that have a mark. A mark that others commit meanwhile stays for the next run."""
        done = 0
        while True:
            async with self._db.transaction() as connection:
                taken = await fetch_all(
                    connection,
                    """DELETE FROM rollup_dirty WHERE bucket IN
                              (SELECT DISTINCT bucket FROM rollup_dirty ORDER BY bucket LIMIT :limit)
                       RETURNING bucket""",
                    limit=AT_ONCE,
                )
                buckets = sorted({row.bucket for row in taken})
                if not buckets:
                    return done
                await execute(connection, "DELETE FROM rollup_minute WHERE bucket = ANY(:buckets)", buckets=buckets)
                # A new statement, so it sees every fact whose mark was taken
                await execute(
                    connection,
                    f"""INSERT INTO rollup_minute ({", ".join(COLUMNS)})
                        SELECT b.bucket, f.currency, {MEASURES}
                          FROM unnest(CAST(:buckets AS timestamptz[])) AS b (bucket)
                          JOIN fact_transactions f
                            ON f.created_at >= b.bucket AND f.created_at < b.bucket + interval '1 minute'
                         GROUP BY 1, 2""",  # noqa: S608  constant text
                    buckets=buckets,
                )
            done += len(buckets)

    async def backfill(self) -> int:
        """Marks every minute, also those that have a rollup but no transaction."""
        async with self._db.transaction() as connection:
            await execute(
                connection,
                """INSERT INTO rollup_dirty (bucket)
                   SELECT date_trunc('minute', created_at) FROM fact_transactions
                   UNION SELECT bucket FROM rollup_minute""",
            )
        return await self.refresh()

    async def check(self, period: timedelta | None = RECENT) -> dict[str, int]:
        """Of the last days, or of everything. The answers go with all analytics from now on."""
        found: dict[str, int] = {}
        since = (datetime.now(UTC) - period if period else datetime(2000, 1, 1, tzinfo=UTC)).replace(
            second=0, microsecond=0
        )
        for name, statement in CHECKS.items():
            async with self._db.transaction() as connection:
                await execute(connection, "SET LOCAL statement_timeout = '10min'")
                row = await fetch_one(
                    connection,
                    f"SELECT problems FROM ({statement}) AS checked (problems)",  # noqa: S608  constant text
                    **({"since": since} if ":since" in statement else {}),
                )
                found[name] = int(row.problems) if row else 0
                await execute(
                    connection,
                    """INSERT INTO quality_checks (name, problems) VALUES (:name, :problems)
                       ON CONFLICT (name) DO UPDATE SET problems = excluded.problems, checked_at = now()""",
                    name=name,
                    problems=found[name],
                )
            PROBLEMS.labels(name).set(found[name])
        if any(found.values()):
            names = ", ".join(name for name, problems in found.items() if problems)
            log.error("analytics data is suspect", extra={"count": sum(found.values()), "code": names})
        return found

    # Questions

    @staticmethod
    def period(start: datetime | None, end: datetime | None, longest: timedelta) -> tuple[datetime, datetime]:
        """Whole minutes. Without a start: the last 24 hours."""
        end = min(end or datetime.now(UTC), datetime.now(UTC)).astimezone(UTC)
        start = (start or end - timedelta(days=1)).astimezone(UTC).replace(second=0, microsecond=0)
        if start >= end:
            raise invalid("start", "INVALID_PERIOD", "The period must start before it ends, and not in the future")
        if end - start > longest + timedelta(minutes=1):
            raise invalid("start", "INVALID_PERIOD", f"The period must not be longer than {longest.days} days")
        return start, end

    async def quality(self) -> tuple[list[Row[Any]], datetime | None]:
        """The last result of each check, and the time of the newest transaction."""
        async with self._db.transaction() as connection:
            checks = await fetch_all(connection, "SELECT * FROM quality_checks ORDER BY name")
            newest = await fetch_one(connection, "SELECT max(created_at) AS at FROM fact_transactions")
        return list(checks), newest.at if newest else None

    async def series(self, start: datetime, end: datetime, step: Step, currency: str) -> Sequence[Row[Any]]:
        """Also the times without a transaction, so that a chart shows zero there and not a straight line."""
        async with self._db.transaction() as connection:
            return await fetch_all(
                connection,
                """SELECT t.at, coalesce(sum(created_count), 0) AS created,
                          coalesce(sum(completed_count), 0) AS completed,
                          coalesce(sum(rejected_count), 0) AS rejected, coalesce(sum(failed_count), 0) AS failed,
                          coalesce(sum(completed_value), 0) AS completed_value, max(latency_p95_ms) AS latency_p95_ms
                     FROM generate_series(date_trunc(:step, CAST(:start AS timestamptz)), CAST(:end AS timestamptz),
                                          CAST('1 ' || :step AS interval)) AS t (at)
                     LEFT JOIN rollup_minute r ON r.bucket >= t.at AND r.bucket < t.at + CAST('1 ' || :step AS interval)
                          AND r.bucket >= :start AND r.bucket < :end AND r.currency = :currency
                    WHERE t.at < :end GROUP BY t.at ORDER BY t.at""",
                step=step,
                start=start,
                end=end,
                currency=currency,
            )

    async def summary(self, start: datetime, end: datetime) -> dict[str, Any]:
        both = {"start": start, "end": end}
        async with self._db.transaction() as connection:
            totals = await fetch_all(
                connection,
                """SELECT currency, sum(created_count) AS created, sum(completed_count) AS completed,
                          sum(rejected_count) AS rejected, sum(failed_count) AS failed,
                          sum(completed_value) AS completed_value
                     FROM rollup_minute WHERE bucket >= :start AND bucket < :end GROUP BY currency ORDER BY currency""",
                **both,
            )
            # A percentile of percentiles would be wrong, and a person can be active in many minutes
            speed = await fetch_one(
                connection,
                """SELECT CAST(percentile_disc(0.95) WITHIN GROUP
                               (ORDER BY extract(epoch FROM completed_at - created_at) * 1000) AS integer) AS p95
                     FROM fact_transactions WHERE created_at >= :start AND created_at < :end""",
                **both,
            )
            active = await fetch_one(
                connection,
                """SELECT count(*) AS accounts FROM (
                       SELECT source_account_id AS id FROM fact_transactions
                        WHERE created_at >= :start AND created_at < :end
                       UNION SELECT destination_account_id FROM fact_transactions
                        WHERE created_at >= :start AND created_at < :end) moved
                     JOIN dim_accounts d ON d.account_id = moved.id""",
                **both,
            )
            decisions = await fetch_all(
                connection,
                """SELECT decision, count(*) AS number FROM fact_assessments
                    WHERE occurred_at >= :start AND occurred_at < :end GROUP BY 1""",
                **both,
            )
            scores = await fetch_all(
                connection,
                # `least` would ignore an empty score and make it the highest one
                """SELECT CASE WHEN score < 0.9 THEN CAST(floor(score * 10) AS integer)
                               WHEN score IS NOT NULL THEN 9 END
                          AS tenth, count(*) AS number
                     FROM fact_assessments WHERE occurred_at >= :start AND occurred_at < :end GROUP BY 1""",
                **both,
            )
            differences = await fetch_one(
                connection,
                """SELECT count(*) AS number FROM fact_discrepancies
                    WHERE occurred_at >= :start AND occurred_at < :end""",
                **both,
            )
        return {
            "totals": totals,
            "latency_p95_ms": speed.p95 if speed else None,
            "active_accounts": active.accounts if active else 0,
            "decisions": {row.decision: row.number for row in decisions},
            "scores": {row.tenth: row.number for row in scores},
            "discrepancies": differences.number if differences else 0,
        }
