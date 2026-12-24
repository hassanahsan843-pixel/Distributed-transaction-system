"""Exact sums about the past of an account, and the numbers that follow from them."""

import math
from dataclasses import dataclass
from typing import Final

HOUR: Final = 3600 * 10**6
DAY: Final = 24 * HOUR
YEAR: Final = 365 * DAY


@dataclass(frozen=True)
class Past:
    """What happened before one transfer. Money in cents, times in microseconds since 1970, both as whole numbers.

    Only transfers of the last 365 days count. "Paid" means completed, "refused" means that no money moved.
    """

    sent_1h: int  # number of outgoing transfers, whatever became of them
    sent_24h: int
    refused_1h: int
    value_1h: int  # outgoing and not refused
    value_24h: int
    paid_30d: int  # number of paid outgoing transfers, their sum, and the sum of their squares
    paid_value_30d: int
    paid_squares_30d: int
    paid_year: int
    paid_same_hour: int  # of those, in the same hour of the day (UTC)
    known_recipient: bool  # was there a paid transfer to this recipient?
    received_1h: int  # value that arrived
    senders_24h: int  # different accounts that paid the recipient
    last_activity: int | None
    opened: int | None


def vector(cents: int, at: int, past: Past) -> list[float]:
    """In the order of `FEATURES`. Unknown ages count as zero, as for an account that was opened just now."""
    amount = cents / 100
    count, total = past.paid_30d, past.paid_value_30d
    mean = total / count / 100 if count else 0.0
    # Whole numbers until the root, so the order in which the rows arrived does not matter
    spread = math.sqrt((count * past.paid_squares_30d - total * total) / (count * count)) / 100 if count else 0.0
    last = past.last_activity if past.last_activity is not None else past.opened
    angle = 2 * math.pi * (at % DAY) / DAY
    leaving = past.value_1h + cents
    return [
        math.log1p(amount),
        float(past.sent_1h + 1),
        float(past.sent_24h + 1),
        past.value_24h / 100 + amount,
        mean,
        (amount - mean) / max(spread, 1.0),
        0.0 if past.known_recipient else 1.0,
        float(past.refused_1h),
        max(at - past.opened, 0) / DAY if past.opened is not None else 0.0,
        min(max(at - last, 0) / DAY, 365.0) if last is not None else 0.0,
        math.sin(angle),
        math.cos(angle),
        1 - past.paid_same_hour / past.paid_year if past.paid_year else 1.0,
        min(leaving / past.received_1h, 5.0) if past.received_1h else 0.0,
        float(past.senders_24h),
    ]
