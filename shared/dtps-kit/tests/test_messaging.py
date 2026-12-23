"""Outbox, relay and inbox against real PostgreSQL and Kafka."""

import asyncio
import json
import os
import re
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import psycopg
import pytest
from confluent_kafka import Consumer
from confluent_kafka.admin import AdminClient, NewTopic  # type: ignore[attr-defined]
from dtps_kit.consumer import Envelope, EventConsumer, PermanentError, process
from dtps_kit.db import Database
from dtps_kit.events import Event, InvalidEvent, publish
from dtps_kit.ids import encode, new_id
from dtps_kit.relay import KafkaSender, Outgoing, PermanentSendError, relay_batch, run_relay
from psycopg import sql
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

pytestmark = pytest.mark.docker
URL = os.environ.get("DTPS_TEST_POSTGRES_URL", "")
KAFKA = os.environ.get("DTPS_TEST_KAFKA", "kafka:9092")
BLUEPRINT = Path(__file__).resolve().parents[3] / "docs/implementation/TECHNICAL-BLUEPRINT.md"


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    name = f"kit_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    common = re.search(r"```sql\n-- db: all\n(.*?)```", BLUEPRINT.read_text("utf-8"), re.S)
    assert common
    base = URL.rsplit("/", 1)[0]
    with psycopg.connect(f"{base}/{name}") as connection:
        connection.execute(common[1].encode())
        connection.execute("CREATE TABLE effects (id bigint GENERATED ALWAYS AS IDENTITY, note text)")
    database = Database(f"{base}/{name}".replace("postgresql://", "postgresql+psycopg://"))
    yield database
    await database.close()
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def event(account: uuid.UUID, version: int = 1) -> Event:
    data = {"account_id": encode("acc", account), "currency": "USD"}
    return Event("ledger.account_opened", "ledger-service", "ledger_account", account, version, data, "acc")


async def store(database: Database, *events: Event) -> None:
    async with database.transaction() as connection:
        await publish(connection, *events)


async def count(database: Database, query: str) -> int:
    async with database.transaction() as connection:
        return int((await connection.execute(text(query))).scalar_one())


async def effect(connection: AsyncConnection, envelope: Envelope) -> None:
    await connection.execute(text("INSERT INTO effects (note) VALUES (:n)"), {"n": envelope["event_id"]})


class FakeSender:
    def __init__(self, fail: set[int], permanent: bool = False) -> None:
        self.sent: list[int] = []
        self._fail, self._permanent = fail, permanent

    async def send(self, messages: list[Outgoing]) -> list[Exception | None]:
        versions = [json.loads(value)["aggregate_version"] for _, _, value, _ in messages]
        self.sent += versions
        failure = PermanentSendError("too large") if self._permanent else TimeoutError()
        return [failure if v in self._fail else None for v in versions]


async def test_event_disappears_with_a_rolled_back_transaction(database: Database) -> None:
    with pytest.raises(RuntimeError, match="business"):  # noqa: PT012
        async with database.transaction() as connection:
            await publish(connection, event(new_id()))
            raise RuntimeError("business error")
    assert await count(database, "SELECT count(*) FROM outbox_events") == 0


async def test_failed_send_keeps_the_order_of_an_aggregate(database: Database) -> None:
    account, other = new_id(), new_id()
    await store(database, event(account, 1), event(account, 2), event(other, 9))
    async with database.engine.connect() as connection:
        await relay_batch(connection, FakeSender({1}))
        retry = FakeSender(set())
        await relay_batch(connection, retry)
    assert retry.sent == [1, 2]


async def test_impossible_event_is_parked_and_others_continue(database: Database) -> None:
    await store(database, event(new_id(), 1), event(new_id(), 2))
    async with database.engine.connect() as connection:
        await relay_batch(connection, FakeSender({1}, permanent=True))
        assert await relay_batch(connection, FakeSender(set())) == 0
    assert await count(database, "SELECT count(*) FROM outbox_events WHERE parked_at IS NOT NULL") == 1


async def test_only_one_relay_is_active(database: Database) -> None:
    account = new_id()
    await store(database, *(event(account, v) for v in range(1, 51)))
    sender, stop = FakeSender(set()), asyncio.Event()
    relays = [asyncio.create_task(run_relay(database, sender, stop)) for _ in range(3)]
    async with asyncio.timeout(20):
        while await count(database, "SELECT count(*) FROM outbox_events WHERE published_at IS NULL"):
            await asyncio.sleep(0.05)
    stop.set()
    await asyncio.gather(*relays)
    assert sender.sent == list(range(1, 51))


async def test_duplicates_have_one_effect_even_at_the_same_time(database: Database) -> None:
    raw = json.dumps(event(new_id()).envelope()).encode()
    handlers = {"ledger.account_opened": effect}
    results = await asyncio.gather(*(process(database, "test", handlers, raw) for _ in range(20)))
    assert sorted(results) == ["duplicate"] * 19 + ["processed"]
    assert await count(database, "SELECT count(*) FROM effects") == 1


async def test_failed_handler_leaves_no_trace_and_can_be_repeated(database: Database) -> None:
    raw = json.dumps(event(new_id()).envelope()).encode()

    async def broken(connection: AsyncConnection, envelope: Envelope) -> None:
        await effect(connection, envelope)
        raise RuntimeError("crash after the effect")

    with pytest.raises(RuntimeError):
        await process(database, "test", {"ledger.account_opened": broken}, raw)
    assert await count(database, "SELECT count(*) FROM effects") == 0
    assert await process(database, "test", {"ledger.account_opened": effect}, raw) == "processed"


async def test_garbage_is_a_permanent_error(database: Database) -> None:
    for raw in (b"", b"not json", b"[]", b"{}"):
        with pytest.raises(InvalidEvent):
            await process(database, "test", {}, raw)


async def test_full_path_through_kafka_with_poison_and_duplicates(database: Database) -> None:
    group, topic = f"check-{uuid.uuid4().hex[:8]}", f"check-{uuid.uuid4().hex[:8]}"
    admin = AdminClient({"bootstrap.servers": KAFKA})
    created = admin.create_topics([NewTopic(topic, 1, 1), NewTopic(f"{group}.dlq.v1", 1, 1)], request_timeout=30)
    await asyncio.to_thread(lambda: [future.result(40) for future in created.values()])

    good = [json.dumps(event(new_id(), v).envelope()).encode() for v in range(1, 6)]
    refused = json.dumps(event(new_id(), 99).envelope()).encode()
    messages = [good[0], b"poison", *good[1:], refused, *good]  # every good event is delivered twice
    assert await KafkaSender(KAFKA).send([(topic, "k", m, {}) for m in messages]) == [None] * len(messages)

    attempts: list[int] = []

    async def handler(connection: AsyncConnection, envelope: Envelope) -> None:
        version = envelope["aggregate_version"]
        attempts.append(version)
        if version == 99:
            raise PermanentError("impossible")
        if version == 3 and attempts.count(3) == 1:
            raise RuntimeError("temporary")
        await effect(connection, envelope)

    stop = asyncio.Event()
    consumer = EventConsumer(KAFKA, group, [topic], database, {"ledger.account_opened": handler})
    task = asyncio.create_task(consumer.run(stop))
    reader = Consumer({"bootstrap.servers": KAFKA, "group.id": f"{group}-r", "auto.offset.reset": "earliest"})
    try:
        async with asyncio.timeout(60):
            while await count(database, "SELECT count(*) FROM effects") < 5:
                await asyncio.sleep(0.1)
        reader.subscribe([f"{group}.dlq.v1"])
        dead: list[object] = []
        async with asyncio.timeout(60):
            while len(dead) < 2:
                message = await asyncio.to_thread(reader.poll, 1)
                if message is not None and not message.error():
                    dead.append(message.value())
    finally:
        stop.set()
        await task
        reader.close()
    assert dead == [b"poison", refused]
    assert attempts == [1, 2, 3, 3, 4, 5, 99]
    assert await count(database, "SELECT count(*) FROM effects") == 5
