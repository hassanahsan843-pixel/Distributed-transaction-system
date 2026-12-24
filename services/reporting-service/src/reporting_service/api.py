"""HTTP routes of reporting. Contract: shared/api-contracts/reporting.yaml."""

import csv
import io
import json
from collections.abc import Iterable
from datetime import date, datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from dtps_kit.auth import Principal, requires
from dtps_kit.ids import AccountId, TransactionId, UserId, encode
from dtps_kit.money import Money
from dtps_kit.service import Resources, resources_of
from dtps_kit.web import Body, Limit, Page, client_ip, number_cursor, page, uuid_cursor
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field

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
    kind: Literal["STATEMENT", "DAILY_SUMMARY", "FAILURES"]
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
    kind: Literal["DAILY_SUMMARY", "FAILURES"]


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
