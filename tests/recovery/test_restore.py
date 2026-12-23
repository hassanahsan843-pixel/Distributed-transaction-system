"""The database server is lost while people send money, and a backup replaces it (FS-10, NFR-REC-01, RB-06).

Run with scripts/e2e.sh recovery test_restore.py.
"""

import asyncio
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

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
    until,
)
from invariants import check_ledger, check_transactions

pytestmark = pytest.mark.recovery
RPO = 300


@dataclass
class Sent:
    source: int
    body: dict[str, str]
    key: str
    id: str
    at: float


async def test_restore_after_losing_the_server() -> None:
    with many_transfers_allowed():
        await lose_and_restore()


async def lose_and_restore() -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=10) as http:
        admin = await administrator(http)
        operator = await employee(http, admin, "FINANCE")
        people = [await customer(http, admin) for _ in range(2)]
        accounts = [await funded_account(p, operator, "500.00") for p in people]
        sent: list[Sent] = []

        async def send(source: int) -> bool:
            body, key = transfer(accounts[source], accounts[1 - source], "1.00"), uuid.uuid4().hex
            try:
                answer = await people[source].post("/api/v1/transactions", body, **{"Idempotency-Key": key})
            except httpx.TransportError:
                return False
            if answer.status_code == 202:
                sent.append(Sent(source, body, key, answer.json()["id"], time.time()))
            return answer.status_code == 202

        # Long enough for WAL to be archived because of time, not because a segment is full
        started = time.time()
        while time.time() - started < 100:
            await send(len(sent) % 2)
            await asyncio.sleep(0.4)
        ready_for_kills()
        lost_at = 0.0
        while not lost_at:  # until the server is gone
            before = time.time()
            if not await send(len(sent) % 2):
                lost_at = before
            await asyncio.sleep(0.2)
        async with asyncio.timeout(1800):
            while kill_rounds() < 1:
                await asyncio.sleep(1)

        async def again(person: int) -> bool | None:
            return True if (await people[person].login()).status_code == 200 else None

        for person in (0, 1):
            await until(lambda person=person: again(person), 60)  # type: ignore[misc]
        gone = [s for s in sent if (await people[s.source].get(f"/api/v1/transactions/{s.id}")).status_code == 404]
        assert len(gone) < len(sent), "nothing was restored"
        # Everything before the first lost request is there: one point in time, not some of this and some of that
        first = min((s.at for s in gone), default=lost_at)
        assert [s for s in sent if s.at > first + 2 and s not in gone] == []
        assert lost_at - first <= RPO
        Path("/tmp/result").write_text(  # noqa: ASYNC240, S108
            f"{len(sent)} transfers accepted, {len(gone)} of them lost, RPO {lost_at - first:.0f} s (limit {RPO} s)\n",
            "utf-8",
        )

        # Clients repeat with their original keys. What is known stays one transfer, what was lost happens once
        ends = []
        for one in sent:
            await reset_limits()
            answer = await people[one.source].post("/api/v1/transactions", one.body, **{"Idempotency-Key": one.key})
            assert answer.status_code == 202, answer.text
            assert (answer.json()["id"] == one.id) == (one not in gone)
            ends.append((one.source, answer.json()["id"]))
        assert {(await finished(people[s], t, 120))["status"] for s, t in ends} == {"COMPLETED"}
        balances = [
            (await p.get(f"/api/v1/accounts/{a}/balance")).json()["posted"]
            for p, a in zip(people, accounts, strict=True)
        ]
        one_way = sum(1 if s == 0 else -1 for s, _ in ends)
        assert balances == [f"{500 - one_way}.00", f"{500 + one_way}.00"]

        # Consumers go on as well: the read model reaches the balance of the ledger
        async def seen() -> bool | None:
            newest = (await people[0].get(f"/api/v1/accounts/{accounts[0]}/balance-history")).json()["items"][0]
            return True if newest["posted"] == balances[0] else None

        assert await until(seen, 90)
    ledger, transactions = database("ledger"), database("transaction")
    assert check_ledger(ledger) + check_transactions(ledger, transactions) == []
