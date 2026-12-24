"""After the attack scan: is the money still right, and does the system still work?"""
# ruff: noqa: S101

import asyncio
import sys
import uuid

import httpx
from e2e.client import (
    GATEWAY,
    administrator,
    customer,
    database,
    employee,
    finished,
    funded_account,
    reset_limits,
    transfer,
)
from invariants import check_ledger, check_transactions


async def main() -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        admin = await administrator(http)
        ana = await customer(http, admin)
        finance = await employee(http, admin, "FINANCE")
        a, b = await funded_account(ana, finance, "10.00"), await funded_account(ana, finance, "0.00")
        sent = await ana.post("/api/v1/transactions", transfer(a, b, "1.00"), **{"Idempotency-Key": uuid.uuid4().hex})
        assert (await finished(ana, sent.json()["id"]))["status"] == "COMPLETED"
    violations = check_ledger(database("ledger")) + check_transactions(database("ledger"), database("transaction"))
    print(f"a transfer completes, violated invariants: {len(violations)}", *violations[:10], sep="\n  ")
    sys.exit(bool(violations))


asyncio.run(main())
