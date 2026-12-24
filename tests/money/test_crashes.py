"""Crashes, lost messages and slow workers. Money moves once, whatever happens."""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from bank import CHECKER, Bank, opened
from transaction_service import saga

pytestmark = pytest.mark.docker


@pytest.fixture
async def bank() -> AsyncIterator[Bank]:
    async with opened() as started:
        yield started


CRASHES = [
    "saga.after_start",
    "saga.before_save_validate",
    "saga.after_validate",
    "saga.before_save_risk",
    "saga.after_risk",
    "saga.before_save_reserve",
    "saga.after_reserve",
    "saga.before_post",
    "saga.after_ledger_post",
    "saga.after_post",
    "saga.before_save_compensate",
    "saga.after_compensate",
]


class ProcessDied(BaseException):
    """Not an `Exception`, so no handler of the service can catch it."""


@pytest.mark.parametrize("point", CRASHES)
async def test_crash_at_every_point(bank: Bank, monkeypatch: pytest.MonkeyPatch, point: str) -> None:
    """FS-01, FS-02 and the crash matrix. The workflow stops at the point as if the process had died there."""
    crashed: list[str] = []

    def crash(name: str) -> None:
        if name == point and not crashed:
            crashed.append(name)
            raise ProcessDied

    a, b = await bank.account("100.00"), await bank.account()
    ok, refused = await bank.transfer(a, b, "60.00"), await bank.transfer(b, a, "1000.00")
    monkeypatch.setattr(saga, "failpoint", crash)
    if point == "saga.after_validate":  # a step of its own only after the first check had no answer
        first = iter([True] * 6)
        bank.network.fault = lambda _: "lose_answer" if next(first, False) else None
    await until_crashed(bank, crashed)
    assert crashed == [point]
    await bank.lose_leases()
    await bank.settle()
    assert await bank.outcome(ok) == ("COMPLETED", None)
    assert await bank.outcome(refused) == ("REJECTED", "INSUFFICIENT_FUNDS")
    assert (await bank.balance(a), await bank.balance(b)) == ("40.00", "60.00")


async def until_crashed(bank: Bank, crashed: list[str]) -> None:
    async with bank.working():
        for _ in range(500):
            if crashed:
                break
            await asyncio.sleep(0.02)


@pytest.mark.parametrize("point", ["saga.after_post", "saga.after_finalise"])
async def test_crash_at_the_end_of_a_reversal(bank: Bank, monkeypatch: pytest.MonkeyPatch, point: str) -> None:
    """A reversal also changes its original, so its posting and its completion are saved one after the other."""
    crashed: list[str] = []

    def crash(name: str) -> None:
        if name == point and not crashed:
            crashed.append(name)
            raise ProcessDied

    a, b = await bank.account("100.00"), await bank.account()
    original = await bank.transfer(a, b, "60.00")
    await bank.settle()
    request = await bank.finance(f"transactions/{original}/reverse", {"reason": "Sent by mistake"})
    path = f"transaction-approvals/{request.json()['id']}/approve"
    reversal = (await bank.finance(path, {"reason": "Correct"}, CHECKER)).json()["transaction_id"]
    monkeypatch.setattr(saga, "failpoint", crash)
    await until_crashed(bank, crashed)
    assert crashed == [point]
    await bank.lose_leases()
    await bank.settle()
    assert await bank.outcome(reversal) == ("COMPLETED", None)
    assert (await bank.outcome(original))[0] == "REVERSED"
    assert (await bank.balance(a), await bank.balance(b)) == ("100.00", "0.00")


async def test_two_workers_with_one_workflow(bank: Bank) -> None:
    """CC-12: the first worker is slow, loses its lease and continues beside the second."""
    a, b = await bank.account("100.00"), await bank.account()
    transaction = await bank.transfer(a, b, "10.00")
    first = await bank.worker().claim(1)
    await bank.lose_leases()
    second = await bank.worker().claim(1)
    orchestrator, stop = bank.transactions.resources.extra["orchestrator"], asyncio.Event()
    await asyncio.gather(orchestrator.run(first[0], stop), orchestrator.run(second[0], stop))
    assert await bank.outcome(transaction) == ("COMPLETED", None)
    assert await bank.balance(b) == "10.00"


async def test_unreliable_network(bank: Bank) -> None:
    """Half of the calls lose their request or their answer. A timeout is never taken as a failure (BR-18)."""
    a, b = await bank.account("100.00"), await bank.account()
    counter = iter(range(10**6))
    faults = [None, "lose_answer", None, "lose_request", "lose_answer", None]
    # Without an answer about risk, a first transfer to somebody rightly waits for a person (FR-08.6, test_reviews.py)
    bank.network.fault = lambda request: None if request.url.host == "risk" else faults[next(counter) % len(faults)]
    breaker_off(bank)
    sent = await asyncio.gather(*(bank.transfer(a, b, "7.00") for _ in range(16)))
    await bank.settle(workers=2)
    assert Counter([await bank.outcome(t) for t in sent]) == {
        ("COMPLETED", None): 14,
        ("REJECTED", "INSUFFICIENT_FUNDS"): 2,
    }
    assert await bank.balance(b) == "98.00"


def breaker_off(bank: Bank) -> None:
    clients = bank.transactions.resources.extra["orchestrator"]._clients
    for client in (clients._account, clients._ledger):
        client._breaker._minimum = 10**9


async def test_gives_up_before_posting_but_never_after(bank: Bank) -> None:
    a, b = await bank.account("100.00"), await bank.account()
    held_unknown, posting = await bank.transfer(a, b, "10.00"), await bank.transfer(a, b, "20.00")
    breaker_off(bank)

    def fault(request: httpx.Request) -> str | None:
        if request.url.path == "/internal/v1/holds" and held_unknown.encode() in request.content:
            return "lose_answer"
        return "lose_answer" if request.url.path == "/internal/v1/journals" else None

    bank.network.fault = fault
    async with bank.working():
        await asyncio.sleep(3)
    old = datetime.now(UTC) - timedelta(minutes=11)
    await bank.transactions.change("UPDATE transactions SET created_at = :old, version = version + 1", old=old)
    await bank.lose_leases()
    async with bank.working():
        await bank.transactions.change("UPDATE saga_instances SET next_attempt_at = now()")
        await asyncio.sleep(3)
    assert await bank.outcome(held_unknown) == ("FAILED", "DEPENDENCY_UNAVAILABLE")
    assert (await bank.outcome(posting))[0] == "PROCESSING", "the ledger may have posted, so nobody may guess"
    bank.network.fault = lambda _: None
    await bank.settle()
    assert await bank.outcome(posting) == ("COMPLETED", None)
    assert (await bank.balance(a), await bank.balance(b)) == ("80.00", "20.00")
