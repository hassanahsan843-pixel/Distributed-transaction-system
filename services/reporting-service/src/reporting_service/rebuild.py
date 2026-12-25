"""Builds the read models again from the event log and switches to the result (FR-07.7, Blueprint 6.8)."""

import asyncio
import json
import logging
from collections.abc import Iterable, Mapping

from confluent_kafka import Consumer, TopicPartition
from dtps_kit.consumer import Envelope
from dtps_kit.db import Database, execute, fetch_one
from dtps_kit.events import InvalidEvent, validate
from dtps_kit.ids import new_id
from sqlalchemy import text

from reporting_service.projections import HANDLERS, SUBSCRIPTION, TABLES, VERSIONED

log = logging.getLogger(__name__)
# The schema is made by the migration, because the service itself may not create one
SHADOW = "rebuild"


async def start(database: Database) -> None:
    async with database.transaction() as connection:
        for table in TABLES:
            await execute(connection, f"DELETE FROM {SHADOW}.{table}")  # noqa: S608  names from code


async def apply(database: Database, envelopes: Iterable[Envelope]) -> None:
    """The same handlers as always. Only the place where they write is different, and no inbox is needed."""
    async with database.transaction() as connection:
        await connection.execute(text(f"SET LOCAL search_path TO {SHADOW}, public"))
        for envelope in envelopes:
            handler = HANDLERS.get(envelope["event_type"])
            if handler:
                await handler(connection, envelope)


async def switch(database: Database) -> dict[str, int]:
    """Replaces every row that the rebuild has seen, unless the live row became newer meanwhile.

    Rows older than the event log stay. Returns how many rows were different in each table.
    """
    different: dict[str, int] = {}
    async with database.transaction() as connection:
        for table, keys in TABLES.items():
            await connection.execute(text(f"LOCK TABLE public.{table} IN SHARE ROW EXCLUSIVE MODE"))
            same_key = " AND ".join(f"l.{key} = s.{key}" for key in keys)
            newer = "l.version > s.version" if table in VERSIONED else "false"
            found = await fetch_one(
                connection,
                f"""SELECT count(*) AS changed FROM {SHADOW}.{table} s LEFT JOIN public.{table} l ON {same_key}
                     WHERE (l.* IS DISTINCT FROM s.*) AND NOT coalesce({newer}, false)""",  # noqa: S608  names from code
            )
            different[table] = found.changed if found else 0
            await execute(
                connection,
                f"DELETE FROM public.{table} l USING {SHADOW}.{table} s WHERE {same_key} AND NOT ({newer})",  # noqa: S608
            )
            await execute(
                connection,
                f"INSERT INTO public.{table} SELECT * FROM {SHADOW}.{table} ON CONFLICT DO NOTHING",  # noqa: S608
            )
        await execute(
            connection,
            f"""INSERT INTO public.rollup_dirty (bucket)
                SELECT DISTINCT date_trunc('minute', created_at) FROM {SHADOW}.fact_transactions""",  # noqa: S608
        )
    await start(database)
    return different


def _read(kafka: Mapping[str, str], batch: int = 500) -> Iterable[list[Envelope]]:
    """Every event that was in the topics when the rebuild began, in batches."""
    consumer = Consumer({
        **kafka,
        "group.id": f"reporting-rebuild-{new_id().hex}",
        "enable.auto.commit": False,
        "auto.offset.reset": "earliest",
    })  # fmt: skip
    try:
        ends: dict[tuple[str, int], int] = {}
        for topic in SUBSCRIPTION.topics:
            for partition in consumer.list_topics(topic, 10).topics[topic].partitions:
                low, high = consumer.get_watermark_offsets(TopicPartition(topic, partition), 10)
                if high > low:
                    ends[topic, partition] = high
        consumer.assign([TopicPartition(t, p, 0) for t, p in ends])
        while ends:
            envelopes = []
            for message in consumer.consume(batch, 5):
                if message.error():
                    raise RuntimeError(f"kafka: {message.error()}")
                place = (message.topic() or "", message.partition() or 0)
                if (message.offset() or 0) + 1 >= ends.get(place, 0):
                    ends.pop(place, None)
                try:
                    envelope = json.loads(message.value() or b"")
                    validate(envelope)
                    envelopes.append(envelope)
                except ValueError, InvalidEvent:
                    log.warning("event skipped")  # the normal consumer has put it into the dead letters
            yield envelopes
    finally:
        consumer.close()


async def rebuild(database: Database, kafka: Mapping[str, str]) -> dict[str, int]:
    await start(database)
    batches = iter(_read(kafka))
    count = 0
    while (batch := await asyncio.to_thread(next, batches, None)) is not None:
        await apply(database, batch)
        count += len(batch)
    log.info("events read again", extra={"count": count})
    return await switch(database)
