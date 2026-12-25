"""Kafka consumer that applies the database effect of each event at most once (Blueprint 6.8)."""

import asyncio
import json
import logging
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from confluent_kafka import Consumer, KafkaException, Message, Producer, TopicPartition
from prometheus_client import Counter, Gauge
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncConnection

from dtps_kit.context import set_correlation_id
from dtps_kit.db import RETRYABLE, Database, sqlstate
from dtps_kit.events import InvalidEvent, event_uuid, timestamp, validate
from dtps_kit.tracing import continued

log = logging.getLogger(__name__)
DUPLICATES = Counter("inbox_duplicates_total", "Events ignored because they were already processed", ["consumer"])
PROCESSED = Counter("events_processed_total", "Events processed", ["consumer", "event_type"])
RETRIED = Counter("events_retried_later_total", "Events moved to the retry topic", ["consumer"])
LAG = Gauge("consumer_lag", "Events waiting for a consumer", ["consumer"])
DEAD = Counter("dlq_messages_total", "Events that could not be processed", ["consumer"])

type Envelope = Mapping[str, Any]
type Handler = Callable[[AsyncConnection, Envelope], Awaitable[None]]


def headers_of(message: Message) -> dict[str, str]:
    headers = message.headers() or []
    pairs = headers.items() if isinstance(headers, dict) else headers
    return {k: v.decode("latin-1") for k, v in pairs if isinstance(v, bytes)}


class PermanentError(Exception):
    """A handler raises this when repeating the event cannot help."""


def _read(handlers: Mapping[str, Handler], raw: bytes) -> tuple[Envelope, Handler] | None:
    """Nothing for an event that this consumer does not need."""
    try:
        envelope = json.loads(raw)
        handler = handlers.get(envelope["event_type"])
    except (ValueError, KeyError, TypeError) as error:
        raise InvalidEvent("not an event") from error
    if handler is None:
        return None
    validate(envelope)
    return envelope, handler


async def _apply(connection: AsyncConnection, consumer: str, envelope: Envelope, handler: Handler) -> str:
    set_correlation_id(UUID(envelope["correlation_id"]))
    first = await connection.scalar(
        text("""INSERT INTO inbox_events (consumer, event_id, event_type)
                VALUES (:consumer, :event_id, :event_type) ON CONFLICT DO NOTHING RETURNING 1"""),
        {"consumer": consumer, "event_id": event_uuid(envelope), "event_type": envelope["event_type"]},
    )
    if not first:
        return "duplicate"
    await handler(connection, envelope)
    return "processed"


def _count(consumer: str, envelope: Envelope, result: str) -> None:
    (DUPLICATES.labels(consumer) if result == "duplicate" else PROCESSED.labels(consumer, envelope["event_type"])).inc()


async def process(database: Database, consumer: str, handlers: Mapping[str, Handler], raw: bytes) -> str:
    """Handle one message in one database transaction: `processed`, `duplicate` or `ignored`."""
    found = _read(handlers, raw)
    if found is None:
        return "ignored"
    envelope, handler = found
    result = await database.run(lambda connection: _apply(connection, consumer, envelope, handler))
    _count(consumer, envelope, result)
    return result


async def process_together(
    database: Database, consumer: str, handlers: Mapping[str, Handler], messages: Sequence[Message]
) -> None:
    """Many messages in one database transaction: all of them take effect or none."""
    found = []
    for message in messages:
        raw = message.value()
        if one := _read(handlers, raw if isinstance(raw, bytes) else b""):
            found.append((message, *one))
    if not found:
        return

    async def work(connection: AsyncConnection) -> list[str]:
        results = []
        for message, envelope, handler in found:
            with continued(f"consume {message.topic()}", headers_of(message)):
                results.append(await _apply(connection, consumer, envelope, handler))
        return results

    for (_, envelope, _), result in zip(found, await database.run(work), strict=True):
        _count(consumer, envelope, result)


type RawHandler = Callable[[Database, str, Message], Awaitable[None]]


@dataclass(frozen=True)
class Subscription:
    """What one consumer group reads and how it treats errors (Blueprint 5.5)."""

    topics: list[str]
    handlers: Mapping[str, Handler] = field(default_factory=dict)
    # Name of the consumer group and in the inbox. Empty means the name of the service
    name: str = ""
    # A patient consumer repeats an event in place without limit. Others move it to the retry topic after five attempts
    patient: bool = True
    # Replaces inbox and handlers, for messages that are not ordinary events
    raw: RawHandler | None = None
    # Reads its own retry topic, where delayed and replayed events arrive
    replayable: bool = True
    # Up to so many waiting events share one database transaction. Only for handlers that do nothing but change the
    # database of the service, and whose rows nobody waits for
    together: int = 1


ATTEMPTS = 5
RETRY_DELAYS = (60, 300, 1800)  # seconds. Stage n uses partition n of the retry topic, so its messages are due in order


def is_outage(error: Exception) -> bool:
    """The database is away or overloaded. That concerns every event, so moving this one would not help."""
    if isinstance(error, PoolTimeout):
        return True
    if not isinstance(error, DBAPIError):
        return False
    state = sqlstate(error)
    return state is None or state in RETRYABLE or (state[:2] in {"08", "53", "57"} and state != "57014")


class EventConsumer:
    """Processes in order and retries in place. An event that keeps failing goes to the retry topic, then to the DLQ."""

    def __init__(
        self, connection: Mapping[str, str], service: str, subscription: Subscription, database: Database
    ) -> None:
        self._name = subscription.name or service
        DEAD.labels(self._name)  # starts at zero, otherwise the first one would not count as an increase
        self._subscription, self._database = subscription, database
        self._waiting: dict[tuple[str, int], deque[tuple[float, Message]]] = {}
        self._measured = 0.0
        self._consumer = Consumer({
            **connection,
            "group.id": self._name,
            # Only positions of events that are dealt with are stored, and a thread of the library commits them.
            # A commit that waits for the answer can wait for ever while Kafka hangs, and then nothing is read any more
            "enable.auto.commit": True,
            "auto.commit.interval.ms": 1000,
            "enable.auto.offset.store": False,
            "auto.offset.reset": "earliest",
            "partition.assignment.strategy": "cooperative-sticky",
            # After a crash, the partitions move to another process within ten seconds
            "session.timeout.ms": 10000,
            "heartbeat.interval.ms": 3000,
            # Longer than the longest wait between attempts, so a retry does not lose the partition
            "max.poll.interval.ms": 300000,
            # Events that wait in memory. The default is 64 MB for each consumer, used when it has fallen
            # behind. One event is never larger than 1 MB
            "queued.max.messages.kbytes": 4096,
            "fetch.max.bytes": 4_194_304,
        })  # fmt: skip
        self._producer = Producer({**connection, "acks": "all", "enable.idempotence": True})

    @property
    def _retry_topic(self) -> str:
        return f"{self._name}.retry.v1"

    async def run(self, stop: asyncio.Event) -> None:
        topics = list(self._subscription.topics)
        if self._subscription.replayable:
            topics.append(self._retry_topic)
        self._consumer.subscribe(topics, on_revoke=self._forget, on_lost=self._forget)
        try:
            while not stop.is_set():
                self._measure()
                due = self._due()
                ready = [due] if due else []
                for message in [] if due else await self._next():
                    if failure := message.error():
                        log.warning("kafka reported an error", extra={"error_type": failure.name()})
                    elif not self._postponed(message):
                        ready.append(message)
                if len(ready) > 1 and await self._handle_together(ready):
                    continue
                for message in ready:
                    if not await self._handle(message, stop):
                        break
                    self._done(message)
        finally:
            await asyncio.to_thread(self._consumer.close)

    async def _next(self) -> list[Message]:
        if self._subscription.together > 1:
            # Returns after 0.2 seconds with what is there, so few events are not held up for long
            return await asyncio.to_thread(self._consumer.consume, self._subscription.together, 0.2)
        message = await asyncio.to_thread(self._consumer.poll, 0.5)
        return [message] if message else []

    async def _handle_together(self, messages: Sequence[Message]) -> bool:
        """False when nothing was done. Then each event is handled alone, which finds the one that fails."""
        try:
            await process_together(self._database, self._name, self._subscription.handlers, messages)
        except Exception as error:
            log.warning(
                "events are handled one by one",
                extra={"consumer": self._name, "count": len(messages), "error_type": type(error).__name__},
            )
            return False
        for message in messages:
            self._done(message)
        return True

    # Delayed events. Their partition is paused, so everything else goes on

    def _postponed(self, message: Message) -> bool:
        place = (message.topic() or "", message.partition() or 0)
        due = float(headers_of(message).get("due", 0))
        if place in self._waiting:
            # It was read together with the one that waits, and stays behind it
            self._waiting[place].append((due, message))
            return True
        if due <= time.time():
            return False
        self._waiting[place] = deque([(due, message)])
        self._consumer.pause([TopicPartition(*place)])
        return True

    def _due(self) -> Message | None:
        for place, queue in list(self._waiting.items()):
            if queue[0][0] <= time.time():
                _, message = queue.popleft()
                if not queue:
                    del self._waiting[place]
                    self._consumer.resume([TopicPartition(*place)])
                return message
        return None

    def _forget(self, _: object, partitions: list[TopicPartition]) -> None:
        for partition in partitions:
            self._waiting.pop((partition.topic, partition.partition), None)

    def _measure(self) -> None:
        if time.monotonic() - self._measured < 10:
            return
        self._measured = time.monotonic()
        behind = 0
        try:
            for place in self._consumer.position(self._consumer.assignment()):
                _, high = self._consumer.get_watermark_offsets(place, cached=True) or (0, 0)
                behind += max(0, high - place.offset) if place.offset >= 0 and high >= 0 else 0
            LAG.labels(self._name).set(behind)
        except KafkaException:
            log.warning("consumer lag is unknown", extra={"consumer": self._name})

    def _done(self, message: Message) -> None:
        try:
            self._consumer.store_offsets(message=message)
        except KafkaException:
            # Another process has the partition now. The event is delivered again and the inbox recognises it
            log.warning("offset was not committed", extra={"consumer": self._name})

    async def _process(self, message: Message) -> None:
        raw = message.value()
        with continued(f"consume {message.topic()}", headers_of(message)):
            if self._subscription.raw:
                await self._subscription.raw(self._database, self._name, message)
            else:
                handlers = self._subscription.handlers
                await process(self._database, self._name, handlers, raw if isinstance(raw, bytes) else b"")

    async def _handle(self, message: Message, stop: asyncio.Event) -> bool:
        """False when the process stops before the event is dealt with."""
        attempt = counted = 0
        while not stop.is_set():
            attempt += 1
            try:
                await self._process(message)
                return True
            except (InvalidEvent, PermanentError) as error:
                await asyncio.to_thread(self._dead_letter, message, error, attempt)
                return True
            except Exception as error:
                log.exception("event failed, trying again", extra={"consumer": self._name, "attempt": attempt})
                counted += not is_outage(error)
                if not self._subscription.patient and counted >= ATTEMPTS:
                    await asyncio.to_thread(self._try_later, message, error, attempt)
                    return True
                delay = min(60, 2 ** min(attempt, 6)) * random.uniform(0.5, 1)  # noqa: S311
                try:
                    await asyncio.wait_for(stop.wait(), delay)
                except TimeoutError:
                    continue
        return False

    def _try_later(self, message: Message, error: Exception, attempt: int) -> None:
        stage = int(headers_of(message).get("stage", 0))
        if stage >= len(RETRY_DELAYS):
            self._dead_letter(message, error, attempt)
            return
        extra = {"stage": stage + 1, "due": time.time() + RETRY_DELAYS[stage]}
        self._send(self._retry_topic, message, error, attempt, extra, stage)
        RETRIED.labels(self._name).inc()

    def _dead_letter(self, message: Message, error: Exception, attempt: int) -> None:
        self._send(f"{self._name}.dlq.v1", message, error, attempt, {"failed-at": timestamp(datetime.now(UTC))}, -1)
        DEAD.labels(self._name).inc()
        log.error("event moved to dead letters", extra={"consumer": self._name, "error_type": type(error).__name__})

    def _send(
        self, topic: str, message: Message, error: Exception, attempt: int, extra: dict[str, Any], partition: int
    ) -> None:
        """The description of the first failure stays with the event through all stages."""
        known = headers_of(message)
        reason = str(error) if isinstance(error, (InvalidEvent, PermanentError)) else ""  # others can contain data
        headers = {k: v for k, v in known.items() if k in {"traceparent", "tracestate"}} | {
            "original-topic": known.get("original-topic", message.topic()),
            "original-partition": known.get("original-partition", message.partition()),
            "original-offset": known.get("original-offset", message.offset()),
            "consumer": self._name,
            "error": f"{type(error).__name__}: {reason}".rstrip(": "),
            "attempts": int(known.get("attempts", 0)) + attempt,
        }
        failures: list[object] = []
        self._producer.produce(
            topic,
            message.value(),
            message.key(),
            partition,
            headers={k: str(v) for k, v in (headers | extra).items()},
            on_delivery=lambda failure, _: failures.append(failure) if failure else None,
        )
        # The offset must not move until the other topic has the event
        if self._producer.flush(20) or failures:
            raise RuntimeError(f"{topic} did not accept the event")
