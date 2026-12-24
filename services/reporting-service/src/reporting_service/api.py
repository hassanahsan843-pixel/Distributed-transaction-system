"""HTTP routes of reporting. Contract: shared/api-contracts/reporting.yaml."""

import csv
import io
import json
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from dtps_kit.auth import Principal, requires
from dtps_kit.ids import AccountId, TransactionId, UserId, encode
from dtps_kit.money import Money
from dtps_kit.service import Resources, resources_of
from dtps_kit.web import Body, Limit, Page, client_ip, number_cursor, page, uuid_cursor
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, Field

from reporting_service.analytics import LONGEST, Analytics, Step
from reporting_service.application import AuditFilter, Reports
from reporting_service.dead_letters import DeadLetters
from reporting_service.documents import Documents
from reporting_service.monitoring import WINDOW, Monitoring, now

router = APIRouter(prefix="/api/v1")
EXPORT_LIMIT = 10_000
Short = Annotated[str | None, Query(max_length=100)]
Outcome = Literal["SUCCESS", "DENIED", "FAILURE"]


class BalancePoint(BaseModel):
    version: int
    posted: str
    held: str
    available: str
    occurred_at: datetime


class BalanceHistory(Page[BalancePoint]):
    data_as_of: datetime | None


class AuditRecord(BaseModel):
    id: str
    event_id: str
    occurred_at: datetime
    producer: str
    actor_id: str | None
    actor_type: Literal["USER", "SERVICE", "ANONYMOUS"]
    actor_roles: list[str]
    action: str
    target_type: str | None
    target_id: str | None
    outcome: Outcome
    reason: str | None
    source_ip: str | None
    correlation_id: UUID
    details: dict[str, Any]

    @classmethod
    def of(cls, row: Any) -> Self:
        values: dict[str, Any] = {name: getattr(row, name) for name in cls.model_fields}
        values |= {"id": f"{row.chain_id}-{row.seq}", "event_id": encode("evt", row.event_id)}
        return cls(**values)


class AuditTrail(BaseModel):
    items: list[AuditRecord]


class DeadLetter(BaseModel):
    id: UUID
    consumer: str
    event_id: str | None
    event_type: str | None
    original_topic: str
    original_partition: int | None
    original_offset: int | None
    error: str
    attempts: int
    failed_at: datetime
    status: Literal["NEW", "REPLAYED"]
    replayable: bool
    replayed_by: UserId | None
    replayed_at: datetime | None

    @classmethod
    def of(cls, row: Any) -> Self:
        values: dict[str, Any] = {n: getattr(row, n) for n in cls.model_fields if n != "replayable"}
        return cls(**values, replayable=row.status == "NEW" and isinstance(row.payload, dict))


class Report(BaseModel):
    id: UUID
    kind: Literal["STATEMENT", "DAILY_SUMMARY", "FAILURES", "RISK"]
    status: Literal["QUEUED", "RUNNING", "READY", "FAILED"]
    parameters: dict[str, str]
    data_as_of: datetime | None
    error: str | None
    created_at: datetime
    finished_at: datetime | None
    download_url: str | None
    download_expires_at: datetime | None

    @classmethod
    def of(cls, row: Any, url: str | None = None, expires: datetime | None = None) -> Self:
        names = [n for n in cls.model_fields if not n.startswith("download")]
        return cls(**{n: getattr(row, n) for n in names}, download_url=url, download_expires_at=expires)


class Period(Body):
    period_from: date
    period_to: date


class StatementRequest(Period):
    format: Literal["PDF", "CSV"]


class ReportRequest(Period):
    kind: Literal["DAILY_SUMMARY", "FAILURES", "RISK"]


class Reason(Body):
    reason: Annotated[str, Field(min_length=3, max_length=500)]


def reports(resources: Annotated[Resources, Depends(resources_of)]) -> Reports:
    return resources.extra["reports"]  # type: ignore[no-any-return]


def letters(resources: Annotated[Resources, Depends(resources_of)]) -> DeadLetters:
    return resources.extra["dead_letters"]  # type: ignore[no-any-return]


def documents(resources: Annotated[Resources, Depends(resources_of)]) -> Documents:
    return resources.extra["documents"]  # type: ignore[no-any-return]


Files = Annotated[Documents, Depends(documents)]
Shared = Annotated[Resources, Depends(resources_of)]
Cases = Annotated[Reports, Depends(reports)]
Letters = Annotated[DeadLetters, Depends(letters)]
Auditor = Depends(requires("audit:read"))


@router.get("/accounts/{account_id}/balance-history")
async def balance_history(
    account_id: AccountId,
    actor: Annotated[Principal, Depends(requires("reports:read-balances"))],
    cases: Cases,
    before: Annotated[int | None, Depends(number_cursor)],
    limit: Limit = 50,
) -> BalanceHistory:
    currency, rows, newest = await cases.balance_history(actor, account_id, before, limit)

    def point(row: Any) -> BalancePoint:
        amounts = {"posted": row.posted, "held": row.held, "available": row.posted - row.held}
        return BalancePoint(
            version=row.version,
            occurred_at=row.occurred_at,
            **{k: str(Money(v, currency)) for k, v in amounts.items()},
        )

    found = page(rows, limit, point)
    return BalanceHistory(items=found.items, next_cursor=found.next_cursor, data_as_of=newest)


@router.post("/accounts/{account_id}/statements", status_code=202)
async def request_statement(
    account_id: AccountId,
    body: StatementRequest,
    actor: Annotated[Principal, Depends(requires("reports:statement"))],
    cases: Files,
    resources: Shared,
    request: Request,
) -> Report:
    await resources.limiter.check("statement", str(actor.uid), 10, 3600)
    return Report.of(
        await cases.request_statement(
            actor, account_id, body.period_from, body.period_to, body.format, client_ip(request)
        )
    )


@router.post("/reports", status_code=202)
async def request_report(
    body: ReportRequest,
    actor: Annotated[Principal, Depends(requires("reports:create"))],
    cases: Files,
    resources: Shared,
    request: Request,
) -> Report:
    await resources.limiter.check("report", str(actor.uid), 20, 3600)
    return Report.of(await cases.request(actor, body.kind, body.period_from, body.period_to, client_ip(request)))


@router.get("/reports/{report_id}")
async def report(
    report_id: UUID, actor: Annotated[Principal, Depends(requires("reports:read"))], cases: Files, response: Response
) -> Report:
    response.headers["Cache-Control"] = "no-store"
    return Report.of(*await cases.show(actor, report_id))


def as_csv(records: Iterable[AuditRecord]) -> str:
    def safe(value: Any) -> str:
        text = json.dumps(value) if isinstance(value, (dict, list)) else "" if value is None else str(value)
        # A spreadsheet would run a cell that starts like this as a formula
        return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text

    file = io.StringIO()
    writer = csv.writer(file)
    writer.writerow(AuditRecord.model_fields)
    writer.writerows([safe(value) for value in record.model_dump(mode="json").values()] for record in records)
    return file.getvalue()


@router.get("/audit", dependencies=[Auditor], response_model=Page[AuditRecord])
async def search_audit(
    cases: Cases,
    before: Annotated[UUID | None, Depends(uuid_cursor)],
    actor_id: Short = None,
    target_id: Short = None,
    action: Short = None,
    correlation_id: UUID | None = None,
    outcome: Outcome | None = None,
    occurred_from: datetime | None = None,
    occurred_to: datetime | None = None,
    format: Literal["json", "csv"] = "json",
    limit: Limit = 50,
) -> Page[AuditRecord] | Response:
    wanted = AuditFilter(actor_id, target_id, action, correlation_id, outcome, occurred_from, occurred_to)
    if format == "csv":
        rows = await cases.audit(wanted, before, EXPORT_LIMIT)
        headers = {"Content-Disposition": 'attachment; filename="audit.csv"'}
        return Response(as_csv(AuditRecord.of(r) for r in rows), media_type="text/csv", headers=headers)
    return page(await cases.audit(wanted, before, limit + 1), limit, AuditRecord.of)


@router.get("/audit/transactions/{transaction_id}", dependencies=[Auditor])
async def transaction_audit(transaction_id: TransactionId, cases: Cases) -> AuditTrail:
    rows = await cases.transaction_audit(encode("txn", transaction_id))
    return AuditTrail(items=[AuditRecord.of(row) for row in rows])


@router.get("/ops/dlq", dependencies=[Depends(requires("dlq:read"))])
async def dead_letters(
    cases: Letters,
    before: Annotated[UUID | None, Depends(uuid_cursor)],
    status: Literal["NEW", "REPLAYED"] | None = None,
    consumer: Short = None,
    limit: Limit = 50,
) -> Page[DeadLetter]:
    return page(await cases.list(status, consumer, before, limit), limit, DeadLetter.of)


@router.post("/ops/dlq/{letter_id}/replay", status_code=202)
async def replay(
    letter_id: UUID,
    body: Reason,
    actor: Annotated[Principal, Depends(requires("dlq:replay"))],
    cases: Letters,
    request: Request,
) -> DeadLetter:
    return DeadLetter.of(await cases.replay(actor, letter_id, body.reason, client_ip(request)))


class Process(BaseModel):
    name: str
    up: bool


class Health(BaseModel):
    as_of: datetime
    healthy: bool
    processes: list[Process]


class Metrics(BaseModel):
    as_of: datetime
    window: str
    transactions_per_second: float | None
    completion_p95_seconds: float | None
    request_p95_seconds: float | None
    error_ratio: float | None
    consumer_lag: float | None
    events_waiting: float | None
    database_connections_used_ratio: float | None
    failed_jobs_last_hour: float | None
    open_discrepancies: float | None
    backup_age_seconds: float | None


def monitoring(resources: Annotated[Resources, Depends(resources_of)]) -> Monitoring:
    return resources.extra["monitoring"]  # type: ignore[no-any-return]


@router.get("/ops/health", dependencies=[Depends(requires("ops:health"))])
async def health(cases: Annotated[Monitoring, Depends(monitoring)]) -> Health:
    found = [Process(name=name, up=up) for name, up in await cases.processes()]
    return Health(as_of=now(), healthy=bool(found) and all(p.up for p in found), processes=found)


@router.get("/ops/metrics", dependencies=[Depends(requires("ops:metrics"))])
async def metrics(cases: Annotated[Monitoring, Depends(monitoring)]) -> Metrics:
    return Metrics(as_of=now(), window=WINDOW, **await cases.values())


class Quality(BaseModel):
    status: Literal["OK", "SUSPECT", "UNKNOWN"]
    checked_at: datetime | None
    problems: dict[str, int]


class Freshness(BaseModel):
    start: datetime
    end: datetime
    data_as_of: datetime | None
    quality: Quality


class Volume(BaseModel):
    currency: str
    created: int
    completed: int
    rejected: int
    failed: int
    completed_value: str
    average_value: str | None


class Decisions(BaseModel):
    approve: int
    review: int
    reject: int


class ScoreBand(BaseModel):
    score_from: float
    score_to: float
    count: int


class Summary(Freshness):
    transactions_per_minute: float
    failure_ratio: float | None
    latency_p95_ms: int | None
    active_accounts: int
    volumes: list[Volume]
    risk_decisions: Decisions
    risk_scores: list[ScoreBand]
    risk_without_score: int
    discrepancies: int


class Point(BaseModel):
    at: datetime
    created: int
    completed: int
    rejected: int
    failed: int
    completed_value: str
    latency_p95_ms: int | None


class TimeSeries(Freshness):
    step: Step
    currency: str
    points: list[Point]


def analytics(resources: Annotated[Resources, Depends(resources_of)]) -> Analytics:
    return resources.extra["analytics"]  # type: ignore[no-any-return]


Numbers = Annotated[Analytics, Depends(analytics)]
Analyst = Depends(requires("analytics:read"))


async def freshness(cases: Analytics, start: datetime, end: datetime) -> dict[str, Any]:
    checks, newest = await cases.quality()
    wrong = {row.name: row.problems for row in checks if row.problems}
    oldest = min((row.checked_at for row in checks), default=None)
    quality = Quality(status="SUSPECT" if wrong else "OK" if checks else "UNKNOWN", checked_at=oldest, problems=wrong)
    return {"start": start, "end": end, "data_as_of": newest, "quality": quality}


@router.get("/analytics/summary", dependencies=[Analyst])
async def analytics_summary(
    cases: Numbers, start: AwareDatetime | None = None, end: AwareDatetime | None = None
) -> Summary:
    begin, finish = cases.period(start, end, timedelta(days=31))
    found = await cases.summary(begin, finish)
    created, failed = (sum(getattr(row, name) for row in found["totals"]) for name in ("created", "failed"))

    def volume(row: Any) -> Volume:
        # A statistic for people, so it may be rounded. No account ever sees it
        average = str((row.completed_value / row.completed).quantize(Decimal("0.01"))) if row.completed else None
        return Volume(
            currency=row.currency,
            created=row.created,
            completed=row.completed,
            rejected=row.rejected,
            failed=row.failed,
            completed_value=str(Money(row.completed_value, row.currency)),
            average_value=average,
        )

    scores = found["scores"]
    return Summary(
        **await freshness(cases, begin, finish),
        transactions_per_minute=round(created / ((finish - begin).total_seconds() / 60), 3),
        failure_ratio=round(failed / created, 6) if created else None,
        latency_p95_ms=found["latency_p95_ms"],
        active_accounts=found["active_accounts"],
        volumes=[volume(row) for row in found["totals"]],
        risk_decisions=Decisions(**{n: found["decisions"].get(n.upper(), 0) for n in Decisions.model_fields}),
        risk_scores=[ScoreBand(score_from=i / 10, score_to=(i + 1) / 10, count=scores.get(i, 0)) for i in range(10)],
        risk_without_score=scores.get(None, 0),
        discrepancies=found["discrepancies"],
    )


@router.get("/analytics/timeseries", dependencies=[Analyst])
async def analytics_timeseries(
    cases: Numbers,
    step: Step = "minute",
    currency: Literal["USD"] = "USD",
    start: AwareDatetime | None = None,
    end: AwareDatetime | None = None,
) -> TimeSeries:
    begin, finish = cases.period(start, end, LONGEST[step])
    rows = await cases.series(begin, finish, step, currency)
    names = [n for n in Point.model_fields if n != "completed_value"]
    points = [
        Point(**{n: getattr(row, n) for n in names}, completed_value=str(Money(row.completed_value, currency)))
        for row in rows
    ]
    return TimeSeries(**await freshness(cases, begin, finish), step=step, currency=currency, points=points)
