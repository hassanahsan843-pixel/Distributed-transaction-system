"""HTTP routes of the ledger. Contract: shared/api-contracts/ledger.yaml."""

from datetime import datetime
from typing import Annotated

from dtps_kit.auth import Principal, requires, requires_scope
from dtps_kit.ids import AccountId
from dtps_kit.money import Money
from dtps_kit.service import Resources, resources_of
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ledger_service.application import Ledger

router = APIRouter()


class Balance(BaseModel):
    account_id: AccountId
    currency: str
    posted: str
    held: str
    available: str
    version: int
    as_of: datetime


def use_cases(resources: Annotated[Resources, Depends(resources_of)]) -> Ledger:
    return resources.extra["ledger"]  # type: ignore[no-any-return]


Cases = Annotated[Ledger, Depends(use_cases)]


@router.get("/api/v1/accounts/{account_id}/balance")
async def balance(
    user: Annotated[Principal, Depends(requires("ledger:read-balance"))], account_id: AccountId, cases: Cases
) -> Balance:
    row = await cases.balance(user, account_id)
    return Balance(
        account_id=row.id,
        currency=row.currency,
        posted=str(Money(row.posted, row.currency)),
        held=str(Money(row.held, row.currency)),
        available=str(Money(row.available, row.currency)),
        version=row.version,
        as_of=row.as_of,
    )


@router.post(
    "/internal/v1/ledger-accounts/{account_id}/close", dependencies=[Depends(requires_scope("ledger:close-account"))]
)
async def close_account(account_id: AccountId, cases: Cases) -> dict[str, str]:
    return {"result": await cases.close_account(account_id)}
