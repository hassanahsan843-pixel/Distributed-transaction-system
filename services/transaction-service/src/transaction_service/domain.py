"""Rules of transactions. No framework and no database."""

from datetime import timedelta
from decimal import Decimal
from typing import Final, Literal
from uuid import UUID

type Type = Literal["TRANSFER", "DEPOSIT", "REVERSAL", "ADJUSTMENT"]
type Status = Literal[
    "PENDING",
    "VALIDATING",
    "RISK_CHECK",
    "UNDER_REVIEW",
    "PROCESSING",
    "POSTED",
    "COMPLETED",
    "REVERSED",
    "REJECTED",
    "FAILED",
    "CANCELLED",
    "EXPIRED",
]

# System accounts, known to the Transaction and the Ledger Service (Blueprint 3.4)
CASH_CLEARING: Final = UUID("00000000-0000-7000-8000-000000000001")
ADJUSTMENTS: Final = UUID("00000000-0000-7000-8000-000000000002")
SYSTEM_ACCOUNTS: Final = frozenset({CASH_CLEARING, ADJUSTMENTS})

# SRS 4.3. The database has the same table and refuses everything else
TRANSITIONS: Final[dict[str, frozenset[str]]] = {
    "PENDING": frozenset({"VALIDATING", "CANCELLED", "EXPIRED"}),
    "VALIDATING": frozenset({"RISK_CHECK", "REJECTED", "FAILED"}),
    "RISK_CHECK": frozenset({"PROCESSING", "UNDER_REVIEW", "REJECTED", "FAILED"}),
    "UNDER_REVIEW": frozenset({"PROCESSING", "REJECTED", "CANCELLED", "EXPIRED"}),
    "PROCESSING": frozenset({"POSTED", "REJECTED", "FAILED"}),
    "POSTED": frozenset({"COMPLETED"}),
    "COMPLETED": frozenset({"REVERSED"}),
}
REFUSED: Final = frozenset({"REJECTED", "FAILED", "CANCELLED", "EXPIRED"})
CANCELLABLE: Final = frozenset({"PENDING", "UNDER_REVIEW"})
# The recipient sees a transfer once the money has moved, and never a refused attempt of the sender
VISIBLE_TO_RECIPIENT: Final = frozenset({"POSTED", "COMPLETED", "REVERSED"})
# Statuses that other services are told about
EVENTS: Final = {
    "PENDING": "transaction.created",
    "UNDER_REVIEW": "transaction.under_review",
    "POSTED": "transaction.posted",
    "COMPLETED": "transaction.completed",
    "REVERSED": "transaction.reversed",
    "REJECTED": "transaction.rejected",
    "FAILED": "transaction.failed",
    "CANCELLED": "transaction.cancelled",
    "EXPIRED": "transaction.expired",
}

SUPPORTED_CURRENCIES: Final = frozenset({"USD"})
DEPOSIT_WITHOUT_APPROVAL: Final = Decimal(10000)
REVERSAL_WINDOW: Final = timedelta(days=30)
APPROVAL_LIFE: Final = timedelta(hours=72)
START_WITHIN: Final = timedelta(minutes=10)
REVIEW_WITHIN: Final = timedelta(hours=24)
# How long a step before the posting may wait for another service
GIVE_UP_AFTER: Final = timedelta(minutes=10)
HOLD_SECONDS: Final = 15 * 60
REVIEW_HOLD_SECONDS: Final = 26 * 3600  # longer than a review may take
# Without an answer of the Risk Service, only small transfers to known recipients pass (FR-08.6)
FALLBACK_AMOUNT: Final = Decimal(100)
FALLBACK_DAILY: Final = Decimal(300)


ENDED: frozenset[Status] = frozenset({"COMPLETED", "REVERSED", "REJECTED", "FAILED", "CANCELLED", "EXPIRED"})


def can_change(old: str, new: str) -> bool:
    return new in TRANSITIONS.get(old, frozenset())
