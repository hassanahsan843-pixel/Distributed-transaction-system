"""What events lead to, through the gateway: messages, history, audit and dead letters."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from confluent_kafka import Producer
from e2e.client import (
    GATEWAY,
    administrator,
    customer,
    employee,
    finished,
    funded_account,
    mails,
    reset_limits,
    transfer,
    until,
)

pytestmark = pytest.mark.e2e


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as client:
        yield client


async def test_transfer_reaches_messages_history_and_audit(http: httpx.AsyncClient) -> None:
    admin = await administrator(http)
    ana, ben = await customer(http, admin), await customer(http, admin)
    finance, auditor = await employee(http, admin, "FINANCE"), await employee(http, admin, "AUDITOR")
    a, b = await funded_account(ana, finance, "80.00"), await funded_account(ben, finance, "0.00")
    sent = await ana.post("/api/v1/transactions", transfer(a, b, "12.34"), **{"Idempotency-Key": uuid.uuid4().hex})
    transaction, correlation = sent.json()["id"], sent.headers["x-correlation-id"]
    assert (await finished(ana, transaction))["status"] == "COMPLETED"

    async def received() -> list[dict[str, Any]] | None:
        items = (await ben.get("/api/v1/notifications")).json()["items"]
        return [i for i in items if i["transaction_id"] == transaction] or None

    (message,) = await until(received, 40)
    assert message["text"] == "You have received 12.34 USD."
    (mail,) = await until(lambda: mails_or_none(ana.email, "Transfer completed"), 40)
    assert "12.34 USD" in mail["Text"]

    async def points() -> list[Any] | None:
        found = (await ana.get(f"/api/v1/accounts/{a}/balance-history")).json()
        return found["items"] if found.get("items") and found["items"][0]["posted"] == "67.66" else None

    assert [p["available"] for p in await until(points, 40)] == ["67.66", "67.66", "80.00"]

    async def recorded() -> set[str] | None:
        items = (await auditor.get("/api/v1/audit", correlation_id=correlation)).json()["items"]
        actions = {i["action"] for i in items}
        return actions if "transaction.completed" in actions else None

    assert {"transaction.created", "transaction.posted", "ledger.journal_posted"} <= await until(recorded, 40)
    assert (await ana.get("/api/v1/audit")).status_code == 403


async def mails_or_none(address: str, subject: str) -> list[dict[str, Any]] | None:
    return await mails(address, subject) or None


async def test_impossible_event_is_shown_and_can_be_replayed(http: httpx.AsyncClient) -> None:
    admin = await administrator(http)
    operator = await employee(http, admin, "OPERATOR")
    event = {"event_id": f"evt_{uuid.uuid4().hex}", "event_type": "user.verified", "version": 99}
    producer = Producer({"bootstrap.servers": "kafka:9092"})
    producer.produce("dtps.identity.events.v1", json.dumps(event).encode(), b"test")
    assert await asyncio.to_thread(producer.flush, 20) == 0

    async def letters(count: int) -> list[dict[str, Any]] | None:
        found = (await operator.get("/api/v1/ops/dlq", consumer="account-service")).json()["items"]
        mine = [i for i in found if i["event_id"] == event["event_id"]]
        return mine if len(mine) >= count else None

    (letter,) = await until(lambda: letters(1), 40)
    assert (letter["original_topic"], letter["replayable"]) == ("dtps.identity.events.v1", True)
    path = f"/api/v1/ops/dlq/{letter['id']}/replay"
    assert (await admin.post(path, {"reason": "Not my job"})).status_code == 403
    assert (await operator.post(path, {"reason": "Trying again"})).status_code == 202
    # Only the consumer that failed gets it again, and it still cannot use it
    again = await until(lambda: letters(2), 40)
    assert {i["status"] for i in again} == {"NEW", "REPLAYED"}
    assert all(i["original_topic"] in {"dtps.identity.events.v1", "account-service.retry.v1"} for i in again)
