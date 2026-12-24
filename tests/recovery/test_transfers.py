"""Transfers while APIs, workers, relays and the database are killed. Run with scripts/e2e.sh recovery."""

import asyncio
import random
import uuid
from collections import Counter

import httpx
import pytest
from e2e.client import (
    GATEWAY,
    administrator,
    customer,
    database,
    employee,
    finished,
    funded_account,
    kill_rounds,
    many_transfers_allowed,
    ready_for_kills,
    reset_limits,
    transfer,
)
from invariants import check_ledger, check_transactions

pytestmark = pytest.mark.recovery


async def test_money_moves_once_while_everything_is_killed() -> None:
    with many_transfers_allowed():
        await transfers_and_kills()


async def transfers_and_kills() -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=10) as http:
        admin = await administrator(http)
        operator = await employee(http, admin, "FINANCE")
        people = [await customer(http, admin) for _ in range(4)]
        accounts = [await funded_account(person, operator, "300.00") for person in people]
        # Without the Risk Service, only a transfer to a known recipient goes on without a person (FR-08.6). With all
        # recipients known, nothing has a reason to wait, so every transfer that does not finish is a defect
        for source in range(4):
            for target in range(4):
                if source != target:
                    body = transfer(accounts[source], accounts[target], "1.00")
                    answer = await people[source].post(
                        "/api/v1/transactions", body, **{"Idempotency-Key": uuid.uuid4().hex}
                    )
                    assert answer.status_code == 202, answer.text
                    end = await finished(people[source], answer.json()["id"])
                    assert end["status"] == "COMPLETED", end
        ready_for_kills()

        async def send(number: int) -> tuple[int, str]:
            """Repeats with the same key until there is an answer, as a client must."""
            source = number % 4
            target = random.choice([i for i in range(4) if i != source])
            body, key = transfer(accounts[source], accounts[target], "3.00"), {"Idempotency-Key": uuid.uuid4().hex}
            while True:
                try:
                    response = await people[source].post("/api/v1/transactions", body, **key)
                except httpx.TransportError:
                    await asyncio.sleep(0.5)
                    continue
                if response.status_code == 202:
                    return source, response.json()["id"]
                assert response.status_code in {429, 503}, response.text
                await asyncio.sleep(1)

        sent: list[asyncio.Task[tuple[int, str]]] = []
        during = [0] * 8  # transfers sent in each of the 8 rounds of kills
        async with asyncio.timeout(400):
            while (killed := kill_rounds()) < 8 or len(sent) < 100:
                sent.append(asyncio.create_task(send(len(sent))))
                during[min(killed, 7)] += 1
                await asyncio.sleep(0.5)
        assert all(during), f"a round of kills met no transfers: {during}"
        accepted = await asyncio.gather(*sent)
        assert len({transaction for _, transaction in accepted}) == len(sent)

        async def outcome(source: int, transaction: str) -> tuple[str, str | None]:
            end = await finished(people[source], transaction, 120)
            return end["status"], end["reason_code"]

        ends = Counter([await outcome(*one) for one in accepted])
        # Nothing may fail for a technical reason
        assert set(ends) <= {("COMPLETED", None), ("REJECTED", "INSUFFICIENT_FUNDS")}, ends
        balances = [
            float((await p.get(f"/api/v1/accounts/{a}/balance")).json()["posted"])
            for p, a in zip(people, accounts, strict=True)
        ]
        assert sum(balances) == 1200
    violations = []
    for _ in range(40):  # compensation can still be running
        violations = check_ledger(database("ledger")) + check_transactions(database("ledger"), database("transaction"))
        if not violations:
            break
        await asyncio.sleep(1)
    assert violations == []
