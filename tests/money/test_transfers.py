"""Transfers from acceptance to the ledger. After every test all invariants of money hold."""

import asyncio
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from typing import Any

import httpx
import psycopg
import pytest
from bank import FINANCE, Bank, opened
from dtps_kit.ids import decode
from support import plain_url
from transaction_service.domain import TRANSITIONS

pytestmark = pytest.mark.docker


@pytest.fixture
async def bank() -> AsyncIterator[Bank]:
    async with opened() as started:
        yield started


async def test_transfer_from_request_to_completion(bank: Bank) -> None:
    """UC-03, AC-02"""
    a, b = await bank.account("100.00"), await bank.account()
    response = await bank.send(a, b, "30.10")
    body = response.json()
    assert (response.status_code, body["status"], body["amount"]) == (202, "PENDING", "30.10")
    assert response.headers["location"] == f"/api/v1/transactions/{body['id']}"
    await bank.settle()
    assert (await bank.balance(a), await bank.balance(b)) == ("69.90", "30.10")

    seen = await bank.show(body["id"], bank.owner(a))
    assert [h["status"] for h in seen["status_history"]] == [
        "PENDING", "VALIDATING", "RISK_CHECK", "PROCESSING", "POSTED", "COMPLETED",
    ]  # fmt: skip
    assert "risk" not in seen
    assert (await bank.show(body["id"]))["risk"] == {"mode": "RULES_ONLY", "decision": "APPROVE", "score": None}
    events = [e for e in await bank.transactions.events() if e["aggregate_id"] == body["id"]]
    assert [e["event_type"].split(".")[1] for e in events] == ["created", "posted", "completed"]
    assert len({e["correlation_id"] for e in events}) == 1


async def test_who_sees_a_transfer(bank: Bank) -> None:
    a, b, other = await bank.account("10.00"), await bank.account(), await bank.account()
    done, refused = await bank.transfer(a, b, "4.00"), await bank.transfer(a, b, "40.00")
    await bank.settle()

    async def listed(headers: dict[str, str], **filters: Any) -> list[str]:
        response = await bank.http.get("/api/v1/transactions", params=filters, headers=headers)
        assert response.status_code == 200, response.text
        return [t["id"] for t in response.json()["items"]]

    async def status(transaction: str, headers: dict[str, str]) -> int:
        return (await bank.http.get(f"/api/v1/transactions/{transaction}", headers=headers)).status_code

    assert [await status(t, bank.owner(a)) for t in (done, refused)] == [200, 200]
    assert [await status(t, bank.owner(b)) for t in (done, refused)] == [200, 404], "a refused attempt stays private"
    assert [await status(t, bank.owner(other)) for t in (done, refused)] == [404, 404]
    assert set(await listed(bank.owner(a), type="TRANSFER")) == {done, refused}
    assert await listed(bank.owner(b)) == [done]
    assert await listed(bank.owner(other)) == []
    assert await listed(FINANCE, account_id=b, status="REJECTED", min_amount="40.00", max_amount="40.00") == [refused]
    first = (await bank.http.get("/api/v1/transactions", params={"limit": 1}, headers=bank.owner(a))).json()
    assert await listed(bank.owner(a), limit=1, cursor=first["next_cursor"]) != [first["items"][0]["id"]]


async def test_definite_refusals(bank: Bank) -> None:
    """UC-05 and the reason codes of SRS 4.5"""
    a, b, unknown = await bank.account("100.00"), await bank.account(), "acc_" + uuid.uuid4().hex
    small = await bank.account("50.00", daily="20.00")
    suspended = await bank.account()
    statement = "UPDATE accounts SET status = 'SUSPENDED' WHERE id = :id"
    await bank.accounts.change(statement, id=decode("acc", suspended))
    cases = [
        (a, b, "100.01", "INSUFFICIENT_FUNDS"),
        (a, unknown, "1.00", "DESTINATION_UNAVAILABLE"),
        (a, suspended, "1.00", "DESTINATION_UNAVAILABLE"),
        (small, b, "20.01", "LIMIT_EXCEEDED"),
    ]
    sent = [(await bank.transfer(s, t, amount), reason) for s, t, amount, reason in cases]
    await bank.settle()
    for transaction, reason in sent:
        assert await bank.outcome(transaction) == ("REJECTED", reason)
    assert await bank.balance(a) == "100.00"

    async def code(source: str, target: str, amount: str, headers: dict[str, str] | None = None) -> tuple[int, str]:
        response = await bank.send(source, target, amount, headers=headers or bank.owner(a))
        return response.status_code, response.json()["code"]

    assert await code(b, a, "1.00") == (404, "NOT_FOUND"), "the account of someone else"
    assert await code(unknown, a, "1.00") == (404, "NOT_FOUND")
    assert await code("acc_00000000000070008000000000000001", a, "1.00") == (404, "NOT_FOUND"), "BR-22"
    assert await code(a, a, "1.00") == (422, "VALIDATION_ERROR")
    for amount in ("0", "-5.00", "1.001", "1e3", "NaN", "01.00"):
        assert await code(a, b, amount) == (422, "VALIDATION_ERROR")


async def test_account_that_is_not_known_yet(bank: Bank) -> None:
    """The event about a new account can arrive after its first transfer."""
    a, b = await bank.account("10.00"), await bank.account()
    await bank.transactions.change("UPDATE account_refs SET version = 1")
    async with bank.transactions.resources.db.transaction() as connection:
        with pytest.raises(Exception, match="permission denied"):
            await connection.exec_driver_sql("DELETE FROM account_refs")
    with psycopg.connect(plain_url(bank.transactions, "owner")) as owner:
        owner.execute("DELETE FROM account_refs")
    assert (await bank.send(b, a, "1.00", headers=bank.owner(a))).status_code == 404
    transaction = await bank.transfer(a, b, "10.00")
    await bank.settle()
    assert await bank.outcome(transaction) == ("COMPLETED", None)


async def test_one_key_has_one_effect(bank: Bank) -> None:
    """UC-04, AC-03, CC-03"""
    a, b, key = await bank.account("100.00"), await bank.account(), uuid.uuid4().hex
    at_once = asyncio.Semaphore(150)

    async def send() -> httpx.Response:
        async with at_once:
            # A busy service answers 503. Repeating with the same key is what a client then does
            while (answer := await bank.send(a, b, "10.00", key)).status_code == 503:
                await asyncio.sleep(0.2)
            return answer

    async with bank.working(2):
        answers = await asyncio.gather(*(send() for _ in range(1000)))
    assert Counter(r.status_code for r in answers) == {202: 1000}
    assert all(r.json() == answers[0].json() for r in answers)
    assert Counter(r.headers.get("idempotency-replayed") for r in answers) == {None: 1, "true": 999}
    await bank.settle()
    assert await bank.balance(b) == "10.00"
    same = await bank.send(a, b, "10.0", key)
    assert same.headers["idempotency-replayed"] == "true", "10.0 and 10.00 are the same amount"
    changed = await bank.send(a, b, "10.01", key)
    assert (changed.status_code, changed.json()["code"]) == (422, "IDEMPOTENCY_KEY_REUSED")
    assert (await bank.send(b, a, "1.00", key)).status_code == 202, "another user can have the same key"
    body = {"source_account_id": a, "destination_account_id": b, "amount": "1.00", "currency": "USD"}
    missing = await bank.http.post("/api/v1/transactions", json=body, headers=bank.owner(a))
    assert (missing.status_code, missing.json()["code"]) == (400, "IDEMPOTENCY_KEY_MISSING")


async def test_concurrent_transfers_never_overspend(bank: Bank) -> None:
    """CC-01, CC-02, AC-04"""
    a, b, c = await bank.account("100.00"), await bank.account(), await bank.account("1000.00")
    pair = await asyncio.gather(*(bank.transfer(a, b, "80.00") for _ in range(2)))
    many = await asyncio.gather(*(bank.transfer(c, b, "20.00") for _ in range(100)))
    await bank.settle(workers=3)
    assert Counter([await bank.outcome(t) for t in pair]) == {
        ("COMPLETED", None): 1,
        ("REJECTED", "INSUFFICIENT_FUNDS"): 1,
    }
    assert Counter([await bank.outcome(t) for t in many]) == {
        ("COMPLETED", None): 50,
        ("REJECTED", "INSUFFICIENT_FUNDS"): 50,
    }
    assert [await bank.balance(x) for x in (a, b, c)] == ["20.00", "1080.00", "0.00"]


async def test_daily_limit_holds_under_concurrency(bank: Bank) -> None:
    """CC-06, BR-11. Refused transfers give the limit back."""
    a, b = await bank.account("1000.00", daily="100.00"), await bank.account()
    poor = await bank.account("10.00", daily="100.00")
    sent = await asyncio.gather(*(bank.transfer(a, b, "10.00") for _ in range(20)))
    lost = await bank.transfer(poor, b, "95.00")
    await bank.settle(workers=3)
    assert Counter([await bank.outcome(t) for t in sent]) == {
        ("COMPLETED", None): 10,
        ("REJECTED", "LIMIT_EXCEEDED"): 10,
    }
    assert await bank.outcome(lost) == ("REJECTED", "INSUFFICIENT_FUNDS")
    again = await bank.transfer(poor, b, "10.00")
    await bank.settle()
    assert await bank.outcome(again) == ("COMPLETED", None)


async def test_opposite_transfers_and_one_popular_recipient(bank: Bank) -> None:
    """CC-04, CC-05"""
    a, b, shop = await bank.account("500.00"), await bank.account("500.00"), await bank.account()
    senders = [await bank.account("5.00") for _ in range(20)]
    sent = await asyncio.gather(
        *(bank.transfer(x, y, "2.00") for x, y in [(a, b), (b, a)] * 40),
        *(bank.transfer(s, shop, "1.00") for s in senders * 4),
    )
    await bank.settle(workers=3)
    assert Counter([await bank.outcome(t) for t in sent]) == {("COMPLETED", None): 160}
    assert [await bank.balance(x) for x in (a, b, shop)] == ["500.00", "500.00", "80.00"]


async def test_cancel_against_start(bank: Bank) -> None:
    """CC-07"""
    a, b = await bank.account("100.00"), await bank.account()
    waiting = await bank.transfer(a, b, "1.00")
    assert (await bank.show(waiting, bank.owner(a)))["can_cancel"]
    reason = {"reason": "Changed my mind"}
    path = "/api/v1/transactions/{}/cancel"
    assert (await bank.http.post(path.format(waiting), json=reason, headers=bank.owner(b))).status_code == 404
    first = await bank.http.post(path.format(waiting), json=reason, headers=bank.owner(a))
    assert (first.json()["status"], first.json()["reason_code"]) == ("CANCELLED", "CANCELLED_BY_CUSTOMER")
    assert (await bank.http.post(path.format(waiting), json=reason, headers=bank.owner(a))).status_code == 409

    results: Counter[tuple[int, str]] = Counter()
    async with bank.working():
        for _ in range(25):
            transaction = await bank.transfer(a, b, "1.00")
            answer = await bank.http.post(path.format(transaction), json=reason, headers=bank.owner(a))
            results[answer.status_code, transaction] += 1
    await bank.settle()
    for (code, transaction), _ in results.items():
        assert (await bank.outcome(transaction))[0] == ("CANCELLED" if code == 200 else "COMPLETED")


async def test_transaction_that_nobody_starts_expires(bank: Bank) -> None:
    a, b = await bank.account("10.00"), await bank.account()
    transaction = await bank.transfer(a, b, "1.00")
    cases = bank.transactions.resources.extra["transactions"]
    assert await cases.expire() == 0
    await bank.transactions.change("UPDATE transactions SET expires_at = now(), version = version + 1")
    assert await cases.expire() == 1
    await bank.settle()
    assert await bank.outcome(transaction) == ("EXPIRED", "NOT_STARTED_IN_TIME")


async def test_busy_system_refuses_new_transfers() -> None:
    async with opened(max_open_transactions=2) as bank:
        a, b = await bank.account("10.00"), await bank.account()
        cases = bank.transactions.resources.extra["transactions"]
        codes = []
        for _ in range(3):
            cases._counted = float("-inf")
            codes.append((await bank.send(a, b, "1.00")).status_code)
        assert codes == [202, 202, 503]


async def test_code_and_database_have_the_same_transitions(bank: Bank) -> None:
    rows = await bank.transactions.rows("SELECT from_status, to_status FROM transaction_transitions")
    assert {(r.from_status, r.to_status) for r in rows} == {
        (a, b) for a, targets in TRANSITIONS.items() for b in targets
    }
    a, b = await bank.account("5.00"), await bank.account()
    await bank.transfer(a, b, "1.00")
    with psycopg.connect(plain_url(bank.transactions, "app"), autocommit=True) as connection:
        for attack in (
            "UPDATE transactions SET status = 'COMPLETED', version = version + 1 WHERE status = 'PENDING'",
            "UPDATE transactions SET amount = 5, version = version + 1",
            "DELETE FROM transactions",
            "UPDATE transaction_status_history SET to_status = 'FAILED'",
            "DELETE FROM idempotency_keys",
        ):
            with pytest.raises(psycopg.Error):
                connection.execute(attack)
