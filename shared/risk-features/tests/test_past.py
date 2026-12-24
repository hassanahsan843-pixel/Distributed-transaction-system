"""The stream forgets what is too old, and never knows what comes later."""

import math
from dataclasses import replace

import pytest
from risk_features import FEATURES, Stream, Transfer, vector

HOUR = 3600 * 10**6
START = 1_700_000_000 * 10**6


def named(numbers: list[float]) -> dict[str, float]:
    return dict(zip(FEATURES, numbers, strict=True))


def test_an_account_without_a_past() -> None:
    found = named(vector(10_000, START, Stream().past(START, "a", "b")))
    assert found["amount_log"] == math.log1p(100)
    assert found["tx_count_1h"] == found["new_recipient"] == found["hour_rarity"] == 1
    assert found["account_age_days"] == found["pass_through_ratio"] == 0
    assert all(math.isfinite(v) for v in found.values())


def test_windows_end_exactly() -> None:
    stream = Stream()
    stream.add(Transfer(START, "a", "b", 500, True))
    assert stream.past(START + HOUR - 1, "a", "b").sent_1h == 1
    later = stream.past(START + HOUR, "a", "b")
    assert (later.sent_1h, later.sent_24h, later.known_recipient) == (0, 1, True)


def test_transfers_of_one_moment_do_not_know_each_other() -> None:
    stream = Stream()
    stream.add(Transfer(START, "a", "b", 500, True))
    assert stream.past(START, "a", "b").sent_1h == 0
    assert stream.past(START + 1, "a", "b").sent_1h == 1


def test_a_refused_transfer_counts_as_an_attempt_and_not_as_money() -> None:
    stream = Stream()
    stream.add(Transfer(START, "a", "b", 500, False))
    past = stream.past(START + 1, "a", "b")
    assert (past.sent_1h, past.refused_1h, past.value_1h, past.paid_year, past.known_recipient) == (1, 1, 0, 0, False)
    assert stream.past(START + 1, "b", "a").received_1h == 0


def test_time_must_not_go_back() -> None:
    stream = Stream()
    stream.add(Transfer(START, "a", "b", 1, True))
    with pytest.raises(ValueError, match="order of time"):
        stream.add(Transfer(START - 1, "a", "b", 1, True))


def test_deviation_uses_exact_sums() -> None:
    quiet = Stream().past(START, "a", "b")
    past = replace(quiet, paid_30d=2, paid_value_30d=4000, paid_squares_30d=1000**2 + 3000**2)
    assert named(vector(5000, START, past))["amount_deviation"] == (50 - 20) / 10
