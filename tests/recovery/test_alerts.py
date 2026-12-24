"""Each fault raises its alert, the alert arrives as an email, and it ends with the fault (Blueprint 15.5).

Run with scripts/e2e.sh recovery test_alerts.py. The conditions of all alerts are tested in alerts_test.yaml. This
test proves the way from a real fault through Prometheus and Alertmanager to a person.
"""

import asyncio
import json
import uuid

import httpx
import psycopg
import pytest
from confluent_kafka import Producer
from e2e.client import (
    GATEWAY,
    administrator,
    customer,
    database,
    employee,
    finished,
    funded_account,
    kill_rounds,
    mails,
    ready_for_kills,
    reset_limits,
    transfer,
    until,
)

pytestmark = pytest.mark.recovery
OPERATORS = "operators@dtps.local"


async def firing() -> set[str]:
    async with httpx.AsyncClient(base_url="http://prometheus:9090") as prometheus:
        found = (await prometheus.get("/api/v1/alerts")).json()["data"]["alerts"]
    return {a["labels"]["alertname"] for a in found if a["state"] == "firing"}


async def all_fire(names: set[str], seconds: float) -> None:
    seen: set[str] = set()

    async def check() -> bool | None:
        seen.update(await firing())
        return names <= seen or None

    try:
        await until(check, seconds)
    except TimeoutError:
        raise AssertionError(f"no alert for {names - seen}, only {seen}") from None


async def told(status: str, names: set[str], seconds: float) -> None:
    missing = set(names)

    async def check() -> bool | None:
        for name in list(missing):
            if await mails(OPERATORS, f"[{status}] {name}"):
                missing.discard(name)
        return not missing or None

    try:
        await until(check, seconds)
    except TimeoutError:
        raise AssertionError(f"no email [{status}] for {missing}") from None


async def test_faults_raise_alerts_that_reach_a_person() -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        admin = await administrator(http)
        ana, ben = await customer(http, admin), await customer(http, admin)
        finance = await employee(http, admin, "FINANCE")
        a, b = await funded_account(ana, finance, "500.00"), await funded_account(ben, finance, "0.00")

        # Without the Risk Service, only a payment to a known recipient passes without a review (FR-08.6)
        sent_before = await ana.post(
            "/api/v1/transactions", transfer(a, b, "1.00"), **{"Idempotency-Key": uuid.uuid4().hex}
        )
        assert (await finished(ana, sent_before.json()["id"]))["status"] == "COMPLETED"

        # An event that nobody can use, and one cent too much on an account
        event = {"event_id": f"evt_{uuid.uuid4().hex}", "event_type": "user.verified", "version": 99}
        producer = Producer({"bootstrap.servers": "kafka:9092"})
        producer.produce("dtps.identity.events.v1", json.dumps(event).encode(), b"test")
        assert await asyncio.to_thread(producer.flush, 20) == 0

        def add(cents: str) -> None:
            with psycopg.connect(database("ledger"), autocommit=True) as connection:
                changed = connection.execute(
                    "UPDATE balance_projections SET posted = posted + %s::numeric WHERE ledger_account_id = %s",
                    (cents, uuid.UUID(hex=a.removeprefix("acc_"))),
                )
                assert changed.rowcount == 1

        add("0.01")
        assert (await finance.post("/api/v1/admin/reconciliation/run")).status_code == 202
        first = {"LedgerInvariantBroken", "DlqNotEmpty"}
        await all_fire(first, 90)
        await told("FIRING", first, 60)
        add("-0.01")

        async def discrepancies() -> list[dict[str, object]]:
            return (await finance.get("/api/v1/admin/reconciliation/discrepancies", status="OPEN")).json()["items"]  # type: ignore[no-any-return]

        for found in await discrepancies():
            path = f"/api/v1/admin/reconciliation/discrepancies/{found['id']}"
            headers = finance.headers | {"If-Match": f'"{found["version"]}"'}
            answer = await http.patch(path, json={"status": "RESOLVED", "note": "Made by a test"}, headers=headers)
            assert answer.status_code == 200, answer.text
        assert (await finance.post("/api/v1/admin/reconciliation/run")).status_code == 202

        # Now the Risk Service, the ledger and Kafka are gone, and customers go on sending
        ready_for_kills()
        await until(lambda: rounds(1), 60)
        sent: list[str] = []
        stop = asyncio.Event()

        async def customers() -> None:
            while not stop.is_set():
                answer = await ana.post(
                    "/api/v1/transactions", transfer(a, b, "1.00"), **{"Idempotency-Key": uuid.uuid4().hex}
                )
                assert answer.status_code == 202, answer.text
                sent.append(str(answer.json()["id"]))
                await asyncio.sleep(12)

        second = {"ServiceDown", "RiskFallbackActive", "SagaStuck", "OutboxBacklog"}
        async with asyncio.TaskGroup() as group:
            group.create_task(customers())
            try:
                await all_fire(second, 420)
                await told("FIRING", second, 60)
            finally:
                stop.set()
        await until(lambda: rounds(2), 300)

        # Everything is back: no transfer is lost, and all alerts end
        assert len(sent) >= 10
        statuses: dict[str, int] = {}

        async def all_completed() -> bool | None:
            # From the database, because hundreds of questions to the API would rightly be refused
            with psycopg.connect(database("transaction"), autocommit=True) as connection:
                rows = connection.execute(
                    "SELECT status, count(*) FROM transactions WHERE id = ANY(%s) GROUP BY status",
                    ([uuid.UUID(hex=i.removeprefix("txn_")) for i in sent],),
                ).fetchall()
            statuses.clear()
            statuses.update(rows)
            return statuses == {"COMPLETED": len(sent)} or None

        try:
            await until(all_completed, 180)
        except TimeoutError:
            raise AssertionError(f"{len(sent)} were accepted, and now they are {statuses}") from None
        await told("RESOLVED", first | second, 900)


async def rounds(count: int) -> bool | None:
    return kill_rounds() >= count or None
