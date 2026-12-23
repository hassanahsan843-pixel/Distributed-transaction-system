"""Event envelope, schema validation and the outbox writer (Blueprint 5.1, ADR-006)."""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any
from uuid import UUID

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from dtps_kit.context import correlation_id
from dtps_kit.ids import decode, encode, new_id
from dtps_kit.tracing import current_headers


class InvalidEvent(ValueError):
    """The event does not match its schema. Repeating will not help."""


def _schema_directory() -> Path:
    given = os.environ.get("DTPS_EVENT_SCHEMAS")
    return Path(given) if given else Path(__file__).resolve().parents[3] / "event-schemas"


@cache
def _validators() -> dict[tuple[str, int], Draft202012Validator]:
    # `glob` hides folders that cannot be read. A missing schema would make valid events look invalid
    folders = [folder for folder in _schema_directory().iterdir() if folder.is_dir()]
    files = [file for folder in folders for file in folder.iterdir() if file.suffix == ".json"]
    if len(files) < len(folders) or not files:
        raise RuntimeError("event schemas are missing")
    schemas = [json.loads(file.read_text("utf-8")) for file in files]
    registry: Registry[Any] = Registry().with_resources(
        [(schema["$id"], Resource.from_contents(schema)) for schema in schemas]
    )
    return {
        (s["title"], s["properties"]["version"]["const"]): Draft202012Validator(
            s, registry=registry, format_checker=FormatChecker()
        )
        for s in schemas
        if "event_type" in s.get("properties", {}) and "const" in s["properties"]["event_type"]
    }


def load_schemas() -> int:
    """Call at start, so that a process without its schemas stops at once."""
    return len(_validators())


def validate(envelope: Mapping[str, Any]) -> None:
    validator = _validators().get((envelope.get("event_type", ""), envelope.get("version", 0)))
    if validator is None:
        raise InvalidEvent("unknown event type or version")
    error = next(validator.iter_errors(envelope), None)
    if error:
        # The path is safe to report. The value might be personal data
        raise InvalidEvent(f"invalid at {'/'.join(map(str, error.absolute_path)) or 'root'}")


def topic_for(event_type: str) -> str:
    domain = event_type.split(".")[0]
    return f"dtps.{ {'user': 'identity', 'session': 'identity'}.get(domain, domain) }.events.v1"


@dataclass(frozen=True)
class Event:
    event_type: str
    producer: str
    aggregate_type: str
    aggregate_id: UUID
    aggregate_version: int
    data: Mapping[str, Any]
    id_prefix: str | None
    key: UUID | None = None
    version: int = 1
    causation_id: UUID | None = None
    event_id: UUID = field(default_factory=new_id)
    occurred_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def envelope(self) -> dict[str, Any]:
        identifier = self.aggregate_id
        return {
            "event_id": encode("evt", self.event_id),
            "event_type": self.event_type,
            "version": self.version,
            "aggregate_type": self.aggregate_type,
            "aggregate_id": encode(self.id_prefix, identifier) if self.id_prefix else str(identifier),
            "aggregate_version": self.aggregate_version,
            "occurred_at": timestamp(self.occurred_at),
            "producer": self.producer,
            "correlation_id": str(correlation_id()),
            "causation_id": encode("evt", self.causation_id) if self.causation_id else None,
            "data": dict(self.data),
        }


def timestamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def event_uuid(envelope: Mapping[str, Any]) -> UUID:
    return decode("evt", envelope["event_id"])


_INSERT = text("""
    INSERT INTO outbox_events (event_id, topic, partition_key, event_type, aggregate_type, aggregate_id,
                               aggregate_version, payload, headers)
    VALUES (:event_id, :topic, :key, :event_type, :aggregate_type, :aggregate_id, :aggregate_version,
            CAST(:payload AS jsonb),
            CAST(:headers AS jsonb))
""")


async def publish(connection: AsyncConnection, *events: Event) -> None:
    """Store events in the caller's database transaction. The relay sends them later, in this order."""
    headers = json.dumps(current_headers())
    rows = []
    for event in events:
        envelope = event.envelope()
        validate(envelope)
        rows.append({
            "event_id": event.event_id,
            "topic": topic_for(event.event_type),
            "key": str(event.key or event.aggregate_id),
            "event_type": event.event_type,
            "aggregate_type": event.aggregate_type,
            "aggregate_id": event.aggregate_id,
            "aggregate_version": event.aggregate_version,
            "payload": json.dumps(envelope),
            "headers": headers,
        })  # fmt: skip
    if rows:
        await connection.execute(_INSERT, rows if len(rows) > 1 else rows[0])
