"""Risk decisions, reviews by analysts, and what happens without the Risk Service (UC-06, FS-07, CC-07, CC-08)."""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from bank import Bank, opened
from dtps_kit.ids import decode
from support import signed_in

pytestmark = pytest.mark.docker
ANALYST, SECOND = signed_in("RISK"), signed_in("RISK")


@pytest.fixture
async def bank() -> AsyncIterator[Bank]:
    async with opened(risk=True) as started:
        yield started


async def cases(bank: Bank, **filters: Any) -> list[dict[str, Any]]:
    assert bank.risk
    await bank.deliver()
    return list((await bank.risk.http.get("/api/v1/risk/reviews", params=filters, headers=ANALYST)).json()["items"])


async def decide(bank: Bank, review: str, decision: str, by: dict[str, str] = ANALYST) -> httpx.Response:
    assert bank.risk
    body = {"decision": decision, "comment": "Looked at it"}
    return await bank.risk.http.post(f"/api/v1/risk/reviews/{review}/decision", json=body, headers=by)


async def waiting(bank: Bank, amount: str = "3000.00") -> tuple[str, str, str, str]:
    """A large transfer to a new recipient: source, destination, transaction and review."""
    a, b = await bank.account("5000.00"), await bank.account()
    transaction = await bank.transfer(a, b, amount)
    await bank.settle()
    assert await bank.outcome(transaction) == ("UNDER_REVIEW", None)
    review = next(c for c in await cases(bank, status="OPEN") if c["transaction_id"] == transaction)
    return a, b, transaction, review["id"]


async def held(bank: Bank, account: str) -> str:
    row = (await bank.ledger.http.get(f"/api/v1/accounts/{account}/balance", headers=ANALYST)).json()
    return str(row["held"])


async def test_approved_review_moves_the_money(bank: Bank) -> None:
    a, b, transaction, review = await waiting(bank)
    assert await held(bank, a) == "3000.00"
    assert bank.risk
    shown = (await bank.risk.http.get(f"/api/v1/risk/reviews/{review}", headers=ANALYST)).json()
    assert shown["assessment"]["reasons"] == ["NEW_ACCOUNT_LARGE", "NEW_RECIPIENT_LARGE"]
    assert (shown["transaction"]["amount"], shown["features"]["amount"]) == ("3000.00", "3000.00")
    owner = (await bank.http.get(f"/api/v1/transactions/{transaction}", headers=bank.owner(a))).json()
    assert "risk" not in owner, "customers must not learn how to avoid the rules"

    answers = await asyncio.gather(*(decide(bank, review, "APPROVE") for _ in range(4)))
    assert Counter(r.status_code for r in answers) == {200: 1, 409: 3}
    await bank.deliver()
    await bank.settle()
    assert await bank.outcome(transaction) == ("COMPLETED", None)
    assert (await bank.balance(a), await bank.balance(b)) == ("2000.00", "3000.00")
    assert (await bank.show(transaction))["risk"]["decision"] == "REVIEW"
    actions = [e["data"]["action"] for e in await bank.risk.events("audit.recorded")]
    assert actions == ["risk.approve"]
    # The recipient is known now, but the account is still new
    assert await cases(bank, status="OPEN") == []


async def test_rejected_review_gives_everything_back(bank: Bank) -> None:
    a, _, transaction, review = await waiting(bank)
    assert (await decide(bank, review, "ESCALATE")).json()["status"] == "ESCALATED"
    assert (await decide(bank, review, "ESCALATE", SECOND)).status_code == 409
    assert (await decide(bank, review, "REJECT")).status_code == 403, "another analyst must decide"
    assert (await decide(bank, review, "REJECT", SECOND)).json()["status"] == "REJECTED"
    await bank.deliver()
    await bank.settle()
    assert await bank.outcome(transaction) == ("REJECTED", "REVIEW_REJECTED")
    assert (await bank.balance(a), await held(bank, a)) == ("5000.00", "0.00")


async def test_cancelled_or_expired_review_closes(bank: Bank) -> None:
    a, _, cancelled, first = await waiting(bank)
    path = f"/api/v1/transactions/{cancelled}/cancel"
    assert (await bank.http.post(path, json={"reason": "Changed my mind"}, headers=bank.owner(a))).status_code == 200
    c, _, expired, second = await waiting(bank)
    await bank.transactions.change(
        "UPDATE transactions SET expires_at = now(), version = version + 1 WHERE id = :id", id=decode("txn", expired)
    )
    # The decision was made before the news of the end arrived, so it comes too late (F1)
    assert (await decide(bank, second, "APPROVE")).status_code == 200
    assert await bank.transactions.resources.extra["transactions"].expire() == 1
    await bank.deliver()
    await bank.settle()
    assert await bank.outcome(cancelled) == ("CANCELLED", "CANCELLED_BY_CUSTOMER")
    assert await bank.outcome(expired) == ("EXPIRED", "REVIEW_TIMEOUT")
    assert (await bank.balance(a), await bank.balance(c)) == ("5000.00", "5000.00")
    assert (await decide(bank, first, "APPROVE")).json()["code"] == "INVALID_STATUS"
    ignored = [
        e["data"] for e in await bank.transactions.events("audit.recorded")
        if e["data"]["action"] == "transaction.review_ignored"
    ]  # fmt: skip
    assert [(i["target_id"], i["reason"]) for i in ignored] == [(expired, "EXPIRED")]


async def test_approval_races_with_cancellation_and_expiry(bank: Bank) -> None:
    """CC-08: one of them wins, and the money agrees with the winner."""
    ends: Counter[str] = Counter()
    for _ in range(6):
        a, _, transaction, review = await waiting(bank)
        assert (await decide(bank, review, "APPROVE")).status_code == 200
        path = f"/api/v1/transactions/{transaction}/cancel"
        await asyncio.gather(
            bank.deliver(), bank.http.post(path, json={"reason": "Stop"}, headers=bank.owner(a)), bank.settle()
        )
        await bank.deliver()
        await bank.settle()
        status, _ = await bank.outcome(transaction)
        ends[status] += 1
        assert await bank.balance(a) == {"COMPLETED": "2000.00", "CANCELLED": "5000.00"}[status]
    assert ends.total() == 6


async def test_extreme_frequency_is_refused(bank: Bank) -> None:
    a, b = await bank.account("500.00"), await bank.account()
    assert bank.risk
    await bank.risk.change(
        """INSERT INTO risk_transactions SELECT gen_random_uuid(), 'TRANSFER', :a, :b, 1, 'COMPLETED', 1, now()
             FROM generate_series(1, 50)""",
        a=decode("acc", a),
        b=decode("acc", b),
    )
    transaction = await bank.transfer(a, b, "1.00")
    await bank.settle()
    assert await bank.outcome(transaction) == ("REJECTED", "RISK_REJECTED")


async def test_without_the_risk_service_only_the_policy_approves(bank: Bank) -> None:
    """FS-07, FR-08.6"""
    a, b, c = await bank.account("5000.00"), await bank.account(), await bank.account()
    first = await bank.transfer(a, b, "10.00")
    await bank.settle()
    assert await bank.outcome(first) == ("COMPLETED", None)

    def outage(request: httpx.Request) -> str | None:
        return "lose_request" if request.url.host == "risk" else None

    bank.network.fault = outage
    sent = []
    # Known and small, three times up to 300.00 a day; then over the day, too large, and a new recipient
    for target, amount in ((b, "100.00"), (b, "100.00"), (b, "100.00"), (b, "0.01"), (b, "100.01"), (c, "1.00")):
        sent.append(await bank.transfer(a, target, amount))
        await bank.settle()
    assert [(await bank.outcome(t))[0] for t in sent] == ["COMPLETED"] * 3 + ["UNDER_REVIEW"] * 3
    assert {(await bank.show(t))["risk"]["mode"] for t in sent} == {"FALLBACK"}

    # Afterwards the service finds what it has not seen, and analysts decide the rest
    bank.network.fault = lambda _: None
    assert len(await cases(bank, status="OPEN")) == 3
    assert bank.risk
    await bank.risk.change("UPDATE risk_transactions SET created_at = created_at - interval '2 minutes'")
    risk = bank.risk.resources.extra["risk"]
    assert (await risk.rescore(), await risk.rescore()) == (6, 0)
    kinds = Counter(e["data"]["kind"] for e in await bank.risk.events("risk.assessment_completed"))
    assert kinds == {"INLINE": 1, "RESCORE": 6}
    for review in await cases(bank, status="OPEN"):
        await decide(bank, review["id"], "REJECT")
    await bank.deliver()
    await bank.settle()
    assert await bank.balance(a) == "4690.00"


async def test_lost_answer_does_not_count_twice(bank: Bank) -> None:
    """The service stored its answer, the caller never saw it and used the policy."""
    a, b = await bank.account("50.00"), await bank.account()
    bank.network.fault = lambda request: "lose_answer" if request.url.host == "risk" else None
    transaction = await bank.transfer(a, b, "5.00")
    await bank.settle()
    assert await bank.outcome(transaction) == ("UNDER_REVIEW", None)
    bank.network.fault = lambda _: None
    (review,) = await cases(bank)
    await decide(bank, review["id"], "APPROVE")
    await bank.deliver()
    await bank.settle()
    assert await bank.outcome(transaction) == ("COMPLETED", None)
    assert bank.risk
    assert len(await bank.risk.events("risk.assessment_completed")) == 1
