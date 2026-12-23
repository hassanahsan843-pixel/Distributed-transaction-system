"""Rules of accounts. No framework and no database."""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID

from dtps_kit.money import Money

SUPPORTED_CURRENCIES = frozenset({"USD"})
MAX_ACCOUNTS = 10
APPROVAL_LIFE = timedelta(hours=72)
DEFAULT_PER_TRANSFER = Decimal(10000)
DEFAULT_DAILY = Decimal(25000)

type TransactionType = Literal["TRANSFER", "DEPOSIT", "REVERSAL", "ADJUSTMENT"]
type ValidationResult = Literal[
    "VALID", "ACCOUNT_NOT_ACTIVE", "DESTINATION_UNAVAILABLE", "CURRENCY_MISMATCH", "LIMIT_EXCEEDED"
]


@dataclass(frozen=True)
class Limits:
    per_transfer: Decimal
    daily: Decimal

    @property
    def consistent(self) -> bool:
        return 0 < self.per_transfer <= self.daily

    def needs_approval(self, current: Limits) -> bool:
        """BR-14: an increase above the default needs a second person."""
        return (self.per_transfer > current.per_transfer and self.per_transfer > DEFAULT_PER_TRANSFER) or (
            self.daily > current.daily and self.daily > DEFAULT_DAILY
        )


@dataclass(frozen=True)
class AccountState:
    id: UUID
    owner_id: UUID
    status: str
    currency: str
    limits: Limits
    owner_status: str | None


def validate(
    kind: TransactionType,
    initiated_by: UUID,
    source: AccountState | None,
    destination: AccountState | None,
    amount: Money,
) -> ValidationResult:
    """BR-05, BR-08, BR-09, BR-11, BR-15, BR-16."""
    # Approved corrections may touch a suspended account
    usable = {"ACTIVE", "SUSPENDED"} if kind in {"REVERSAL", "ADJUSTMENT"} else {"ACTIVE"}
    if kind == "TRANSFER" and (source is None or source.owner_id != initiated_by or source.owner_status != "ACTIVE"):
        return "ACCOUNT_NOT_ACTIVE"
    if source is not None and source.status not in usable:
        return "ACCOUNT_NOT_ACTIVE"
    if destination is not None and destination.status not in usable:
        return "DESTINATION_UNAVAILABLE"
    if kind in {"TRANSFER", "DEPOSIT"} and destination is None:
        return "DESTINATION_UNAVAILABLE"
    if source is not None and destination is not None and source.id == destination.id:
        return "DESTINATION_UNAVAILABLE"
    if any(a is not None and a.currency != amount.currency for a in (source, destination)):
        return "CURRENCY_MISMATCH"
    if kind == "TRANSFER" and source is not None and amount.amount > source.limits.per_transfer:
        return "LIMIT_EXCEEDED"
    return "VALID"
