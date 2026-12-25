"""Keys and passwords change, and Identity is away, while people are signed in (RB-10).

Run with scripts/e2e.sh recovery test_rotation.py.
"""

import asyncio
import uuid
from pathlib import Path

import httpx
import jwt
import psycopg
import pytest
from e2e.client import (
    GATEWAY,
    Person,
    administrator,
    customer,
    database,
    employee,
    finished,
    funded_account,
    kill_rounds,
    ready_for_kills,
    reset_limits,
    transfer,
    until,
)

pytestmark = pytest.mark.recovery


def ready_for(round_: int) -> None:
    Path(f"/tmp/ready-{round_}").touch()  # noqa: S108


def opens(url: str) -> None:
    psycopg.connect(url).close()


def key_of(person: Person) -> str:
    return str(jwt.get_unverified_header(person.headers["Authorization"].removeprefix("Bearer "))["kid"])


async def rounds(count: int) -> bool | None:
    return kill_rounds() >= count or None


async def test_keys_and_passwords_can_change() -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        admin = await administrator(http)
        ana, ben = await customer(http, admin), await customer(http, admin)
        finance = await employee(http, admin, "FINANCE")
        a, b = await funded_account(ana, finance, "50.00"), await funded_account(ben, finance, "0.00")

        async def works(person: Person) -> bool | None:
            """A service other than Identity believes the token. While processes restart, there may be no answer."""
            try:
                return (await person.get(f"/api/v1/accounts/{a}/balance")).status_code == 200 or None
            except httpx.TransportError:
                return None

        async def signs_in() -> bool | None:
            """Identity has one copy here and starts again for a new key. The gateway needs a moment to find it."""
            try:
                return (await ana.login()).status_code == 200 or None
            except httpx.TransportError:
                return None

        async def pays() -> None:
            sent = await ana.post(
                "/api/v1/transactions", transfer(a, b, "1.00"), **{"Idempotency-Key": uuid.uuid4().hex}
            )
            assert sent.status_code == 202, sent.text
            assert (await finished(ana, sent.json()["id"]))["status"] == "COMPLETED"

        await pays()
        first = key_of(ana)

        # A planned change: nobody notices, and new tokens have the new key
        ready_for_kills()
        await until(lambda: rounds(1), 300)
        await until(lambda: works(ana), 60)
        assert key_of(ana) == first
        await until(signs_in, 60)
        second = key_of(ana)
        assert second != first
        await pays()

        # The key has leaked: a token of it ends at once, in every service
        ready_for(2)
        await until(lambda: rounds(2), 300)

        async def refused() -> bool | None:
            answers = [
                await ana.get(p) for p in (f"/api/v1/accounts/{a}/balance", "/api/v1/transactions", "/api/v1/accounts")
            ]
            return {x.status_code for x in answers} == {401} or None

        await until(refused, 60)
        await until(signs_in, 60)
        assert key_of(ana) not in {first, second}
        await pays()

        # All passwords: the old ones open nothing, and the system works
        old = await asyncio.to_thread(database, "ledger")
        ready_for(3)
        await until(lambda: rounds(3), 600)
        assert await asyncio.to_thread(database, "ledger") != old
        with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
            await asyncio.to_thread(opens, old)
        await until(lambda: works(ana), 120)
        await pays()

        # Identity is away: nobody can sign in, and those who are signed in still pay
        assert (await ana.login()).status_code == 200
        ready_for(4)
        await until(lambda: rounds(4), 200)
        await pays()
        ready_for(5)
        await until(lambda: rounds(5), 60)
