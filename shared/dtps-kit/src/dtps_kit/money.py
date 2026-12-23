"""Exact money. Floats are refused, and nothing is ever rounded silently (BR-06, BR-10)."""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Self

EXPONENTS = {"USD": 2}
_FORMAT = re.compile(r"-?(0|[1-9][0-9]{0,15})(\.[0-9]{1,4})?")
_LIMIT = Decimal(10) ** 16


class MoneyError(ValueError):
    """The value is not a valid amount of money."""


@dataclass(frozen=True, slots=True)
class Money:
    amount: Decimal
    currency: str

    def __post_init__(self) -> None:
        if not isinstance(self.amount, Decimal):
            raise MoneyError("amount must be a Decimal")
        if self.currency not in EXPONENTS:
            raise MoneyError(f"unsupported currency {self.currency!r}")
        if not self.amount.is_finite() or abs(self.amount) >= _LIMIT:
            raise MoneyError("amount is out of range")
        exact = self.amount.quantize(Decimal(1).scaleb(-EXPONENTS[self.currency]))
        if exact != self.amount:
            raise MoneyError(f"too many decimal places for {self.currency}")
        object.__setattr__(self, "amount", exact + 0)  # adding 0 turns -0.00 into 0.00

    @classmethod
    def parse(cls, text: str, currency: str) -> Self:
        if not isinstance(text, str) or not _FORMAT.fullmatch(text):
            raise MoneyError("amount must be a plain decimal string")
        return cls(Decimal(text), currency)

    def _same(self, other: Money) -> None:
        if self.currency != other.currency:
            raise MoneyError(f"cannot combine {self.currency} and {other.currency}")

    def __add__(self, other: Money) -> Money:
        self._same(other)
        return Money(self.amount + other.amount, self.currency)

    def __sub__(self, other: Money) -> Money:
        self._same(other)
        return Money(self.amount - other.amount, self.currency)

    def __lt__(self, other: Money) -> bool:
        self._same(other)
        return self.amount < other.amount

    def __le__(self, other: Money) -> bool:
        self._same(other)
        return self.amount <= other.amount

    @property
    def is_positive(self) -> bool:
        return self.amount > 0

    def __str__(self) -> str:
        return f"{self.amount:f}"
