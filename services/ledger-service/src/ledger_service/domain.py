"""Rules of the ledger. No framework and no database."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from dtps_kit.money import Money

CASH_CLEARING = UUID("00000000-0000-7000-8000-000000000001")
ADJUSTMENTS = UUID("00000000-0000-7000-8000-000000000002")

type JournalType = Literal["TRANSFER", "DEPOSIT", "REVERSAL", "ADJUSTMENT"]
type HoldResult = Literal["ACTIVE", "INSUFFICIENT_FUNDS", "ACCOUNT_NOT_ACTIVE", "HOLD_CLOSED", "COMMAND_CONFLICT"]
type PostResult = Literal[
    "POSTED",
    "HOLD_NOT_ACTIVE",
    "INSUFFICIENT_FUNDS",
    "ACCOUNT_NOT_ACTIVE",
    "DESTINATION_UNAVAILABLE",
    "COMMAND_CONFLICT",
]


@dataclass(frozen=True)
class Posting:
    transaction_id: UUID
    journal_type: JournalType
    debit: UUID
    credit: UUID
    money: Money
    reverses_journal_id: UUID | None
    correlation_id: UUID
    description: str | None


@dataclass(frozen=True)
class LedgerAccount:
    id: UUID
    kind: str
    status: str
    currency: str


def usable(kind: JournalType, account: LedgerAccount | None) -> bool:
    """BR-05 and BR-16: approved corrections may touch a suspended account. A closed one is final."""
    allowed = {"ACTIVE", "SUSPENDED"} if kind in {"REVERSAL", "ADJUSTMENT"} else {"ACTIVE"}
    return account is not None and account.status in allowed


def accounts_fit(posting: Posting) -> bool:
    """Which system account may take part. Customers cannot create money (BR-22)."""
    system = {CASH_CLEARING, ADJUSTMENTS}
    match posting.journal_type:
        case "TRANSFER":
            return not system & {posting.debit, posting.credit}
        case "DEPOSIT":
            return posting.debit == CASH_CLEARING and posting.credit not in system
        case "ADJUSTMENT":
            return len(system & {posting.debit, posting.credit}) == 1 and ADJUSTMENTS in {posting.debit, posting.credit}
        case "REVERSAL":
            return True  # compared with the original journal instead
