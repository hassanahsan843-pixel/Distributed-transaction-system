"""The ledger alone: holds with their postings per second in one process, without HTTP. See scripts/benchmark.sh.

Uses a throwaway database on a server that writes every commit to disk.
"""

import asyncio
import random
import time
from uuid import UUID

from dtps_kit.db import execute
from dtps_kit.ids import new_id
from dtps_kit.money import Money
from invariants import check_ledger
from ledger_service.application import Ledger
from ledger_service.domain import CASH_CLEARING, Posting
from ledger_service.main import service
from support import Running, plain_url, running

SECONDS, WORKERS, ONE = 8, 12, Money.parse("1.00", "USD")


async def account(app: Running, ledger: Ledger) -> UUID:
    identifier = new_id()
    async with app.resources.db.transaction() as connection:
        await execute(
            connection,
            """INSERT INTO ledger_accounts (id, kind, code, owner_id, normal_side, currency)
               VALUES (:id, 'CUSTOMER', :code, :id, 'CREDIT', 'USD')""",
            id=identifier,
            code=f"CUSTOMER_{identifier.hex}",
        )
        await execute(connection, "INSERT INTO balance_projections (ledger_account_id) VALUES (:id)", id=identifier)
    funds = Money.parse("100000.00", "USD")
    await ledger.post(Posting(new_id(), "DEPOSIT", CASH_CLEARING, identifier, funds, None, new_id(), None))
    return identifier


async def measure(ledger: Ledger, accounts: list[UUID], hot: bool) -> None:
    times: list[float] = []
    end = time.perf_counter() + SECONDS

    async def worker() -> None:
        while (start := time.perf_counter()) < end:
            source, target = random.sample(accounts[1:], 2)
            if hot:
                target = accounts[0]
            transaction = new_id()
            held = await ledger.place_hold(transaction, "TRANSFER", source, ONE, 900)
            posted = await ledger.post(Posting(transaction, "TRANSFER", source, target, ONE, None, new_id(), None))
            assert (held[0], posted.result) == ("ACTIVE", "POSTED")
            times.append(time.perf_counter() - start)

    await asyncio.gather(*(worker() for _ in range(WORKERS)))
    times.sort()
    name = "one popular recipient" if hot else "50 accounts"
    print(f"| {name} | {len(times) / SECONDS:.0f} | {times[len(times) // 2] * 1000:.0f}", end="")
    print(f" / {times[int(len(times) * 0.95)] * 1000:.0f} |")


async def main() -> None:
    async with running(service, pool_size=WORKERS) as app:
        ledger: Ledger = app.resources.extra["ledger"]
        accounts = [await account(app, ledger) for _ in range(51)]
        print("| Accounts | Hold + posting per second | p50 / p95 ms |\n|---|---|---|")
        await measure(ledger, accounts, hot=False)
        await measure(ledger, accounts, hot=True)
        print("invariant violations:", await asyncio.to_thread(check_ledger, plain_url(app, "owner")))


if __name__ == "__main__":
    asyncio.run(main())
