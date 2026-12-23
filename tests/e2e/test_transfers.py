"""Money through the gateway: UC-03, UC-04, UC-05, UC-07 and UC-11."""

import asyncio
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from e2e.client import (
    GATEWAY,
    Person,
    administrator,
    customer,
    employee,
    finished,
    funded_account,
    reset_limits,
    transfer,
)

pytestmark = pytest.mark.e2e


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as client:
        yield client


def key() -> dict[str, str]:
    return {"Idempotency-Key": uuid.uuid4().hex}


async def test_transfer_repeat_refusal_and_reversal(http: httpx.AsyncClient) -> None:
    admin = await administrator(http)
    ana, ben = await customer(http, admin), await customer(http, admin)
    maker, checker = await employee(http, admin, "FINANCE"), await employee(http, admin, "FINANCE")
    auditor = await employee(http, admin, "AUDITOR")
    a, b = await funded_account(ana, maker, "100.00"), await funded_account(ben, maker, "0.00")

    async def balance(person: Person, account: str) -> str:
        return str((await person.get(f"/api/v1/accounts/{account}/balance")).json()["available"])

    # UC-03 and UC-04
    same = key()
    answers = await asyncio.gather(
        *(ana.post("/api/v1/transactions", transfer(a, b, "25.50"), **same) for _ in range(10))
    )
    assert {(r.status_code, r.json()["id"]) for r in answers} == {(202, answers[0].json()["id"])}
    done = await finished(ana, answers[0].json()["id"])
    assert done["status"] == "COMPLETED"
    assert (await balance(ana, a), await balance(ben, b)) == ("74.50", "25.50")
    assert (await ben.post("/api/v1/transactions", transfer(a, b, "1.00"), **key())).status_code == 404

    # UC-05
    refused = await ana.post("/api/v1/transactions", transfer(a, b, "74.51"), **key())
    refused_end = await finished(ana, refused.json()["id"])
    assert (refused_end["status"], refused_end["reason_code"]) == ("REJECTED", "INSUFFICIENT_FUNDS")

    # The ledger shows one balanced journal to an auditor
    journal = (await auditor.get(f"/api/v1/ledger/journals/{done['journal_id']}")).json()
    assert [(e["side"], e["amount"]) for e in journal["entries"]] == [("DEBIT", "25.50"), ("CREDIT", "25.50")]
    assert (await ana.get(f"/api/v1/ledger/journals/{done['journal_id']}")).status_code == 403

    # UC-07
    path = f"/api/v1/transactions/{done['id']}/reverse"
    request = await maker.post(path, {"reason": "Sent to the wrong person"}, **key())
    approve = f"/api/v1/transaction-approvals/{request.json()['id']}/approve"
    assert (await maker.post(approve, {"reason": "My own"})).status_code == 403
    approved = await checker.post(approve, {"reason": "Confirmed by phone"})
    assert (await finished(maker, approved.json()["transaction_id"]))["status"] == "COMPLETED"
    assert (await ana.get(f"/api/v1/transactions/{done['id']}")).json()["status"] == "REVERSED"
    assert (await balance(ana, a), await balance(ben, b)) == ("100.00", "0.00")

    # UC-11
    mine = (await ana.get("/api/v1/transactions", account_id=a, type="TRANSFER")).json()["items"]
    assert [t["status"] for t in mine] == ["REJECTED", "REVERSED"]
    assert (await auditor.get("/api/v1/ledger/trial-balance")).json()["totals"][0]["balanced"]
