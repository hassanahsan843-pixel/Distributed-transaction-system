"""What must agree, and how bad it is if it does not (Blueprint 6.9). No framework and no database."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

GRACE: Final = timedelta(minutes=5)
OVERLAP: Final = timedelta(minutes=10)
# A transaction that started this long before may still have changed since the last run
LONGEST_LIFE: Final = timedelta(hours=27)
STUCK_AFTER: Final = timedelta(minutes=15)  # the workflow gives up after 10 minutes
REVIEW_STUCK_AFTER: Final = timedelta(hours=24, minutes=15)
MOST_PER_CHECK: Final = 1000

POSTED: Final = frozenset({"POSTED", "COMPLETED", "REVERSED"})
REFUSED: Final = frozenset({"REJECTED", "FAILED", "CANCELLED", "EXPIRED"})
SEVERITY: Final = {
    "BALANCE_MISMATCH": "CRITICAL",
    "HOLD_MISMATCH": "HIGH",
    "UNBALANCED_JOURNAL": "CRITICAL",
    "TRIAL_BALANCE": "CRITICAL",
    "MISSING_JOURNAL": "CRITICAL",
    "UNEXPECTED_JOURNAL": "CRITICAL",
    "AMOUNT_MISMATCH": "CRITICAL",
    "DUPLICATE_POSTING": "CRITICAL",
    "STUCK_TRANSACTION": "HIGH",
    "ORPHAN_HOLD": "MEDIUM",
    "VERSION_GAP": "CRITICAL",
}


@dataclass(frozen=True)
class Difference:
    type: str
    entity: UUID | str
    expected: Mapping[str, Any]
    actual: Mapping[str, Any]
    severity: str = ""

    @property
    def level(self) -> str:
        return self.severity or SEVERITY[self.type]

    @property
    def fingerprint(self) -> str:
        return f"{self.type}:{self.entity}"


def first_id(moment: datetime) -> UUID:
    """Identifiers contain their time of creation (UUIDv7), so the primary key also finds what is recent."""
    return UUID(int=max(0, int(moment.timestamp() * 1000)) << 80)


def compare(transactions: Iterable[Any], journals: Iterable[Any]) -> list[Difference]:
    """R5: a transaction that says its money moved has a journal with the same amount and accounts."""
    found: list[Difference] = []
    by_transaction: dict[UUID, list[dict[str, Any]]] = {}
    for j in journals:
        by_transaction.setdefault(j.transaction_id, []).append(
            {
                "journal_id": str(j.id),
                "type": j.journal_type,
                "amount": str(j.amount),
                "currency": j.currency,
                "debit": str(j.debit),
                "credit": str(j.credit),
            }
        )
    for t in transactions:
        if t.status not in POSTED:
            continue
        expected = {
            "journal_id": str(t.journal_id),
            "type": t.type,
            "amount": str(t.amount),
            "currency": t.currency,
            "debit": str(t.source_account_id),
            "credit": str(t.destination_account_id),
        }
        actual = by_transaction.get(t.id, [])
        if not actual:
            found.append(Difference("MISSING_JOURNAL", t.id, expected, {}))
        elif expected not in actual:  # that there is more than one is found by R7
            found.append(Difference("AMOUNT_MISMATCH", t.id, expected, actual[0]))
    return found


def unexpected(journals: Iterable[Any], transactions: Iterable[Any]) -> list[Difference]:
    """R6: money moved only for a transaction that says so. An unfinished one can still catch up by itself."""
    found, by_id = [], {t.id: t for t in transactions}
    for journal in journals:
        t = by_id.get(journal.transaction_id)
        if t is None or t.status not in POSTED:
            unfinished = t is not None and t.status not in REFUSED
            found.append(
                Difference(
                    "UNEXPECTED_JOURNAL",
                    journal.transaction_id,
                    {"status": sorted(POSTED)},
                    {"status": t.status if t else None, "journal_id": str(journal.id)},
                    "HIGH" if unfinished else "",
                )
            )
    return found


def orphans(holds: Iterable[Any], transactions: Iterable[Any], cutoff: datetime) -> list[Difference]:
    """R9: only a transaction that is under way keeps money held."""
    found, by_id = [], {t.id: t for t in transactions}
    for hold in holds:
        t = by_id.get(hold.transaction_id)
        ended = t is None or (t.status in REFUSED | POSTED and t.updated_at < cutoff)
        if hold.updated_at < cutoff and ended:
            actual = {"status": t.status if t else None, "hold_id": str(hold.id), "amount": str(hold.amount)}
            found.append(Difference("ORPHAN_HOLD", hold.transaction_id, {"active_holds": 0}, actual))
    return found
