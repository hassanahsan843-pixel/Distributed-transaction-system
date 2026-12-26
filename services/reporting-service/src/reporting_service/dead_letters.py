"""Events that a consumer could not process: storage, search and replay (FR-07.5, FR-07.6)."""

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from confluent_kafka import Message
from dtps_kit import audit
from dtps_kit.auth import Principal
from dtps_kit.consumer import Subscription, headers_of
from dtps_kit.db import Database, execute, fetch_all, fetch_one
from dtps_kit.errors import conflict, not_found
from dtps_kit.ids import new_id
from sqlalchemy import Row

SOURCES = [
    "account-service", "ledger-service", "transaction-service", "notification-service", "reporting-service",
    "reporting-audit", "risk-service", "notification-security",
]  # fmt: skip


def _content(raw: Any) -> Any:
    try:
        # PostgreSQL cannot store the character NUL in JSON
        return None if b"\\u0000" in raw else json.loads(raw)
    except ValueError, TypeError:
        return None


async def receive(database: Database, _: str, message: Message) -> None:
    """Accepts anything: a letter that cannot be read must still be visible."""
    headers, key, content = headers_of(message), message.key(), _content(message.value())
    event = content if isinstance(content, dict) else {}
    topic = message.topic() or ""

    def number(name: str) -> int | None:
        value = headers.get(name, "")
        return int(value) if value.isdecimal() else None

    def text(name: str) -> str | None:
        value = event.get(name)
        return value[:200] if isinstance(value, str) else None

    async with database.transaction() as connection:
        await execute(
            connection,
            """INSERT INTO dead_letters (id, consumer, source_partition, source_offset, event_id, event_type,
                      message_key, payload, original_topic, original_partition, original_offset, error, attempts,
                      failed_at)
               VALUES (:id, :consumer, :partition, :offset, :event_id, :event_type, :key, CAST(:payload AS jsonb),
                       :topic, :original_partition, :original_offset, :error, :attempts, :failed)
               ON CONFLICT DO NOTHING""",
            id=new_id(),
            consumer=topic.removesuffix(".dlq.v1"),
            partition=message.partition(),
            offset=message.offset(),
            event_id=text("event_id"),
            event_type=text("event_type"),
            key=key.decode("utf-8", "replace").replace("\x00", "") if isinstance(key, bytes) else key,
            payload=None if content is None else json.dumps(content),
            topic=headers.get("original-topic", topic),
            original_partition=number("original-partition"),
            original_offset=number("original-offset"),
            error=headers.get("error", "unknown")[:500],
            attempts=number("attempts") or 1,
            failed=datetime.fromisoformat(headers["failed-at"]) if "failed-at" in headers else datetime.now(UTC),
        )


SUBSCRIPTION = Subscription(
    [f"{source}.dlq.v1" for source in SOURCES], name="reporting-dlq", raw=receive, replayable=False
)


class DeadLetters:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def list(
        self, status: str | None, consumer: str | None, before: UUID | None, limit: int
    ) -> Sequence[Row[Any]]:
        async with self._db.transaction() as connection:
            return await fetch_all(
                connection,
                """SELECT * FROM dead_letters
                    WHERE (CAST(:status AS text) IS NULL OR status = :status)
                      AND (CAST(:consumer AS text) IS NULL OR consumer = :consumer)
                      AND (CAST(:before AS uuid) IS NULL OR id < :before)
                    ORDER BY id DESC LIMIT :limit""",
                status=status,
                consumer=consumer,
                before=before,
                limit=limit + 1,
            )

    async def replay(self, actor: Principal, identifier: UUID, reason: str, ip: str | None) -> Row[Any]:
        """The outbox sends the event, so the replay and its audit record happen together or not at all."""
        async with self._db.transaction() as connection:
            letter = await fetch_one(connection, "SELECT * FROM dead_letters WHERE id = :id FOR UPDATE", id=identifier)
            if letter is None:
                raise not_found()
            if letter.status != "NEW":
                raise conflict("ALREADY_REPLAYED", "This event was already sent again")
            if not isinstance(letter.payload, dict):
                raise conflict("NOT_REPLAYABLE", "This message is not an event")
            await execute(
                connection,
                """INSERT INTO outbox_events (event_id, topic, partition_key, event_type, aggregate_type, aggregate_id,
                                              aggregate_version, payload)
                   VALUES (:id, :topic, :key, :type, 'dead_letter', :letter, 0, CAST(:payload AS jsonb))""",
                id=new_id(),
                topic=f"{letter.consumer}.retry.v1",
                key=letter.message_key or str(identifier),
                type=letter.event_type or "unknown",
                letter=identifier,
                payload=json.dumps(letter.payload),
            )
            details = {"consumer": letter.consumer, "event_id": letter.event_id, "event_type": letter.event_type}
            await audit.record(
                connection,
                "reporting-service",
                actor,
                "dlq.replay",
                "dead_letter",
                identifier,
                reason=reason,
                source_ip=ip,
                details=details,
            )
            return (
                await execute(
                    connection,
                    """UPDATE dead_letters SET status = 'REPLAYED', replayed_by = :by, replayed_at = now()
                        WHERE id = :id RETURNING *""",
                    id=identifier,
                    by=actor.uid,
                )
            ).one()
