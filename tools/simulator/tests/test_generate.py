"""The invented bank obeys the rules of a real one, and the same seed gives the same bytes."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq
import pytest
from generate import PROFILES, SCENARIOS, SHARES, Parameters, live, write

SMALL = Parameters(users=1500, accounts=3000, days=90)


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, Any]]:
    out = tmp_path_factory.mktemp("data")
    return out, write(SMALL, out)


def columns(folder: Path, name: str) -> dict[str, list[Any]]:
    return pq.read_table(folder / f"{name}.parquet").to_pydict()  # type: ignore[no-untyped-call, no-any-return]


def test_same_seed_same_bytes(made: tuple[Path, dict[str, Any]], tmp_path: Path) -> None:
    folder, first = made
    second = write(SMALL, tmp_path)
    assert second == first == json.loads((folder / "manifest.json").read_text("utf-8"))
    for name in first["files"]:
        assert (tmp_path / name).read_bytes() == (folder / name).read_bytes()
    other = write(replace(SMALL, seed=43), tmp_path)
    assert all(other["files"][n]["sha256"] != first["files"][n]["sha256"] for n in first["files"])


def test_money_is_never_invented(made: tuple[Path, dict[str, Any]]) -> None:
    """Replays the finished files: no balance below zero, and each refusal for lack of money is justified."""
    data = columns(made[0], "transactions")
    assert data["created_at"] == sorted(data["created_at"])
    balance: dict[str, Any] = {}
    outside = 0
    for source, target, amount, status, reason in zip(
        data["source_account_id"],
        data["destination_account_id"],
        data["amount"],
        data["status"],
        data["reason_code"],
        strict=True,
    ):
        assert amount > 0
        assert source != target
        if status == "COMPLETED":
            assert reason is None
            balance[target] = balance.get(target, 0) + amount
            if source is None:
                outside += amount
            else:
                balance[source] = balance.get(source, 0) - amount
                assert balance[source] >= 0
        elif status == "REJECTED":
            assert reason == "INSUFFICIENT_FUNDS"
            assert balance.get(source, 0) < amount
    assert sum(balance.values()) == outside


def test_nothing_happens_before_an_account_exists(made: tuple[Path, dict[str, Any]]) -> None:
    accounts, data = columns(made[0], "accounts"), columns(made[0], "transactions")
    opened = dict(zip(accounts["account_id"], accounts["opened_at"], strict=True))
    early = [
        i
        for i, at in enumerate(data["created_at"])
        for side in ("source_account_id", "destination_account_id")
        if data[side][i] is not None and opened[data[side][i]] > at
    ]
    assert early == []
    assert len(set(data["transaction_id"])) == len(data["transaction_id"])


def test_people_and_fraud_are_as_described(made: tuple[Path, dict[str, Any]]) -> None:
    profiles = columns(made[0], "users")["profile"]
    for name, share in zip(PROFILES, SHARES, strict=True):
        assert profiles.count(name) / len(profiles) == pytest.approx(share, abs=0.04)
    labels, data = columns(made[0], "labels"), columns(made[0], "transactions")
    assert labels["transaction_id"] == data["transaction_id"]
    assert set(labels["scenario"]) == {None, *SCENARIOS}
    fraud = np.array(labels["is_fraud"])
    assert 0.007 < fraud.mean() < 0.013
    # No single simple rule finds the fraud: large amounts are mostly honest, and most fraud is not at the top
    amount = np.array([float(a) for a in data["amount"]])
    paid = np.array([s is not None for s in data["source_account_id"]])
    top = paid & (amount > np.quantile(amount[paid], 0.99))
    assert fraud[top].mean() < 0.5
    assert top[fraud].mean() < 0.5


def test_people_for_the_running_platform() -> None:
    first = live(SMALL)
    assert first == live(SMALL)
    people = first["people"]
    accounts = [int(a) for p in people for a in p["accounts"]]
    assert sorted(accounts) == list(range(SMALL.accounts))
    assert all(str(n) in p["accounts"] for n, p in enumerate(people)), "a person's first account has their number"
    # A deposit above 10,000.00 would wait for a second person
    assert all(0 < float(amount) <= 10_000 for p in people for amount in p["accounts"].values())
    assert all(n not in p["regulars"] for n, p in enumerate(people))
