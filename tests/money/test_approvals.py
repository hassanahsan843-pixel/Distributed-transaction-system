"""Deposits, reversals and adjustments, which need a second person."""

import asyncio
import uuid
from collections import Counter
from collections.abc import AsyncIterator

import httpx
import pytest
from bank import CHECKER, Bank, opened
from dtps_kit.ids import decode
from support import signed_in

pytestmark = pytest.mark.docker


@pytest.fixture
async def bank() -> AsyncIterator[Bank]:
    async with opened() as started:
        yield started


async def test_deposits(bank: Bank) -> None:
    a = await bank.account()
    body = {"account_id": a, "amount": "10000.00", "currency": "USD", "external_reference": "bank-1", "reason": "Pay"}
    small = await bank.finance("deposits", body)
    assert (small.status_code, small.json()["kind"]) == (202, "TRANSACTION")
    again = await bank.finance("deposits", body)
    assert (again.status_code, again.json()["code"]) == (409, "DUPLICATE_REFERENCE")
    large = await bank.finance("deposits", body | {"amount": "10000.01", "external_reference": "bank-2"})
    assert (large.json()["kind"], large.json()["approval"]["status"]) == ("APPROVAL", "PENDING")
    path = f"transaction-approvals/{large.json()['approval']['id']}/approve"
    own = await bank.finance(path, {"reason": "Mine"})
    assert own.status_code == 403, "nobody approves an own request"
    approved = await bank.finance(path, {"reason": "Checked"}, CHECKER)
    assert (approved.status_code, approved.json()["status"]) == (200, "APPROVED")
    assert (await bank.finance(path, {"reason": "Again"}, CHECKER)).status_code == 409
    unknown = body | {"account_id": "acc_" + uuid.uuid4().hex, "external_reference": "bank-3"}
    assert (await bank.finance("deposits", unknown)).status_code == 404
    await bank.settle()
    assert await bank.outcome(approved.json()["transaction_id"]) == ("COMPLETED", None)
    assert await bank.balance(a) == "20000.01"


async def request_reversal(bank: Bank, transaction: str) -> httpx.Response:
    return await bank.finance(f"transactions/{transaction}/reverse", {"reason": "Sent by mistake"})


async def test_reversal_by_two_people(bank: Bank) -> None:
    """UC-07, CC-09"""
    a, b, c = await bank.account("100.00"), await bank.account(), await bank.account()
    transaction = await bank.transfer(a, b, "40.00")
    assert (await request_reversal(bank, transaction)).json()["code"] == "NOT_REVERSIBLE"
    await bank.settle()
    request = await request_reversal(bank, transaction)
    assert request.status_code == 202
    assert (await request_reversal(bank, transaction)).json()["code"] == "REVERSAL_PENDING"
    path = f"transaction-approvals/{request.json()['id']}/approve"
    answers = await asyncio.gather(*(bank.finance(path, {"reason": "Correct"}, CHECKER) for _ in range(5)))
    assert Counter(r.status_code for r in answers) == {200: 1, 409: 4}
    assert (await request_reversal(bank, transaction)).json()["code"] == "ALREADY_REVERSED"
    await bank.settle()
    reversal = next(r.json()["transaction_id"] for r in answers if r.status_code == 200)
    assert await bank.outcome(reversal) == ("COMPLETED", None)
    original = await bank.show(transaction)
    assert (original["status"], original["reversal_transaction_id"]) == ("REVERSED", reversal)
    assert (await bank.balance(a), await bank.balance(b)) == ("100.00", "0.00")
    assert (await request_reversal(bank, reversal)).json()["code"] == "NOT_REVERSIBLE"

    # The recipient has already spent the money, so the reversal is refused and can be tried again later
    spent = await bank.transfer(a, b, "50.00")
    await bank.settle()
    await bank.transfer(b, c, "50.00")
    await bank.settle()
    for expected in (("REJECTED", "INSUFFICIENT_FUNDS"), ("COMPLETED", None)):
        request = await request_reversal(bank, spent)
        path = f"transaction-approvals/{request.json()['id']}/approve"
        approved = await bank.finance(path, {"reason": "Correct"}, CHECKER)
        await bank.settle()
        assert await bank.outcome(approved.json()["transaction_id"]) == expected
        await bank.fund(b, "50.00")
    assert (await bank.outcome(spent))[0] == "REVERSED"

    late = await bank.transfer(a, b, "1.00")
    await bank.settle()
    month_ago = (
        "UPDATE transactions SET completed_at = now() - interval '31 days', version = version + 1 WHERE id = :id"
    )
    await bank.transactions.change(month_ago, id=decode("txn", late))
    assert (await request_reversal(bank, late)).json()["code"] == "REVERSAL_WINDOW_CLOSED"


async def test_adjustments_in_both_directions(bank: Bank) -> None:
    a = await bank.account("10.00")
    for direction, amount, balance in (("CREDIT_CUSTOMER", "5.00", "15.00"), ("DEBIT_CUSTOMER", "7.00", "8.00")):
        body = {"account_id": a, "direction": direction, "amount": amount, "currency": "USD", "reason": "Fee error"}
        request = (await bank.finance("adjustments", body)).json()
        await bank.finance(f"transaction-approvals/{request['id']}/approve", {"reason": "Right"}, CHECKER)
        await bank.settle()
        assert await bank.balance(a) == balance
    request = (await bank.finance("adjustments", body)).json()
    rejected = await bank.finance(f"transaction-approvals/{request['id']}/reject", {"reason": "Wrong"}, CHECKER)
    assert (rejected.json()["status"], rejected.json()["transaction_id"]) == ("REJECTED", None)
    params = {"status": "REJECTED"}
    listed = await bank.http.get("/api/v1/transaction-approvals", params=params, headers=signed_in("FINANCE"))
    assert [r["id"] for r in listed.json()["items"]] == [request["id"]]
