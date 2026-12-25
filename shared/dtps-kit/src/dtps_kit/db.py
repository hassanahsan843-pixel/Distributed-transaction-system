"""Database access: explicit units of work, safe session limits and retry of lost races."""

import asyncio
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

from prometheus_client import Counter, Gauge
from sqlalchemy import CursorResult, Row, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as NoFreeConnection
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from dtps_kit.context import in_transaction

# How long a unit of work waits for a free connection. A person gets an answer soon, even if it is 503. Work in the
# background waits: giving up would only put it back into the queue, which needs a connection too. Half of a lease
PATIENCE: ContextVar[float] = ContextVar("patience", default=2.0)
BACKGROUND = 15.0
RETRYABLE = frozenset({"40P01", "40001", "55P03"})  # deadlock, serialisation failure, lock timeout


def sqlstate(error: DBAPIError) -> str | None:
    return getattr(error.orig, "sqlstate", None)


async def execute(connection: AsyncConnection, statement: str, **values: Any) -> CursorResult[Any]:
    return await connection.execute(text(statement), values)


async def fetch_one(connection: AsyncConnection, statement: str, **values: Any) -> Row[Any] | None:
    return (await execute(connection, statement, **values)).one_or_none()


async def fetch_all(connection: AsyncConnection, statement: str, **values: Any) -> Sequence[Row[Any]]:
    return (await execute(connection, statement, **values)).all()


USED = Gauge("db_connections_used", "Connections of this process that are in use")
LIMIT = Gauge("db_connections_limit", "Connections that this process may use")
ERRORS = Counter("db_errors_total", "Units of work that the database ended", ["kind"])
KINDS = {"57014": "timeout"} | dict.fromkeys(RETRYABLE, "lost_race")


def count_error(error: DBAPIError) -> None:
    """Refused data, for example a second use of a key, is an answer of the database and not an error of it."""
    state = sqlstate(error)
    # Without a state the server was not reached. 08 and 57P mean that it closed the connection
    lost = state is None or error.connection_invalidated or state.startswith(("08", "57P"))
    if kind := "connection" if lost else KINDS.get(state or ""):
        ERRORS.labels(kind).inc()


class Database:
    def __init__(self, url: str, pool_size: int = 5) -> None:
        options = "-c lock_timeout=2s -c statement_timeout=5s -c idle_in_transaction_session_timeout=10s"
        self.engine = create_async_engine(
            url,
            pool_size=pool_size,
            max_overflow=0,
            pool_timeout=2,
            pool_pre_ping=True,
            connect_args={"options": f"{options} -c timezone=UTC", "connect_timeout": 3},
        )
        LIMIT.set(pool_size)
        USED.set_function(self.engine.sync_engine.pool.checkedout)  # type: ignore[attr-defined]

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection]:
        """One unit of work: commits at the end, rolls back on any error. Cannot be nested."""
        if in_transaction.get():
            raise RuntimeError("a unit of work is already open")
        try:
            async with self._connect() as connection:
                token = in_transaction.set(True)
                try:
                    async with connection.begin():
                        yield connection
                finally:
                    in_transaction.reset(token)
        except NoFreeConnection:
            ERRORS.labels("no_free_connection").inc()
            raise
        except DBAPIError as error:
            count_error(error)
            raise

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[AsyncConnection]:
        ends = time.monotonic() + PATIENCE.get()
        while True:
            connection = self.engine.connect()
            try:
                await connection.start()
                break
            except NoFreeConnection:
                if time.monotonic() >= ends:
                    raise
        try:
            yield connection
        finally:
            # Also when the task is cancelled, or the pool would lose the connection
            await asyncio.shield(asyncio.create_task(connection.close()))

    async def run[T](self, work: Callable[[AsyncConnection], Awaitable[T]], attempts: int = 3) -> T:
        """Run a whole unit of work, repeating it when PostgreSQL reports a lost race."""
        for attempt in range(1, attempts + 1):
            try:
                async with self.transaction() as connection:
                    return await work(connection)
            except DBAPIError as error:
                if sqlstate(error) not in RETRYABLE or attempt == attempts:
                    raise
                await asyncio.sleep(random.uniform(0, 0.05 * 2**attempt))  # noqa: S311
        raise AssertionError("unreachable")

    async def close(self) -> None:
        await self.engine.dispose()
