"""Kafka consumer that applies the database effect of each event at most once (Blueprint 6.8)."""

import asyncio
import json
import logging
import random
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from uuid import UUID

from confluent_kafka import Consumer, KafkaException, Message, Producer
from prometheus_client import Counter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from dtps_kit.context import set_correlation_id
from dtps_kit.db import Database
from dtps_kit.events import InvalidEvent, event_uuid, validate
from dtps_kit.tracing import continued

log = logging.getLogger(__name__)
DUPLICATES = Counter("inbox_duplicates_total", "Events ignored because they were already processed", ["consumer"])
PROCESSED = Counter("events_processed_total", "Events processed", ["consumer", "event_type"])
DEAD = Counter("dlq_messages_total", "Events that could not be processed", ["consumer"])

type Envelope = Mapping[str, Any]
type Handler = Callable[[AsyncConnection, Envelope], Awaitable[None]]


def trace_headers(message: Message) -> dict[str, str]:
    headers = message.headers() or []
    pairs = headers.items() if isinstance(headers, dict) else headers
    return {k: v.decode("latin-1") for k, v in pairs if isinstance(v, bytes)}


class PermanentError(Exception):
    """A handler raises this when repeating the event cannot help."""


async def process(database: Database, consumer: str, handlers: Mapping[str, Handler], raw: bytes) -> str:
    """Handle one message in one database transaction: `processed`, `duplicate` or `ignored`."""
    try:
        envelope = json.loads(raw)
        event_type = envelope["event_type"]
    except (ValueError, KeyError, TypeError) as error:
        raise InvalidEvent("not an event") from error
    handler = handlers.get(event_type)
    if handler is None:
        return "ignored"
    validate(envelope)
    set_correlation_id(UUID(envelope["correlation_id"]))

    async def work(connection: AsyncConnection) -> str:
        first = await connection.scalar(
            text("""INSERT INTO inbox_events (consumer, event_id, event_type)
                    VALUES (:consumer, :event_id, :event_type) ON CONFLICT DO NOTHING RETURNING 1"""),
            {"consumer": consumer, "event_id": event_uuid(envelope), "event_type": event_type},
        )
        if not first:
            return "duplicate"
        await handler(connection, envelope)
        return "processed"

    result = await database.run(work)
    (DUPLICATES.labels(consumer) if result == "duplicate" else PROCESSED.labels(consumer, event_type)).inc()
    return result


class EventConsumer:
    """Processes in order and retries in place. Only permanent errors go to the dead-letter topic."""

    def __init__(
        self, servers: str, name: str, topics: list[str], database: Database, handlers: Mapping[str, Handler]
    ) -> None:
        self._name, self._topics, self._database, self._handlers = name, topics, database, handlers
        self._consumer = Consumer({
            "bootstrap.servers": servers,
            "group.id": name,
            "enable.auto.commit": False,
            "auto.offset.reset": "earliest",
            "partition.assignment.strategy": "cooperative-sticky",
            # After a crash, the partitions move to another process within ten seconds
            "session.timeout.ms": 10000,
            "heartbeat.interval.ms": 3000,
            # Longer than the longest wait between attempts, so a retry does not lose the partition
            "max.poll.interval.ms": 300000,
        })  # fmt: skip
        self._producer = Producer({"bootstrap.servers": servers, "acks": "all", "enable.idempotence": True})

    async def run(self, stop: asyncio.Event) -> None:
        self._consumer.subscribe(self._topics)
        try:
            while not stop.is_set():
                message = await asyncio.to_thread(self._consumer.poll, 0.5)
                if message is None:
                    continue
                failure = message.error()
                if failure:
                    log.warning("kafka reported an error", extra={"error_type": failure.name()})
                    continue
                if await self._handle(message, stop):
                    await self._commit(message)
        finally:
            await asyncio.to_thread(self._consumer.close)

    async def _commit(self, message: Message) -> None:
        try:
            await asyncio.to_thread(lambda: self._consumer.commit(message=message, asynchronous=False))
        except KafkaException:
            # Safe: the event is delivered again and the inbox recognises it
            log.warning("offset was not committed", extra={"consumer": self._name})

    async def _handle(self, message: Message, stop: asyncio.Event) -> bool:
        attempt = 0
        raw = message.value() or b""
        while not stop.is_set():
            attempt += 1
            try:
                with continued(f"consume {message.topic()}", trace_headers(message)):
                    await process(self._database, self._name, self._handlers, raw if isinstance(raw, bytes) else b"")
                return True
            except (InvalidEvent, PermanentError) as error:
                await asyncio.to_thread(self._dead_letter, message, error, attempt)
                return True
            except Exception:
                log.exception("event failed, trying again", extra={"consumer": self._name, "attempt": attempt})
                delay = min(60, 2 ** min(attempt, 6)) * random.uniform(0.5, 1)  # noqa: S311
                try:
                    await asyncio.wait_for(stop.wait(), delay)
                except TimeoutError:
                    continue
        return False

    def _dead_letter(self, message: Message, error: Exception, attempt: int) -> None:
        headers = {
            "original-topic": message.topic(),
            "original-partition": message.partition(),
            "original-offset": message.offset(),
            "error": f"{type(error).__name__}: {error}",
            "attempts": attempt,
        }
        failures: list[object] = []
        self._producer.produce(
            f"{self._name}.dlq.v1",
            message.value(),
            message.key(),
            headers={k: str(v) for k, v in headers.items()},
            on_delivery=lambda failure, _: failures.append(failure) if failure else None,
        )
        # The offset must not move until the dead-letter topic has the event
        if self._producer.flush(20) or failures:
            raise RuntimeError("dead-letter topic did not accept the event")
        DEAD.labels(self._name).inc()
        log.error("event moved to dead letters", extra={"consumer": self._name, "error_type": type(error).__name__})
