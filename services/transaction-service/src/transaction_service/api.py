"""HTTP routes of transactions. Contract: shared/api-contracts/transaction.yaml."""

from typing import Annotated, Any, Literal, Self
from uuid import UUID

from dtps_kit.auth import Principal, requires
from dtps_kit.errors import invalid
from dtps_kit.idempotency import key_header
from dtps_kit.ids import AccountId, ApprovalId, JournalId, TransactionId, UserId
from dtps_kit.money import Money, MoneyError
from dtps_kit.service import Resources, resources_of
from dtps_kit.web import Body, Limit, Page, page, uuid_cursor
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, Field

from transaction_service.application import Accepted, Detail, Filters, Transactions
from transaction_service.domain import SUPPORTED_CURRENCIES, Status, Type

router = APIRouter()
ApprovalStatus = Literal["PENDING", "APPROVED", "REJECTED", "EXPIRED"]
Text = Annotated[str, Field(max_length=140, pattern=r"^[^\x00-\x1f\x7f]*$")]
AmountText = Annotated[str, Field(max_length=21)]


def parse_amount(text: str, currency: str, field: str = "amount") -> Money:
    if currency not in SUPPORTED_CURRENCIES:
        raise invalid("currency", "UNSUPPORTED_CURRENCY", "This currency is not supported")
    try:
        money = Money.parse(text, currency)
    except MoneyError as error:
        raise invalid(field, "INVALID_AMOUNT", str(error)) from error
    if not money.is_positive:
        raise invalid(field, "INVALID_AMOUNT", "The amount must be greater than zero")
    return money


class Amount(Body):
    amount: AmountText
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]

    def money(self) -> Money:
        return parse_amount(self.amount, self.currency)


class Reason(Body):
    reason: Annotated[str, Field(min_length=3, max_length=500)]


class CreateTransfer(Amount):
    source_account_id: AccountId
    destination_account_id: AccountId
    description: Text | None = None


class CreateDeposit(Amount, Reason):
    account_id: AccountId
    external_reference: Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[\x21-\x7E]+$")]


class CreateAdjustment(Amount, Reason):
    account_id: AccountId
    direction: Literal["CREDIT_CUSTOMER", "DEBIT_CUSTOMER"]


class Transaction(BaseModel):
    id: TransactionId
    type: Type
    status: Status
    source_account_id: AccountId
    destination_account_id: AccountId
    amount: str
    currency: str
    description: str | None
    reason_code: str | None
    created_at: AwareDatetime
    version: int

    @classmethod
    def of(cls, row: Any) -> Self:
        values: dict[str, Any] = {name: getattr(row, name) for name in Transaction.model_fields}
        values["amount"] = str(Money(row.amount, row.currency))
        return cls(**values)


class Change(BaseModel):
    status: Status
    reason_code: str | None
    changed_at: AwareDatetime


class Risk(BaseModel):
    mode: str
    decision: str | None
    score: float | None


class TransactionDetail(Transaction):
    completed_at: AwareDatetime | None
    journal_id: JournalId | None
    reverses_transaction_id: TransactionId | None
    reversal_transaction_id: TransactionId | None
    can_cancel: bool
    status_history: list[Change]
    risk: Risk | None = None


class Approval(BaseModel):
    id: ApprovalId
    kind: Literal["REVERSAL", "ADJUSTMENT", "DEPOSIT"]
    status: ApprovalStatus
    details: dict[str, Any]
    reason: str
    requested_by: UserId
    decided_by: UserId | None
    decision_note: str | None
    transaction_id: TransactionId | None
    expires_at: AwareDatetime
    created_at: AwareDatetime

    @classmethod
    def of(cls, row: Any) -> Self:
        names = [name for name in cls.model_fields if name != "details"]
        return cls(details=row.payload, **{name: getattr(row, name) for name in names})


def detail(found: Detail) -> JSONResponse:
    row = found.row
    shown = TransactionDetail(
        **Transaction.of(row).model_dump(),
        completed_at=row.completed_at,
        journal_id=row.journal_id,
        reverses_transaction_id=row.reverses_transaction_id,
        reversal_transaction_id=found.reversal,
        can_cancel=found.can_cancel,
        status_history=[Change.model_validate(h, from_attributes=True) for h in found.history],
    )
    # Only staff see the assessment, so that customers cannot learn to avoid it
    if found.staff and row.risk_mode:
        score = float(row.risk_score) if row.risk_score is not None else None
        shown.risk = Risk(mode=row.risk_mode, decision=row.risk_decision, score=score)
    return JSONResponse(shown.model_dump(mode="json", exclude=None if shown.risk else {"risk"}))


def show_transaction(row: Any) -> str:
    return Transaction.of(row).model_dump_json()


def show_approval(row: Any) -> str:
    return Approval.of(row).model_dump_json()


def accepted(answer: Accepted, body: Any = None) -> JSONResponse:
    path = "transactions" if answer.kind == "transaction" else "transaction-approvals"
    shown = body or answer.body
    identifier = answer.body["id"]
    headers = {"Location": f"/api/v1/{path}/{identifier}"}
    if answer.replayed:
        headers["Idempotency-Replayed"] = "true"
    return JSONResponse(shown, 202, headers)


def use_cases(resources: Annotated[Resources, Depends(resources_of)]) -> Transactions:
    return resources.extra["transactions"]  # type: ignore[no-any-return]


Cases = Annotated[Transactions, Depends(use_cases)]
Res = Annotated[Resources, Depends(resources_of)]
Key = Annotated[str, Depends(key_header)]
Before = Annotated[UUID | None, Depends(uuid_cursor)]
Reader = Annotated[Principal, Depends(requires("transactions:read"))]
Approver = Annotated[Principal, Depends(requires("transactions:approve"))]


@router.post("/api/v1/transactions", status_code=202)
async def create_transfer(
    user: Annotated[Principal, Depends(requires("transactions:create"))],
    body: CreateTransfer,
    cases: Cases,
    res: Res,
    key: Key,
) -> JSONResponse:
    per_minute = res.settings.transfers_per_minute  # type: ignore[attr-defined]
    await res.limiter.check("transfer", str(user.uid), per_minute, 60)
    return accepted(
        await cases.transfer(
            user,
            key,
            body.source_account_id,
            body.destination_account_id,
            body.money(),
            body.description or None,
            show_transaction,
        )
    )


@router.get("/api/v1/transactions")
async def transactions(
    user: Reader,
    cases: Cases,
    before: Before,
    account_id: AccountId | None = None,
    status: Status | None = None,
    type: Type | None = None,
    created_from: AwareDatetime | None = None,
    created_to: AwareDatetime | None = None,
    min_amount: AmountText | None = None,
    max_amount: AmountText | None = None,
    limit: Limit = 25,
) -> Page[Transaction]:
    low = parse_amount(min_amount, "USD", "min_amount").amount if min_amount else None
    high = parse_amount(max_amount, "USD", "max_amount").amount if max_amount else None
    filters = Filters(account_id, status, type, created_from, created_to, low, high)
    return page(await cases.list(user, filters, before, limit), limit, Transaction.of)


@router.get("/api/v1/transactions/{transaction_id}")
async def transaction(user: Reader, transaction_id: TransactionId, cases: Cases) -> JSONResponse:
    return detail(await cases.get(user, transaction_id))


@router.post("/api/v1/transactions/{transaction_id}/cancel")
async def cancel(
    user: Annotated[Principal, Depends(requires("transactions:cancel"))],
    transaction_id: TransactionId,
    body: Reason,
    cases: Cases,
) -> JSONResponse:
    return detail(await cases.cancel(user, transaction_id, body.reason))


@router.post("/api/v1/transactions/{transaction_id}/reverse", status_code=202)
async def reverse(
    user: Annotated[Principal, Depends(requires("transactions:reverse"))],
    transaction_id: TransactionId,
    body: Reason,
    cases: Cases,
    key: Key,
) -> JSONResponse:
    return accepted(await cases.reverse(user, key, transaction_id, body.reason, show_approval))


@router.post("/api/v1/deposits", status_code=202)
async def deposit(
    user: Annotated[Principal, Depends(requires("transactions:deposit"))], body: CreateDeposit, cases: Cases, key: Key
) -> JSONResponse:
    def show(row: Any) -> str:
        return show_approval(row) if hasattr(row, "payload") else show_transaction(row)

    answer = await cases.deposit(user, key, body.account_id, body.money(), body.external_reference, body.reason, show)
    return accepted(answer, {"kind": answer.kind.upper(), answer.kind: answer.body})


@router.post("/api/v1/adjustments", status_code=202)
async def adjust(
    user: Annotated[Principal, Depends(requires("transactions:adjust"))],
    body: CreateAdjustment,
    cases: Cases,
    key: Key,
) -> JSONResponse:
    return accepted(
        await cases.adjust(user, key, body.account_id, body.direction, body.money(), body.reason, show_approval)
    )


@router.get("/api/v1/transaction-approvals")
async def approvals(
    _: Approver, cases: Cases, before: Before, status: ApprovalStatus | None = None, limit: Limit = 25
) -> Page[Approval]:
    return page(await cases.approvals(status, before, limit), limit, Approval.of)


@router.post("/api/v1/transaction-approvals/{approval_id}/approve")
async def approve(user: Approver, approval_id: ApprovalId, body: Reason, cases: Cases) -> Approval:
    return Approval.of(await cases.decide(user, approval_id, True, body.reason))


@router.post("/api/v1/transaction-approvals/{approval_id}/reject")
async def reject(user: Approver, approval_id: ApprovalId, body: Reason, cases: Cases) -> Approval:
    return Approval.of(await cases.decide(user, approval_id, False, body.reason))
