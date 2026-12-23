"""The Risk Service is away (FS-07). Run with scripts/e2e.sh recovery test_risk.py."""

import uuid
from typing import Any

import httpx
import psycopg
import pytest
from e2e.client import (
    GATEWAY,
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


async def test_fallback_and_later_assessment() -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        admin = await administrator(http)
        ana, ben = await customer(http, admin), await customer(http, admin)
        finance = await employee(http, admin, "FINANCE")
        a, b = await funded_account(ana, finance, "500.00"), await funded_account(ben, finance, "0.00")

        async def send(amount: str) -> str:
            answer = await ana.post(
                "/api/v1/transactions", transfer(a, b, amount), **{"Idempotency-Key": uuid.uuid4().hex}
            )
            assert answer.status_code == 202, answer.text
            return str(answer.json()["id"])

        assert (await finished(ana, await send("1.00")))["status"] == "COMPLETED"
        ready_for_kills()
        await until(lambda: rounds(1), 60)  # the service is stopped now
        small, large = await send("20.00"), await send("150.00")
        assert (await finished(ana, small))["status"] == "COMPLETED"

        async def modes() -> dict[str, Any] | None:
            found = {t: (await finance.get(f"/api/v1/transactions/{t}")).json() for t in (small, large)}
            return found if found[large]["status"] == "UNDER_REVIEW" else None

        shown = await until(modes, 40)
        assert {s["risk"]["mode"] for s in shown.values()} == {"FALLBACK"}
        await until(lambda: rounds(2), 90)  # and is back again

        async def rescored() -> bool | None:
            with psycopg.connect(database("risk")) as connection:
                count = connection.execute(
                    "SELECT count(*) FROM risk_assessments WHERE kind = 'RESCORE' AND transaction_id = ANY(%s)",
                    ([uuid.UUID(hex=t.removeprefix("txn_")) for t in (small, large)],),
                ).fetchone()
            return True if count == (2,) else None

        assert await until(rescored, 120)
        await ana.post(f"/api/v1/transactions/{large}/cancel", {"reason": "End of the test"})
        assert (await finished(ana, large))["status"] == "CANCELLED"


async def rounds(count: int) -> bool | None:
    return True if kill_rounds() >= count else None
