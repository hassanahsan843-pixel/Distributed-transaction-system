"""Rules about suspicious transfers (Blueprint 6.10). No framework and no database.

The same features, rules and parameters always give the same decision (FR-08).
"""

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final, Literal, Self

from risk_features import Past

type Decision = Literal["APPROVE", "REVIEW", "REJECT"]
type Parameters = Mapping[str, Any]

DAY: Final = 86_400 * 10**6  # in microseconds
REVIEW_LIFE: Final = timedelta(hours=24)


EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


def microseconds(at: datetime | None) -> int | None:
    """Since 1970, as whole numbers. A float would lose the last digits."""
    return None if at is None else (at - EPOCH) // timedelta(microseconds=1)


@dataclass(frozen=True)
class Features:
    """What was known about the source account when the transfer was created. Hours and days look back from then."""

    amount: Decimal
    outgoing_1h: int  # including this transfer
    rejected_1h: int
    average_30d: Decimal
    known_recipient: bool
    received_1h: Decimal
    sent_1h: Decimal  # including this transfer
    idle_days: int | None  # None without any earlier activity and without a known opening date
    account_age_days: int | None
    history: int  # completed outgoing transfers in a year
    same_hour: int  # of those, how many in this hour of the day

    @classmethod
    def of(cls, cents: int, at: int, past: Past) -> Self:
        def money(value: int) -> Decimal:
            return Decimal(value).scaleb(-2)

        last = past.last_activity if past.last_activity is not None else past.opened
        return cls(
            amount=money(cents),
            outgoing_1h=past.sent_1h + 1,
            rejected_1h=past.refused_1h,
            average_30d=round(money(past.paid_value_30d) / past.paid_30d, 4) if past.paid_30d else Decimal(0),
            known_recipient=past.known_recipient,
            received_1h=money(past.received_1h),
            sent_1h=money(past.value_1h + cents),
            idle_days=(at - last) // DAY if last is not None else None,
            account_age_days=(at - past.opened) // DAY if past.opened is not None else None,
            history=past.paid_year,
            same_hour=past.paid_same_hour,
        )

    def as_json(self) -> dict[str, Any]:
        return {k: str(v) if isinstance(v, Decimal) else v for k, v in asdict(self).items()}


def _over(f: Features, p: Parameters) -> bool:
    return f.amount > Decimal(p["amount"])


RULES: Final[dict[str, Callable[[Features, Parameters], bool]]] = {
    "LARGE_AMOUNT": lambda f, p: _over(f, p) and f.amount > f.average_30d * int(p["times"]),
    "HIGH_FREQUENCY": lambda f, p: f.outgoing_1h > int(p["count"]),
    "EXTREME_FREQUENCY": lambda f, p: f.outgoing_1h > int(p["count"]),
    "DORMANT_ACTIVITY": lambda f, p: _over(f, p) and f.idle_days is not None and f.idle_days >= int(p["days"]),
    "UNUSUAL_TIME": lambda f, p: (
        _over(f, p) and f.history >= int(p["min_history"]) and f.same_hour * 100 < f.history * int(p["percent"])
    ),
    "REPEATED_FAILURES": lambda f, p: f.rejected_1h >= int(p["count"]),
    "NEW_RECIPIENT_LARGE": lambda f, p: _over(f, p) and not f.known_recipient,
    "RAPID_PASS_THROUGH": lambda f, p: (
        f.sent_1h > Decimal(p["amount"]) and f.sent_1h * 100 > f.received_1h * int(p["percent"]) > 0
    ),
    # An account whose opening has not been heard of yet is treated as new
    "NEW_ACCOUNT_LARGE": lambda f, p: (
        _over(f, p) and (f.account_age_days is None or f.account_age_days < int(p["days"]))
    ),
}


@dataclass(frozen=True)
class Rule:
    code: str
    version: int
    parameters: Parameters
    action: Literal["REVIEW", "REJECT"]


def rules_version(rules: Sequence[Rule]) -> str:
    """Changes with every change of any rule."""
    content = sorted((r.code, r.version, r.action, json.dumps(dict(r.parameters), sort_keys=True)) for r in rules)
    return hashlib.sha256(json.dumps(content).encode()).hexdigest()[:12]


def combine(rules: Decision, score: float, review: float, reject: float) -> Decision:
    """A model can make a decision stricter than the rules, and never milder (Blueprint 6.10)."""
    if rules == "REJECT" or score >= reject:
        return "REJECT"
    return "REVIEW" if rules == "REVIEW" or score >= review else "APPROVE"


def evaluate(features: Features, rules: Sequence[Rule]) -> tuple[Decision, list[str]]:
    fired = [rule for rule in rules if RULES[rule.code](features, rule.parameters)]
    actions = {rule.action for rule in fired}
    decision: Decision = "REJECT" if "REJECT" in actions else "REVIEW" if actions else "APPROVE"
    return decision, sorted(rule.code for rule in fired)
