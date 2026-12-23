from decimal import Decimal

import pytest
from dtps_kit.money import Money, MoneyError
from hypothesis import given
from hypothesis import strategies as st

cents = st.integers(min_value=-(10**17), max_value=10**17)


@pytest.mark.parametrize("text", ["100", "100.0", "100.00", "100.0000"])
def test_equal_amounts_have_one_form(text: str) -> None:
    assert str(Money.parse(text, "USD")) == "100.00"


@pytest.mark.parametrize(
    "text", ["", " 1", "1 ", "+1", "1e3", "01", ".5", "1.", "1,000", "NaN", "Infinity", "1.001", "٣", "1\n", "9" * 17]
)
def test_other_forms_are_refused(text: str) -> None:
    with pytest.raises(MoneyError):
        Money.parse(text, "USD")


@pytest.mark.parametrize("value", [1.5, 1, "1", None])
def test_only_decimal_is_accepted(value: object) -> None:
    with pytest.raises(MoneyError):
        Money(value, "USD")  # type: ignore[arg-type]


def test_unknown_currency_is_refused() -> None:
    with pytest.raises(MoneyError):
        Money.parse("1.00", "XXX")


def test_negative_zero_is_zero() -> None:
    assert str(Money.parse("-0.00", "USD")) == "0.00"


@given(cents, cents)
def test_addition_is_exact_and_reversible(a: int, b: int) -> None:
    left, right = Money(Decimal(a) / 100, "USD"), Money(Decimal(b) / 100, "USD")
    assert left + right - right == left
    assert Money.parse(str(left + right), "USD").amount * 100 == a + b
