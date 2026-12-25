"""Kafka and mail are away, consumers are killed, and no event is lost or counted twice (AC-07, FS-03, FS-04, FS-08)."""

import asyncio
import uuid

import httpx
import psycopg
import pytest
from e2e.client import (
    GATEWAY,
    SECRETS,
    administrator,
    analytics_agree,
    customer,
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

pytestmark = pytest.mark.recovery
# Events that have waited for more than 3 seconds. Normally it takes a fraction of a second
WAITING = """SELECT count(*) FROM outbox_events
              WHERE published_at IS NULL AND created_at < now() - interval '3 seconds'"""


def rows(service: str, statement: str, *values: object) -> list[tuple[object, ...]]:
    url = (SECRETS / f"{service}/dtps_database_url").read_text("utf-8").replace("+psycopg", "")
    with psycopg.connect(url) as connection:
        return connection.execute(statement.encode(), values).fetchall()


async def test_events_arrive_once_after_every_outage() -> None:
    with many_transfers_allowed():
        await outages()


async def outages() -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        admin = await administrator(http)
        finance = await employee(http, admin, "FINANCE")
        ana, ben = await customer(http, admin), await customer(http, admin)
        a, b = await funded_account(ana, finance, "500.00"), await funded_account(ben, finance, "0.00")
        ready_for_kills()
        # Sends until Kafka was away and is back, and the 4 rounds of killed consumers after it are over
        sent: list[str] = []
        outage = "before"
        async with asyncio.timeout(400):
            while outage != "over" or kill_rounds() < 5:
                key = {"Idempotency-Key": uuid.uuid4().hex}
                answer = await ana.post("/api/v1/transactions", transfer(a, b, "1.00"), **key)
                if answer.status_code == 429:
                    await reset_limits()
                    continue
                assert answer.status_code == 202, answer.text
                sent.append(answer.json()["id"])
                if len(sent) % 5 == 0:
                    # FS-03: money moves while its events wait in the outbox
                    assert (await finished(ana, sent[-1]))["status"] == "COMPLETED"
                    waiting = rows("transaction", WAITING)[0][0]
                    if outage == "before" and waiting:
                        outage = "now"
                    elif outage == "now" and not waiting:
                        outage = "over"
                await asyncio.sleep(0.4)
        count = len(sent)
        assert {(await finished(ana, t))["status"] for t in sent} == {"COMPLETED"}

        ids = [t.removeprefix("txn_") for t in sent]
        facts = (
            "SELECT transaction_id::text, status, version FROM fact_transactions WHERE transaction_id = ANY(%s::uuid[])"
        )
        truth = "SELECT id::text, status, version FROM transactions WHERE id = ANY(%s::uuid[])"
        mail = """SELECT data->>'transaction_id', template, status FROM notifications
                   WHERE channel = 'EMAIL' AND data->>'transaction_id' = ANY(%s)"""
        audit = "SELECT target_id FROM audit.audit_logs WHERE action = 'transaction.completed' AND target_id = ANY(%s)"

        async def complete() -> bool | None:
            same = sorted(rows("reporting", facts, ids)) == sorted(rows("transaction", truth, ids))
            told = rows("notification", mail, sent)
            done = len(told) == 2 * count and {r[2] for r in told} == {"SENT"}
            return True if same and done and len(rows("reporting", audit, sent)) == count else None

        await until(complete, 150)
        await until(analytics_agree, 60)  # FR-16, with everything that this test has repeated and delayed
        assert len(set(rows("notification", mail, sent))) == 2 * count, "two different messages for each transfer"
        changes = (
            "SELECT count(*), count(DISTINCT version), max(version) FROM balance_history WHERE account_id = %s::uuid"
        )
        changed = 1 + 2 * count

        async def history() -> bool | None:
            # Events of the ledger come through a topic of their own and may be later than those of the transactions
            points = rows("reporting", changes, a.removeprefix("acc_"))
            assert points[0][0] == points[0][1] <= changed, "nothing twice"
            return True if points == [(changed, changed, changed)] else None

        await until(history, 90)  # one deposit, then a hold and a posting each, without a gap
        assert rows(
            "reporting", "SELECT count(*) FROM dead_letters WHERE original_topic LIKE 'dtps.transaction%%'"
        ) == [(0,)]
