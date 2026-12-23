"""Append-only audit log, chained by hash so that a changed, missing or added record is found (FR-13)."""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from confluent_kafka import Message
from dtps_kit.consumer import Envelope, Subscription
from dtps_kit.context import set_correlation_id
from dtps_kit.db import Database, execute, fetch_all, fetch_one
from dtps_kit.events import InvalidEvent, event_uuid, timestamp, validate
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncConnection

NAME = "reporting-audit"
START = bytes(32)
FACTS = frozenset({"ledger.journal_posted"})  # recorded together with every `transaction.*` event
CONTENT = (
    "event_id", "occurred_at", "producer", "actor_id", "actor_type", "actor_roles", "action", "target_type",
    "target_id", "outcome", "reason", "source_ip", "correlation_id", "details",
)  # fmt: skip


def record_of(envelope: Envelope) -> dict[str, Any] | None:
    """The audit record of an event, or None when the event is not audited."""
    name, data = envelope["event_type"], envelope["data"]
    record = {
        "event_id": str(event_uuid(envelope)),
        "occurred_at": envelope["occurred_at"],
        "producer": envelope["producer"],
        "correlation_id": envelope["correlation_id"],
    }
    if name == "audit.recorded":
        return record | {k: data[k] for k in CONTENT if k not in record}
    if not name.startswith("transaction.") and name not in FACTS:
        return None
    details = {k: v for k, v in data.items() if k not in {"transaction_id", "reason_code"}}
    return record | {
        "actor_id": envelope["producer"],
        "actor_type": "SERVICE",
        "actor_roles": [],
        "action": name,
        "target_type": "transaction",
        "target_id": data["transaction_id"],
        "outcome": "FAILURE" if name == "transaction.failed" else "SUCCESS",
        "reason": data.get("reason_code"),
        "source_ip": None,
        "details": details,
    }


def digest(previous: bytes, chain: int, seq: int, record: Mapping[str, Any]) -> bytes:
    content = {"chain_id": chain, "seq": seq} | {k: record[k] for k in CONTENT}
    text = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(previous + text.encode()).digest()


async def append(connection: AsyncConnection, chain: int, record: Mapping[str, Any]) -> None:
    """The lock on the head of the chain keeps the sequence free of gaps."""
    await execute(
        connection,
        "INSERT INTO audit.chain_heads (chain_id, last_seq, last_hash) VALUES (:id, 0, :hash) ON CONFLICT DO NOTHING",
        id=chain,
        hash=START,
    )
    head = (
        await execute(connection, "SELECT * FROM audit.chain_heads WHERE chain_id = :id FOR UPDATE", id=chain)
    ).one()
    seq = head.last_seq + 1
    hashed = digest(bytes(head.last_hash), chain, seq, record)
    await execute(
        connection,
        """INSERT INTO audit.audit_logs
                  (chain_id, seq, event_id, occurred_at, producer, actor_id, actor_type, actor_roles, action,
                   target_type, target_id, outcome, reason, source_ip, correlation_id, details, prev_hash, hash)
           VALUES (:chain, :seq, CAST(:event_id AS uuid), :at, :producer, :actor_id, :actor_type, :actor_roles,
                   :action, :target_type, :target_id, :outcome, :reason, :source_ip, CAST(:correlation_id AS uuid),
                   CAST(:content AS jsonb), :previous, :hash)""",
        **{k: v for k, v in record.items() if k not in {"occurred_at", "details"}},
        chain=chain,
        seq=seq,
        at=datetime.fromisoformat(record["occurred_at"]),
        content=json.dumps(record["details"]),
        previous=bytes(head.last_hash),
        hash=hashed,
    )
    await execute(
        connection,
        "UPDATE audit.chain_heads SET last_seq = :seq, last_hash = :hash WHERE chain_id = :id",
        id=chain,
        seq=seq,
        hash=hashed,
    )


async def receive(database: Database, consumer: str, message: Message) -> None:
    raw = message.value()
    await store(database, consumer, raw if isinstance(raw, bytes) else b"", message.partition() or 0)


async def store(database: Database, consumer: str, raw: bytes, chain: int) -> str:
    try:
        envelope = json.loads(raw)
        record = record_of(envelope) if envelope["event_type"] else None
    except (ValueError, KeyError, TypeError) as error:
        raise InvalidEvent("not an event") from error
    if record is None:
        return "ignored"
    validate(envelope)
    set_correlation_id(UUID(envelope["correlation_id"]))

    async def work(connection: AsyncConnection) -> str:
        first = await fetch_one(
            connection,
            """INSERT INTO inbox_events (consumer, event_id, event_type) VALUES (:consumer, :id, :type)
               ON CONFLICT DO NOTHING RETURNING event_id""",
            consumer=consumer,
            id=event_uuid(envelope),
            type=envelope["event_type"],
        )
        if first is None:
            return "duplicate"
        await append(connection, chain, record)
        return "processed"

    return await database.run(work)


# No event may be lost here, so errors are repeated in place without limit
SUBSCRIPTION = Subscription(
    ["dtps.audit.events.v1", "dtps.transaction.events.v1", "dtps.ledger.events.v1"], name=NAME, raw=receive
)


@dataclass(frozen=True)
class Broken:
    chain: int
    seq: int
    problem: str


def content_of(row: Row[Any]) -> dict[str, Any]:
    """The hashed content, exactly as it was when the record arrived."""
    record = {name: getattr(row, name) for name in CONTENT}
    return record | {
        "event_id": str(row.event_id),
        "correlation_id": str(row.correlation_id),
        "occurred_at": timestamp(row.occurred_at),
        "actor_roles": list(row.actor_roles),
    }


async def verify(database: Database, batch: int = 1000) -> tuple[int, list[Broken]]:
    """Recomputes every hash. Returns the number of records and the first problem of each chain."""
    broken: list[Broken] = []
    count = 0
    async with database.transaction() as connection:
        heads = await fetch_all(connection, "SELECT * FROM audit.chain_heads ORDER BY chain_id")
        chains = await fetch_all(connection, "SELECT DISTINCT chain_id FROM audit.audit_logs")
    known = {head.chain_id for head in heads}
    broken += [Broken(c.chain_id, 0, "the head of the chain is missing") for c in chains if c.chain_id not in known]
    for head in heads:
        previous, position, problem = START, 0, None
        while problem is None and position < head.last_seq:
            async with database.transaction() as connection:
                rows = await fetch_all(
                    connection,
                    """SELECT * FROM audit.audit_logs WHERE chain_id = :chain AND seq > :after AND seq <= :last
                        ORDER BY seq LIMIT :batch""",
                    chain=head.chain_id,
                    after=position,
                    last=head.last_seq,
                    batch=batch,
                )
            found: list[Row[Any] | None] = [*rows] or [None]
            for row in found:
                position += 1
                if row is None or row.seq != position:
                    problem = "a record is missing"
                elif bytes(row.prev_hash) != previous:
                    problem = "the link to the record before is wrong"
                elif bytes(row.hash) != digest(previous, row.chain_id, row.seq, content_of(row)):
                    problem = "the content was changed"
                else:
                    previous, count = bytes(row.hash), count + 1
                    continue
                break
        if problem is None and previous != bytes(head.last_hash):
            problem = "the head of the chain is wrong"
        if problem:
            broken.append(Broken(head.chain_id, position, problem))
    return count, broken
