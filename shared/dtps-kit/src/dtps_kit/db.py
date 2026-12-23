"""Database access: explicit units of work, safe session limits and retry of lost races."""

import asyncio
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from dtps_kit.context import in_transaction

RETRYABLE = frozenset({"40P01", "40001", "55P03"})  # deadlock, serialisation failure, lock timeout


def sqlstate(error: DBAPIError) -> str | None:
    return getattr(error.orig, "sqlstate", None)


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

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection]:
        """One unit of work: commits at the end, rolls back on any error. Cannot be nested."""
        if in_transaction.get():
            raise RuntimeError("a unit of work is already open")
        async with self.engine.connect() as connection:
            token = in_transaction.set(True)
            try:
                async with connection.begin():
                    yield connection
            finally:
                in_transaction.reset(token)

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
