"""HTTP routes of the ledger. Contract: shared/api-contracts/ledger.yaml."""

from typing import Annotated, Any, Literal, Self
from uuid import UUID

from dtps_kit.auth import Principal, requires, requires_scope
from dtps_kit.errors import invalid
from dtps_kit.ids import AccountId, JournalId, TransactionId
from dtps_kit.money import Money, MoneyError
from dtps_kit.service import Resources, resources_of
from dtps_kit.web import Body, Limit, Page, number_cursor, page
from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel, Field

from ledger_service.application import Ledger
from ledger_service.domain import HoldResult, JournalType, Posting, PostResult

router = APIRouter()
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


class Amount(Body):
    amount: Annotated[str, Field(max_length=21)]
    currency: Currency

    def money(self) -> Money:
        try:
            money = Money.parse(self.amount, self.currency)
        except MoneyError as error:
            raise invalid("amount", "INVALID_AMOUNT", str(error)) from error
        if not money.is_positive:
            raise invalid("amount", "INVALID_AMOUNT", "The amount must be greater than zero")
        return money


class PlaceHold(Amount):
    transaction_id: TransactionId
    transaction_type: JournalType
    account_id: AccountId
    ttl_seconds: Annotated[int, Field(ge=60, le=93600)]


class ReleaseHold(Amount):
    account_id: AccountId


class PostJournal(Amount):
    transaction_id: TransactionId
    journal_type: JournalType
    debit_account_id: AccountId
    credit_account_id: AccountId
    reverses_journal_id: JournalId | None
    correlation_id: UUID
    description: Annotated[str, Field(max_length=140)] | None


class Balance(BaseModel):
    account_id: AccountId
    currency: str
    posted: str
    held: str
    available: str
    version: int
    as_of: AwareDatetime


class Entry(BaseModel):
    journal_id: JournalId
    transaction_id: TransactionId
    line_no: int
    account_id: AccountId
    side: Literal["DEBIT", "CREDIT"]
    amount: str
    currency: str
    balance_after: str | None
    posted_at: AwareDatetime

    @classmethod
    def of(cls, row: Any) -> Self:
        values = {name: getattr(row, name) for name in cls.model_fields}
        values["amount"] = str(Money(row.amount, row.currency))
        if row.balance_after is not None:
            values["balance_after"] = str(Money(row.balance_after, row.currency))
        return cls(**values)


class Journal(BaseModel):
    id: JournalId
    transaction_id: TransactionId
    type: JournalType
    currency: str
    reverses_journal_id: JournalId | None
    description: str | None
    posted_at: AwareDatetime
    entries: list[Entry]


class Total(BaseModel):
    currency: str
    debits: str
    credits: str
    balanced: bool


class TrialBalance(BaseModel):
    as_of: AwareDatetime
    totals: list[Total]


class HoldAnswer(BaseModel):
    result: HoldResult
    replayed: bool


class ReleaseAnswer(BaseModel):
    result: Literal["RELEASED", "ALREADY_CAPTURED"]
    journal_id: JournalId | None


class PostAnswer(BaseModel):
    result: PostResult
    journal_id: JournalId | None
    posted_at: AwareDatetime | None
    replayed: bool


class StatementEntry(Entry):
    type: JournalType


class Statement(BaseModel):
    account_id: AccountId
    currency: str
    opening_balance: str
    closing_balance: str
    entries: list[StatementEntry]
    next_cursor: str | None


def use_cases(resources: Annotated[Resources, Depends(resources_of)]) -> Ledger:
    return resources.extra["ledger"]  # type: ignore[no-any-return]


Cases = Annotated[Ledger, Depends(use_cases)]
Position = Annotated[int | None, Depends(number_cursor)]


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


@router.get("/api/v1/ledger/accounts/{account_id}/entries", dependencies=[Depends(requires("ledger:read"))])
async def entries(
    account_id: AccountId,
    cases: Cases,
    before: Position,
    posted_from: AwareDatetime | None = None,
    posted_to: AwareDatetime | None = None,
    limit: Limit = 25,
) -> Page[Entry]:
    return page(await cases.entries(account_id, posted_from, posted_to, before, limit), limit, Entry.of)


@router.get("/api/v1/ledger/journals/{journal_id}", dependencies=[Depends(requires("ledger:read"))])
async def journal(journal_id: JournalId, cases: Cases) -> Journal:
    row, lines = await cases.journal(journal_id)
    return Journal(
        id=row.id,
        transaction_id=row.transaction_id,
        type=row.journal_type,
        currency=row.currency,
        reverses_journal_id=row.reverses_journal_id,
        description=row.description,
        posted_at=row.posted_at,
        entries=[Entry.of(line) for line in lines],
    )


@router.get("/api/v1/ledger/trial-balance", dependencies=[Depends(requires("ledger:read"))])
async def trial_balance(cases: Cases) -> TrialBalance:
    at, rows = await cases.trial_balance()
    totals = [
        Total(
            currency=r.currency,
            debits=f"{r.debits:.2f}",
            credits=f"{r.credits:.2f}",
            balanced=r.debits == r.credits,
        )
        for r in rows
    ]
    return TrialBalance(as_of=at, totals=totals)


@router.post("/internal/v1/holds", dependencies=[Depends(requires_scope("ledger:hold"))])
async def place_hold(body: PlaceHold, cases: Cases) -> HoldAnswer:
    result, replayed = await cases.place_hold(
        body.transaction_id, body.transaction_type, body.account_id, body.money(), body.ttl_seconds
    )
    return HoldAnswer(result=result, replayed=replayed)


@router.post("/internal/v1/holds/{transaction_id}/release", dependencies=[Depends(requires_scope("ledger:hold"))])
async def release_hold(transaction_id: TransactionId, body: ReleaseHold, cases: Cases) -> ReleaseAnswer:
    result, journal_id = await cases.release_hold(transaction_id, body.account_id, body.money())
    return ReleaseAnswer(result=result, journal_id=journal_id)


@router.post("/internal/v1/journals", dependencies=[Depends(requires_scope("ledger:post"))])
async def post_journal(body: PostJournal, cases: Cases) -> PostAnswer:
    posted = await cases.post(
        Posting(
            body.transaction_id,
            body.journal_type,
            body.debit_account_id,
            body.credit_account_id,
            body.money(),
            body.reverses_journal_id,
            body.correlation_id,
            body.description,
        )
    )
    return PostAnswer(
        result=posted.result, journal_id=posted.journal_id, posted_at=posted.posted_at, replayed=posted.replayed
    )


@router.post(
    "/internal/v1/ledger-accounts/{account_id}/close", dependencies=[Depends(requires_scope("ledger:close-account"))]
)
async def close_account(account_id: AccountId, cases: Cases) -> dict[str, str]:
    return {"result": await cases.close_account(account_id)}


@router.get(
    "/internal/v1/ledger-accounts/{account_id}/statement",
    dependencies=[Depends(requires_scope("ledger:read-statement"))],
)
async def statement(
    account_id: AccountId,
    cases: Cases,
    after: Position,
    posted_from: AwareDatetime,
    posted_to: AwareDatetime,
    limit: Limit = 25,
) -> Statement:
    account, opening, closing, rows = await cases.statement(account_id, posted_from, posted_to, after, limit)
    found = page(rows, limit, StatementEntry.of)
    return Statement(
        account_id=account.id,
        currency=account.currency,
        opening_balance=str(Money(opening, account.currency)),
        closing_balance=str(Money(closing, account.currency)),
        entries=found.items,
        next_cursor=found.next_cursor,
    )
