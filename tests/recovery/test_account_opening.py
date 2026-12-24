"""Accounts become ACTIVE although relays and consumers are killed meanwhile. Run with scripts/e2e.sh."""

from functools import partial

import httpx
import psycopg
import pytest
from e2e.client import (
    GATEWAY,
    SECRETS,
    administrator,
    customer,
    kill_rounds,
    ready_for_kills,
    reset_limits,
    until,
)

pytestmark = pytest.mark.recovery


def database(service: str) -> psycopg.Connection:
    url = (SECRETS / f"{service}/dtps_database_url").read_text("utf-8")
    return psycopg.connect(url.replace("+psycopg", ""))


async def test_every_account_activates_once() -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        admin = await administrator(http)
        people = [await customer(http, admin) for _ in range(4)]
        opened: list[str] = []
        ready_for_kills()

        async def killed(rounds: int) -> bool | None:
            return True if kill_rounds() >= rounds else None

        for number in range(8):  # new work before each of the 8 rounds of kills
            await reset_limits()  # requests that are repeated during a crash count too
            for person in people:
                opened.append((await person.open_account())["id"])
            await until(partial(killed, number + 1), 120)
        for index, account in enumerate(opened):
            await people[index % 4].wait_for_status(account, "ACTIVE", 60)

    ids = [account.removeprefix("acc_") for account in opened]
    with database("account") as accounts, database("ledger") as ledger:
        activated = accounts.execute(
            """SELECT count(*), count(DISTINCT aggregate_id) FROM outbox_events
                WHERE event_type = 'account.activated' AND aggregate_id = ANY(%s::uuid[])""",
            (ids,),
        ).fetchone()
        balances = ledger.execute(
            "SELECT count(*) FROM balance_projections WHERE ledger_account_id = ANY(%s::uuid[]) AND posted = 0", (ids,)
        ).fetchone()
        waiting = accounts.execute("SELECT count(*) FROM outbox_events WHERE parked_at IS NOT NULL").fetchone()
    assert activated == (32, 32)
    assert balances == (32,)
    assert waiting == (0,)
