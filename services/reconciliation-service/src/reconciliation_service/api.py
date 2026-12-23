"""HTTP routes of reconciliation. Contract: shared/api-contracts/reconciliation.yaml."""

from typing import Annotated, Any, Literal, Self
from uuid import UUID

from dtps_kit.auth import Principal, requires
from dtps_kit.ids import UserId
from dtps_kit.service import Resources, resources_of
from dtps_kit.web import Body, Limit, Page, client_ip, etag, expected_version, page, uuid_cursor
from fastapi import APIRouter, Depends, Request, Response
from pydantic import AwareDatetime, BaseModel, Field

from reconciliation_service.application import Reconciliation

router = APIRouter(prefix="/api/v1/admin/reconciliation")
Severity = Literal["CRITICAL", "HIGH", "MEDIUM"]
Status = Literal["OPEN", "INVESTIGATING", "RESOLVED", "ACCEPTED"]


class Run(BaseModel):
    id: UUID
    trigger: Literal["SCHEDULED", "MANUAL", "RECOVERY"]
    status: Literal["RUNNING", "PASSED", "DISCREPANCIES", "FAILED"]
    cutoff_at: AwareDatetime
    checks: dict[str, Any]
    requested_by: UserId | None
    error: str | None
    started_at: AwareDatetime
    finished_at: AwareDatetime | None

    @classmethod
    def of(cls, row: Any) -> Self:
        return cls(**{name: getattr(row, name) for name in cls.model_fields})


class Discrepancy(BaseModel):
    id: UUID
    type: str
    severity: Severity
    status: Status
    entity_id: UUID | None
    expected: dict[str, Any]
    actual: dict[str, Any]
    notes: list[dict[str, Any]]
    first_run_id: UUID
    last_run_id: UUID
    updated_by: UserId | None
    version: int
    detected_at: AwareDatetime
    resolved_at: AwareDatetime | None

    @classmethod
    def of(cls, row: Any) -> Self:
        return cls(**{name: getattr(row, name) for name in cls.model_fields})


class FollowUp(Body):
    status: Literal["INVESTIGATING", "RESOLVED", "ACCEPTED"]
    note: Annotated[str, Field(min_length=3, max_length=500)]


def use_cases(resources: Annotated[Resources, Depends(resources_of)]) -> Reconciliation:
    return resources.extra["reconciliation"]  # type: ignore[no-any-return]


Cases = Annotated[Reconciliation, Depends(use_cases)]
Before = Annotated[UUID | None, Depends(uuid_cursor)]
Reader = Depends(requires("reconciliation:read"))
Finance = Annotated[Principal, Depends(requires("reconciliation:run"))]


@router.get("", dependencies=[Reader])
async def runs(cases: Cases, before: Before, limit: Limit = 25) -> Page[Run]:
    return page(await cases.runs(before, limit), limit, Run.of)


@router.post("/run", status_code=202)
async def start(
    actor: Finance, cases: Cases, request: Request, resources: Annotated[Resources, Depends(resources_of)]
) -> Run:
    await resources.limiter.check("reconciliation", str(actor.uid), 6, 3600)
    return Run.of(await cases.request("MANUAL", actor, client_ip(request)))


@router.get("/discrepancies", dependencies=[Reader])
async def discrepancies(
    cases: Cases, before: Before, status: Status | None = None, severity: Severity | None = None, limit: Limit = 25
) -> Page[Discrepancy]:
    return page(await cases.discrepancies(status, severity, before, limit), limit, Discrepancy.of)


@router.patch("/discrepancies/{discrepancy_id}")
async def follow_up(
    actor: Finance,
    discrepancy_id: UUID,
    body: FollowUp,
    cases: Cases,
    request: Request,
    response: Response,
    version: Annotated[int, Depends(expected_version)],
) -> Discrepancy:
    row = await cases.follow(actor, discrepancy_id, version, body.status, body.note, client_ip(request))
    etag(response, row.version)
    return Discrepancy.of(row)


@router.get("/{run_id}", dependencies=[Reader])
async def run(run_id: UUID, cases: Cases) -> Run:
    return Run.of(await cases.show(run_id))
