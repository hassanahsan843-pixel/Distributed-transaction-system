"""HTTP routes of accounts. Contract: shared/api-contracts/account.yaml."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from dtps_kit.auth import Principal, requires, requires_scope
from dtps_kit.errors import invalid
from dtps_kit.idempotency import key_header
from dtps_kit.ids import AccountId, ApprovalId, UserId
from dtps_kit.money import Money, MoneyError
from dtps_kit.service import Resources, resources_of
from dtps_kit.web import Body, Limit, Page, etag, number_cursor, page, uuid_cursor
from fastapi import APIRouter, Depends, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from account_service.application import Accounts, money
from account_service.domain import Limits, ValidationResult

router = APIRouter()
Type = Literal["CHECKING", "SAVINGS", "BUSINESS"]
Status = Literal["PENDING_ACTIVATION", "ACTIVE", "SUSPENDED", "CLOSED"]
ApprovalStatus = Literal["PENDING", "APPROVED", "REJECTED", "EXPIRED"]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Amount = Annotated[str, Field(max_length=21)]


class OpenAccount(Body):
    type: Type
    currency: Currency
    display_name: Annotated[str, Field(min_length=1, max_length=60, pattern=r"^[^\x00-\x1f\x7f]+$")]
    owner_id: UserId | None = None


class Reason(Body):
    reason: Annotated[str, Field(min_length=3, max_length=500)]


class ChangeLimits(Reason):
    per_transfer_limit: Amount
    daily_limit: Amount


class Lookup(Body):
    account_number: Annotated[str, Field(pattern=r"^[0-9]{12}$")]


class ValidateTransfer(Body):
    transaction_type: Literal["TRANSFER", "DEPOSIT", "REVERSAL", "ADJUSTMENT"]
    initiated_by: UserId
    source_account_id: AccountId | None
    destination_account_id: AccountId | None
    amount: Amount
    currency: Currency


class Account(BaseModel):
    id: AccountId
    owner_id: UserId
    account_number: str
    type: Type
    currency: str
    status: Status
    display_name: str
    per_transfer_limit: str
    daily_limit: str
    version: int
    created_at: datetime

    @classmethod
    def of(cls, row: Any) -> Self:
        values = {name: getattr(row, name) for name in cls.model_fields}
        for name in ("per_transfer_limit", "daily_limit"):
            values[name] = money(values[name], row.currency)
        return cls(**values)


class Change(BaseModel):
    field: Literal["status", "limits"]
    old_value: dict[str, Any] | None
    new_value: dict[str, Any]
    reason: str
    changed_by: UserId
    changed_at: datetime

    @classmethod
    def of(cls, row: Any) -> Self:
        return cls.model_validate(row, from_attributes=True)


class Recipient(BaseModel):
    account_id: AccountId
    masked_name: str
    currency: str


class Approval(BaseModel):
    id: ApprovalId
    account_id: AccountId
    per_transfer_limit: str
    daily_limit: str
    reason: str
    status: ApprovalStatus
    requested_by: UserId
    decided_by: UserId | None
    expires_at: datetime
    created_at: datetime

    @classmethod
    def of(cls, row: Any) -> Self:
        values = {name: getattr(row, name) for name in cls.model_fields}
        for name in ("per_transfer_limit", "daily_limit"):
            values[name] = f"{values[name]:.2f}"
        return cls(**values)


class Validation(BaseModel):
    result: ValidationResult
    daily_limit: str | None
    source_owner_id: UserId | None
    destination_owner_id: UserId | None


def parse_amount(text: str, currency: str, field: str) -> Decimal:
    try:
        amount = Money.parse(text, currency)
    except MoneyError as error:
        raise invalid(field, "INVALID_AMOUNT", str(error)) from error
    if not amount.is_positive:
        raise invalid(field, "INVALID_AMOUNT", "The amount must be greater than zero")
    return amount.amount


def use_cases(resources: Annotated[Resources, Depends(resources_of)]) -> Accounts:
    return resources.extra["accounts"]  # type: ignore[no-any-return]


Cases = Annotated[Accounts, Depends(use_cases)]
Res = Annotated[Resources, Depends(resources_of)]
Reader = Annotated[Principal, Depends(requires("accounts:read"))]
Manager = Annotated[Principal, Depends(requires("accounts:manage"))]
Approver = Annotated[Principal, Depends(requires("accounts:approve-limits"))]


@router.post("/api/v1/accounts", status_code=201)
async def open_account(
    user: Annotated[Principal, Depends(requires("accounts:create"))],
    body: OpenAccount,
    cases: Cases,
    res: Res,
    key: Annotated[str, Depends(key_header)],
) -> JSONResponse:
    await res.limiter.check("open-account", str(user.uid), 10, 3600)
    stored, replayed = await cases.open(user, key, body.model_dump(), lambda row: Account.of(row).model_dump_json())
    headers = {"Location": f"/api/v1/accounts/{stored['id']}"} | ({"Idempotency-Replayed": "true"} if replayed else {})
    return JSONResponse(stored, 201, headers)


@router.get("/api/v1/accounts")
async def accounts(
    user: Reader,
    cases: Cases,
    before: Annotated[UUID | None, Depends(uuid_cursor)],
    status: Status | None = None,
    owner_id: UserId | None = None,
    limit: Limit = 25,
) -> Page[Account]:
    return page(await cases.list(user, status, owner_id, before, limit), limit, Account.of)


@router.post("/api/v1/accounts/lookup")
async def lookup(
    user: Annotated[Principal, Depends(requires("accounts:lookup"))], body: Lookup, cases: Cases, res: Res
) -> Recipient:
    await res.limiter.check("lookup", str(user.uid), 10, 60)
    found = await cases.lookup(body.account_number)
    return Recipient(account_id=found.id, masked_name=found.owner_masked_name, currency=found.currency)


@router.get("/api/v1/accounts/{account_id}")
async def account(user: Reader, account_id: AccountId, response: Response, cases: Cases) -> Account:
    found = Account.of(await cases.get(user, account_id))
    etag(response, found.version)
    return found


@router.get("/api/v1/accounts/{account_id}/history")
async def history(
    user: Annotated[Principal, Depends(requires("accounts:read-history"))],
    account_id: AccountId,
    cases: Cases,
    before: Annotated[int | None, Depends(number_cursor)],
    limit: Limit = 25,
) -> Page[Change]:
    return page(await cases.history(user, account_id, before, limit), limit, Change.of)


@router.post("/api/v1/accounts/{account_id}/close")
async def close(
    user: Annotated[Principal, Depends(requires("accounts:close"))], account_id: AccountId, body: Reason, cases: Cases
) -> Account:
    return Account.of(await cases.close(user, account_id, body.reason))


@router.post("/api/v1/admin/accounts/{account_id}/suspend")
async def suspend(user: Manager, account_id: AccountId, body: Reason, cases: Cases) -> Account:
    return Account.of(await cases.set_suspended(user, account_id, True, body.reason))


@router.post("/api/v1/admin/accounts/{account_id}/reactivate")
async def reactivate(user: Manager, account_id: AccountId, body: Reason, cases: Cases) -> Account:
    return Account.of(await cases.set_suspended(user, account_id, False, body.reason))


@router.post("/api/v1/admin/accounts/{account_id}/limits", response_model=None)
async def change_limits(
    user: Annotated[Principal, Depends(requires("accounts:manage-limits"))],
    account_id: AccountId,
    body: ChangeLimits,
    cases: Cases,
) -> Account | JSONResponse:
    # USD is the only currency, so its scale applies to every account
    limits = Limits(
        parse_amount(body.per_transfer_limit, "USD", "per_transfer_limit"),
        parse_amount(body.daily_limit, "USD", "daily_limit"),
    )
    row, waiting = await cases.change_limits(user, account_id, limits, body.reason)
    return JSONResponse(Approval.of(row).model_dump(mode="json"), 202) if waiting else Account.of(row)


@router.get("/api/v1/limit-approvals")
async def approvals(
    _: Approver,
    cases: Cases,
    before: Annotated[UUID | None, Depends(uuid_cursor)],
    status: ApprovalStatus | None = None,
    limit: Limit = 25,
) -> Page[Approval]:
    return page(await cases.approvals(status, before, limit), limit, Approval.of)


@router.post("/api/v1/limit-approvals/{approval_id}/approve")
async def approve(user: Approver, approval_id: ApprovalId, body: Reason, cases: Cases) -> Approval:
    return Approval.of(await cases.decide(user, approval_id, True, body.reason))


@router.post("/api/v1/limit-approvals/{approval_id}/reject")
async def reject(user: Approver, approval_id: ApprovalId, body: Reason, cases: Cases) -> Approval:
    return Approval.of(await cases.decide(user, approval_id, False, body.reason))


@router.post("/internal/v1/accounts/validate-transfer", dependencies=[Depends(requires_scope("account:validate"))])
async def validate_transfer(body: ValidateTransfer, cases: Cases) -> Validation:
    if body.currency != "USD":
        return Validation(result="CURRENCY_MISMATCH", daily_limit=None, source_owner_id=None, destination_owner_id=None)
    amount = Money(parse_amount(body.amount, body.currency, "amount"), body.currency)
    result, source, destination = await cases.validate_transfer(
        body.transaction_type, body.initiated_by, body.source_account_id, body.destination_account_id, amount
    )
    return Validation(
        result=result,
        daily_limit=money(source.limits.daily, source.currency) if source else None,
        source_owner_id=source.owner_id if source else None,
        destination_owner_id=destination.owner_id if destination else None,
    )
