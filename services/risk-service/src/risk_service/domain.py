"""Rules about suspicious transfers (Blueprint 6.10). No framework and no database.

The same features, rules and parameters always give the same decision (FR-08).
"""

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any, Final, Literal

type Decision = Literal["APPROVE", "REVIEW", "REJECT"]
type Parameters = Mapping[str, Any]

FEATURE_VERSION: Final = "1"
REVIEW_LIFE: Final = timedelta(hours=24)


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


def evaluate(features: Features, rules: Sequence[Rule]) -> tuple[Decision, list[str]]:
    fired = [rule for rule in rules if RULES[rule.code](features, rule.parameters)]
    actions = {rule.action for rule in fired}
    decision: Decision = "REJECT" if "REJECT" in actions else "REVIEW" if actions else "APPROVE"
    return decision, sorted(rule.code for rule in fired)
