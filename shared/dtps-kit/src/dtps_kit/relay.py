"""Outbox relay: sends stored events to Kafka in order, one active relay per database (Blueprint 6.7)."""

import asyncio
import json
import logging
from collections.abc import Mapping
from functools import partial
from typing import Protocol

from confluent_kafka import KafkaError, KafkaException, Producer
from prometheus_client import Counter, Gauge
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from dtps_kit.db import Database

log = logging.getLogger(__name__)
PUBLISHED = Counter("outbox_published_total", "Events sent to Kafka")
OLDEST = Gauge("outbox_oldest_seconds", "Age of the oldest event that has not been sent")
LOCK = 0x64747073  # "dtps": the same number in every database, because locks are per database


type Outgoing = tuple[str, str, bytes, Mapping[str, str]]  # topic, key, value, headers


class Sender(Protocol):
    async def send(self, messages: list[Outgoing]) -> list[Exception | None]:
        """Send all messages in order. Return one result for each: None when acknowledged."""


class PermanentSendError(Exception):
    """The broker will never accept this message."""


class KafkaSender:
    def __init__(self, servers: str) -> None:
        self._producer = Producer({
            "bootstrap.servers": servers,
            "acks": "all",
            "enable.idempotence": True,
            "delivery.timeout.ms": 15000,
            "linger.ms": 5,
        })  # fmt: skip

    async def send(self, messages: list[Outgoing]) -> list[Exception | None]:
        return await asyncio.to_thread(self._send, messages)

    def _send(self, messages: list[Outgoing]) -> list[Exception | None]:
        results: list[Exception | None] = [TimeoutError("not acknowledged")] * len(messages)

        def record(index: int, error: KafkaError | None) -> None:
            if error is None:
                results[index] = None
            elif error.code() in {KafkaError.MSG_SIZE_TOO_LARGE, KafkaError.INVALID_RECORD}:
                results[index] = PermanentSendError(error.str())
            else:
                results[index] = KafkaException(error)

        def acknowledge(index: int, error: KafkaError | None, _: object) -> None:
            record(index, error)

        for index, (topic, key, value, headers) in enumerate(messages):
            try:
                self._producer.produce(
                    topic, value, key, headers=dict(headers), on_delivery=partial(acknowledge, index)
                )
            except KafkaException as error:
                record(index, error.args[0])
        self._producer.flush(20)
        return results


async def relay_batch(connection: AsyncConnection, sender: Sender, limit: int = 500) -> int:
    """Send one batch. Returns how many rows were handled. The caller holds the relay lock."""
    rows = (
        await connection.execute(
            text("""SELECT id, topic, partition_key, payload, headers, extract(epoch FROM now() - created_at) AS age
                      FROM outbox_events WHERE published_at IS NULL AND parked_at IS NULL
                     ORDER BY id LIMIT :limit"""),
            {"limit": limit},
        )
    ).all()
    await connection.commit()  # no database transaction stays open while waiting for Kafka
    OLDEST.set(float(rows[0].age) if rows else 0)
    if not rows:
        return 0
    results = await sender.send([(r.topic, r.partition_key, json.dumps(r.payload).encode(), r.headers) for r in rows])
    done: list[int] = []
    parked: list[tuple[int, str]] = []
    blocked: set[tuple[str, str]] = set()
    for row, error in zip(rows, results, strict=True):
        key = (row.topic, row.partition_key)
        if key in blocked:
            continue  # an earlier event of this aggregate is still waiting: send both again, in order
        if error is None:
            done.append(row.id)
        elif isinstance(error, PermanentSendError):
            parked.append((row.id, type(error).__name__))
        else:
            blocked.add(key)
    await connection.execute(
        text("UPDATE outbox_events SET published_at = now(), attempts = attempts + 1 WHERE id = ANY(:ids)"),
        {"ids": done},
    )
    for identifier, reason in parked:
        log.error("event parked", extra={"error_type": reason})
        await connection.execute(
            text("UPDATE outbox_events SET parked_at = now(), last_error = :reason WHERE id = :id"),
            {"id": identifier, "reason": reason},
        )
    await connection.commit()
    PUBLISHED.inc(len(done))
    return len(done) + len(parked)


async def run_relay(database: Database, sender: Sender, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            async with database.engine.connect() as connection:
                locked = await connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK})
                await connection.commit()
                if not locked:
                    await asyncio.sleep(1)
                    continue
                log.info("relay is active")
                try:
                    while not stop.is_set():
                        if await relay_batch(connection, sender) == 0:
                            await asyncio.sleep(0.05)
                finally:
                    # Close the session for real, so that a pooled connection cannot keep the lock
                    await connection.invalidate()
        except Exception:
            log.exception("relay failed, trying again")
            await asyncio.sleep(1)
