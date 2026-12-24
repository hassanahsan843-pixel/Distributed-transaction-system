"""HTTP routes of risk. Contract: shared/api-contracts/risk.yaml."""

from typing import Annotated, Any, Literal, Self
from uuid import UUID

from dtps_kit.auth import Principal, requires, requires_scope
from dtps_kit.errors import invalid
from dtps_kit.ids import AccountId, TransactionId, UserId
from dtps_kit.money import Money, MoneyError
from dtps_kit.service import Resources, resources_of
from dtps_kit.web import Body, Limit, Page, client_ip, page, uuid_cursor
from fastapi import APIRouter, Depends, Request
from fastapi import Path as PathParameter
from pydantic import AwareDatetime, BaseModel, Field

from risk_service.application import Risk, Transfer
from risk_service.registry import Registry

router = APIRouter()
Status = Literal["OPEN", "ESCALATED", "APPROVED", "REJECTED", "CLOSED"]


class AssessRequest(Body):
    transaction_id: TransactionId
    source_account_id: AccountId
    destination_account_id: AccountId
    amount: Annotated[str, Field(max_length=21)]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    created_at: AwareDatetime


class Assessment(BaseModel):
    result: Literal["APPROVE", "REVIEW", "REJECT"]
    mode: Literal["NORMAL", "RULES_ONLY"]
    score: float | None
    reasons: list[str]
    feature_version: str
    rules_version: str
    model_version: str | None

    @classmethod
    def of(cls, row: Any) -> Self:
        return cls(
            result=row.decision,
            mode="NORMAL" if row.model_version else "RULES_ONLY",
            score=float(row.score) if row.score is not None else None,
            reasons=row.reasons,
            feature_version=row.feature_version,
            rules_version=row.rules_version,
            model_version=row.model_version,
        )


class Review(BaseModel):
    id: UUID
    transaction_id: TransactionId
    status: Status
    transaction: dict[str, Any]
    escalated_by: UserId | None
    decided_by: UserId | None
    comment: str | None
    expires_at: AwareDatetime
    created_at: AwareDatetime
    decided_at: AwareDatetime | None

    @classmethod
    def values(cls, row: Any) -> dict[str, Any]:
        names = [n for n in Review.model_fields if n not in {"status", "transaction"}]
        return {n: getattr(row, n) for n in names} | {
            "status": row.shown_status,
            "transaction": row.transaction_summary,
        }

    @classmethod
    def of(cls, row: Any) -> Self:
        return cls(**cls.values(row))


class Earlier(BaseModel):
    transaction_id: TransactionId
    type: str
    source_account_id: AccountId
    destination_account_id: AccountId
    amount: str
    status: str
    created_at: AwareDatetime


class Reason(BaseModel):
    """A number that raised the score, and by how much compared with a typical value."""

    feature: str
    value: float
    typical: float
    effect: float


class ReviewDetail(Review):
    assessment: Assessment | None
    features: dict[str, Any] | None
    explanation: list[Reason]
    recent_transactions: list[Earlier]


class Decide(Body):
    decision: Literal["APPROVE", "REJECT", "ESCALATE"]
    comment: Annotated[str, Field(min_length=3, max_length=500)]


class Drift(BaseModel):
    name: str
    psi: float
    samples: int
    checked_at: AwareDatetime


class ModelInfo(BaseModel):
    version: str
    kind: str
    status: Literal["SHADOW", "ACTIVE", "RETIRED"]
    feature_version: str
    thresholds: dict[str, float]
    metrics: dict[str, Any]
    gate_passed: bool
    deployed_at: AwareDatetime
    trial_scores_7d: int
    trial_flagged_7d: int
    drift: list[Drift]


class Change(Body):
    reason: Annotated[str, Field(min_length=3, max_length=500)]


def registry(resources: Annotated[Resources, Depends(resources_of)]) -> Registry:
    return resources.extra["registry"]  # type: ignore[no-any-return]


Models = Annotated[Registry, Depends(registry)]
Version = Annotated[str, PathParameter(pattern=r"^[a-z0-9-]{1,64}$")]


def use_cases(resources: Annotated[Resources, Depends(resources_of)]) -> Risk:
    return resources.extra["risk"]  # type: ignore[no-any-return]


Cases = Annotated[Risk, Depends(use_cases)]
Analyst = Annotated[Principal, Depends(requires("risk:review"))]


@router.post("/internal/v1/assessments", dependencies=[Depends(requires_scope("risk:assess"))])
async def assess(body: AssessRequest, cases: Cases) -> Assessment:
    try:
        money = Money.parse(body.amount, body.currency)
    except MoneyError as error:
        raise invalid("amount", "INVALID_AMOUNT", str(error)) from error
    transfer = Transfer(
        body.transaction_id, body.source_account_id, body.destination_account_id, money.amount, body.created_at
    )
    return Assessment.of(await cases.assess(transfer))


@router.get("/api/v1/risk/reviews")
async def reviews(
    _: Analyst,
    cases: Cases,
    before: Annotated[UUID | None, Depends(uuid_cursor)],
    status: Status | None = None,
    limit: Limit = 25,
) -> Page[Review]:
    return page(await cases.reviews(status, before, limit), limit, Review.of)


@router.get("/api/v1/risk/reviews/{review_id}")
async def review(_: Analyst, review_id: UUID, cases: Cases) -> ReviewDetail:
    row, assessment, recent = await cases.review(review_id)
    return ReviewDetail(
        **Review.values(row),
        assessment=Assessment.of(assessment) if assessment else None,
        features=assessment.features if assessment else None,
        explanation=[Reason(**reason) for reason in assessment.explanation] if assessment else [],
        recent_transactions=[
            Earlier(
                amount=f"{r.amount:.2f}",
                **{n: getattr(r, n) for n in Earlier.model_fields if n != "amount"},
            )
            for r in recent
        ],
    )


@router.post("/api/v1/risk/reviews/{review_id}/decision")
async def decide(actor: Analyst, review_id: UUID, body: Decide, cases: Cases, request: Request) -> Review:
    return Review.of(await cases.decide(actor, review_id, body.decision, body.comment, client_ip(request)))


async def shown(models: Registry) -> Page[ModelInfo]:
    rows, drift = await models.list()
    items = [
        ModelInfo(
            version=r.model_version,
            kind=r.metrics["kind"],
            status=r.status,
            feature_version=r.feature_version,
            thresholds=r.thresholds,
            metrics={k: v for k, v in r.metrics.items() if k not in {"kind", "gate_passed"}},
            gate_passed=r.metrics["gate_passed"],
            deployed_at=r.deployed_at,
            trial_scores_7d=r.scored,
            trial_flagged_7d=r.stricter,
            drift=[
                Drift(name=d.name, psi=d.psi, samples=d.samples, checked_at=d.checked_at)
                for d in drift.get(r.model_version, [])
            ],
        )
        for r in rows
    ]
    return Page(items=items, next_cursor=None)


@router.get("/api/v1/risk/models", dependencies=[Depends(requires("risk:read-models"))])
async def list_models(models: Models) -> Page[ModelInfo]:
    return await shown(models)


Manager = Annotated[Principal, Depends(requires("risk:manage-models"))]


@router.post("/api/v1/risk/models/{version}/activate")
async def activate(actor: Manager, version: Version, body: Change, models: Models, request: Request) -> Page[ModelInfo]:
    await models.change(actor, version, "ACTIVE", body.reason, client_ip(request))
    return await shown(models)


@router.post("/api/v1/risk/models/{version}/retire")
async def retire(actor: Manager, version: Version, body: Change, models: Models, request: Request) -> Page[ModelInfo]:
    await models.change(actor, version, "RETIRED", body.reason, client_ip(request))
    return await shown(models)
