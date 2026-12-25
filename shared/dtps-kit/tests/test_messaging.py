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
from confluent_kafka import Consumer, Message, Producer
from confluent_kafka.admin import AdminClient, NewTopic  # type: ignore[attr-defined]
from dtps_kit import consumer as consumer_module
from dtps_kit.consumer import Envelope, EventConsumer, PermanentError, Subscription, headers_of, is_outage, process
from dtps_kit.db import BACKGROUND, PATIENCE, Database
from dtps_kit.events import Event, InvalidEvent, publish
from dtps_kit.ids import encode, new_id
from dtps_kit.relay import (
    PARKED,
    PENDING,
    KafkaSender,
    Outgoing,
    PermanentSendError,
    clean,
    measure,
    relay_batch,
    run_relay,
)
from psycopg import sql
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as NoFreeConnection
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


async def test_background_work_waits_for_a_connection_and_a_person_does_not(database: Database) -> None:
    """In a cluster on a slow machine, 834 workflows stopped because others had all connections for 2 seconds."""

    async def work(_: int) -> None:
        async with database.transaction() as connection:
            await connection.execute(text("SELECT pg_sleep(1)"))

    # Four rounds of a second for the five connections of the pool
    waited = await asyncio.gather(*map(work, range(20)), return_exceptions=True)
    assert any(isinstance(result, NoFreeConnection) for result in waited)
    token = PATIENCE.set(BACKGROUND)
    try:
        await asyncio.gather(*map(work, range(20)))
    finally:
        PATIENCE.reset(token)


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
    assert await KafkaSender({"bootstrap.servers": KAFKA}).send([(topic, "k", m, {}) for m in messages]) == [
        None
    ] * len(messages)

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
    consumer = EventConsumer(
        {"bootstrap.servers": KAFKA},
        group,
        Subscription([topic], {"ledger.account_opened": handler}, replayable=False),
        database,
    )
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


@pytest.mark.parametrize("together", [1, 100])
async def test_events_stored_together_have_the_same_effect(
    database: Database, monkeypatch: pytest.MonkeyPatch, together: int
) -> None:
    """Among many events are duplicates, one that is no event, one that always fails and three that fail at first."""
    group, topic = f"check-{uuid.uuid4().hex[:8]}", f"check-{uuid.uuid4().hex[:8]}"
    admin = AdminClient({"bootstrap.servers": KAFKA})
    topics = [NewTopic(topic, 1, 1), NewTopic(f"{group}.retry.v1", 3, 1), NewTopic(f"{group}.dlq.v1", 1, 1)]
    created = admin.create_topics(topics, request_timeout=30)
    await asyncio.to_thread(lambda: [future.result(40) for future in created.values()])
    monkeypatch.setattr(consumer_module, "ATTEMPTS", 1)
    monkeypatch.setattr(consumer_module, "RETRY_DELAYS", (3, 3, 3))
    events = [event(new_id(), version=n + 1) for n in range(1500)]
    hopeless = events[700].aggregate_version
    late = {events[n].aggregate_version for n in (710, 711, 712)}
    seen: dict[int, int] = {}

    async def handler(connection: AsyncConnection, envelope: Envelope) -> None:
        version = envelope["aggregate_version"]
        seen[version] = seen.get(version, 0) + 1
        if version == hopeless or (version in late and seen[version] < 3):
            raise RuntimeError
        await connection.execute(text("INSERT INTO effects (note) VALUES (:note)"), {"note": str(version)})

    raw = [json.dumps(e.envelope()).encode() for e in events]
    raw[300:300] = [b"poison", raw[299], raw[5]]
    await KafkaSender({"bootstrap.servers": KAFKA}).send([(topic, "k", r, {}) for r in raw])
    stop, begun = asyncio.Event(), asyncio.get_running_loop().time()
    subscription = Subscription([topic], {"ledger.account_opened": handler}, patient=False, together=together)
    consumer = EventConsumer({"bootstrap.servers": KAFKA}, group, subscription, database)
    running = asyncio.create_task(consumer.run(stop))
    try:
        async with asyncio.timeout(60):
            while await count(database, "SELECT count(*) FROM effects") < 1496:
                await asyncio.sleep(0.1)
            print(f"together {together}: {asyncio.get_running_loop().time() - begun:.1f} s")
            while await count(database, "SELECT count(*) FROM effects") < 1499:
                await asyncio.sleep(0.2)
            await asyncio.sleep(1)
    finally:
        stop.set()
        await running
    async with database.transaction() as connection:
        notes = [int(row.note) for row in await connection.execute(text("SELECT note FROM effects ORDER BY id"))]
    assert sorted(notes) == [e.aggregate_version for e in events if e.aggregate_version != hopeless]
    in_time = [n for n in notes if n not in late]
    assert in_time == sorted(in_time), "events of one partition keep their order"
    assert notes[-3:] == sorted(late), "delayed events keep their order too"


async def test_a_long_queue_does_not_fill_the_memory(database: Database) -> None:
    """A process with three consumers that had fallen behind was ended by the kernel. Each may keep 64 MB by default."""
    group, topic = f"check-{uuid.uuid4().hex[:8]}", f"check-{uuid.uuid4().hex[:8]}"
    admin = AdminClient({"bootstrap.servers": KAFKA})
    await asyncio.to_thread(admin.create_topics([NewTopic(topic, 1, 1)], request_timeout=30)[topic].result, 40)
    producer = Producer({"bootstrap.servers": KAFKA, "queue.buffering.max.kbytes": 8192})
    for number in range(1200):
        producer.produce(topic, os.urandom(100_000))
        if number % 50 == 49:
            await asyncio.to_thread(producer.flush, 60)

    def used() -> int:
        return int(re.findall(r"VmRSS:\s+(\d+)", Path("/proc/self/status").read_text())[0]) // 1024

    async def slow(connection: AsyncConnection, envelope: Envelope) -> None: ...

    class Slow(EventConsumer):
        async def _handle(self, message: Message, stop: asyncio.Event) -> bool:
            await asyncio.sleep(0.5)
            return True

    stop, before = asyncio.Event(), used()
    subscription = Subscription([topic], {"ledger.account_opened": slow}, replayable=False)
    task = asyncio.create_task(Slow({"bootstrap.servers": KAFKA}, group, subscription, database).run(stop))
    most = 0
    for _ in range(40):
        await asyncio.sleep(0.25)
        most = max(most, used() - before)
    stop.set()
    await task
    print(f"the queue took {most} MB")
    assert most < 25


async def test_failing_event_waits_in_stages_and_then_becomes_a_dead_letter(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One event always fails and one fails for a while. Others are never held up by them."""
    group, topic = f"check-{uuid.uuid4().hex[:8]}", f"check-{uuid.uuid4().hex[:8]}"
    admin = AdminClient({"bootstrap.servers": KAFKA})
    topics = [NewTopic(topic, 1, 1), NewTopic(f"{group}.retry.v1", 3, 1), NewTopic(f"{group}.dlq.v1", 1, 1)]
    created = admin.create_topics(topics, request_timeout=30)
    await asyncio.to_thread(lambda: [future.result(40) for future in created.values()])
    monkeypatch.setattr(consumer_module, "ATTEMPTS", 1)
    monkeypatch.setattr(consumer_module, "RETRY_DELAYS", (1, 2, 3))
    hopeless, recovers, healthy = event(new_id()), event(new_id()), event(new_id())
    seen: list[str] = []

    async def handler(connection: AsyncConnection, envelope: Envelope) -> None:
        seen.append(envelope["event_id"])
        if envelope["event_id"] == encode("evt", hopeless.event_id) or (
            envelope["event_id"] == encode("evt", recovers.event_id) and seen.count(envelope["event_id"]) < 3
        ):
            raise RuntimeError("private content")
        await effect(connection, envelope)

    await KafkaSender({"bootstrap.servers": KAFKA}).send(
        [(topic, "k", json.dumps(e.envelope()).encode(), {}) for e in (hopeless, recovers, healthy)]
    )
    stop = asyncio.Event()
    subscription = Subscription([topic], {"ledger.account_opened": handler}, patient=False)
    running = asyncio.create_task(EventConsumer({"bootstrap.servers": KAFKA}, group, subscription, database).run(stop))
    reader = Consumer({"bootstrap.servers": KAFKA, "group.id": f"{group}-reader", "auto.offset.reset": "earliest"})
    reader.subscribe([f"{group}.dlq.v1"])
    async with asyncio.timeout(60):
        while (letter := await asyncio.to_thread(reader.poll, 1)) is None or letter.error():
            pass
    stop.set()
    await running
    reader.close()
    headers = headers_of(letter)
    assert (headers["original-topic"], headers["original-offset"], headers["attempts"]) == (topic, "0", "4")
    assert headers["error"] == "RuntimeError", "the text of an unexpected error can contain data"
    assert seen.count(encode("evt", hopeless.event_id)) == 4
    assert await count(database, "SELECT count(*) FROM effects") == 2
    assert seen[:3] == [encode("evt", e.event_id) for e in (hopeless, recovers, healthy)]


def test_only_errors_of_the_event_count_as_attempts() -> None:
    class Refused(Exception):
        def __init__(self, sqlstate: str | None) -> None:
            self.sqlstate = sqlstate

    def error(state: str | None) -> DBAPIError:
        return DBAPIError("", {}, Refused(state))

    assert all(is_outage(error(state)) for state in (None, "08006", "53300", "57P01", "40P01"))
    assert not any(is_outage(e) for e in (error("23505"), error("22003"), error("57014"), RuntimeError()))


async def test_old_events_are_removed_and_the_backlog_is_measured(database: Database) -> None:
    await store(database, *(event(new_id()) for _ in range(6)))
    async with database.transaction() as connection:
        for change in (
            "UPDATE outbox_events SET published_at = now() - interval '8 days' WHERE id <= 2",
            "UPDATE outbox_events SET published_at = now() - interval '6 days' WHERE id = 3",
            "UPDATE outbox_events SET parked_at = now() WHERE id = 4",
            """INSERT INTO inbox_events SELECT 'c', gen_random_uuid(), 't', now() - make_interval(days => 28 + n)
                 FROM generate_series(1, 5) AS n""",
        ):
            await connection.execute(text(change))
    assert await clean(database, batch=1) == 6
    await measure(database)
    assert (PENDING._value.get(), PARKED._value.get()) == (2, 1)
    assert await count(database, "SELECT count(*) FROM outbox_events") == 4
    assert await count(database, "SELECT count(*) FROM inbox_events") == 1
