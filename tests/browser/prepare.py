"""Creates people for one browser run, as JSON. Browsers can read neither secrets nor the test mail server."""

import asyncio
import json
import uuid

import httpx
import psycopg
from e2e.client import (
    GATEWAY,
    Person,
    administrator,
    customer,
    database,
    employee,
    funded_account,
    link_token,
    register,
    reset_limits,
)

ROLES = {
    "admin": "ADMIN",
    "admin2": "ADMIN",
    "finance": "FINANCE",
    "finance2": "FINANCE",
    "risk": "RISK",
    "auditor": "AUDITOR",
    "operator": "OPERATOR",
    "ana": None,
    "ben": None,
    "cleo": None,
    "dora": None,
}


def invented_discrepancy() -> str:
    """A record of a difference that does not exist, so that somebody can work on it. Real records stay untouched."""
    run, entity = uuid.uuid7(), uuid.uuid7()
    with psycopg.connect(database("reconciliation")) as connection:
        connection.execute(
            """INSERT INTO reconciliation_runs (id, trigger, status, cutoff_at, finished_at)
               VALUES (%s, 'SCHEDULED', 'DISCREPANCIES', now(), now())""",
            (run,),
        )
        connection.execute(
            """INSERT INTO reconciliation_discrepancies
                      (id, fingerprint, first_run_id, last_run_id, type, severity, entity_id, expected, actual)
               VALUES (%s, %s, %s, %s, 'AMOUNT_MISMATCH', 'HIGH', %s, '{"amount": "5.00"}', '{"amount": "6.00"}')""",
            (uuid.uuid7(), f"browser-test-{entity}", run, run, entity),
        )
    return str(entity)


async def main() -> None:
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        await reset_limits()
        admin = await administrator(http)
        people: dict[str, Person] = {}
        for name, role in ROLES.items():
            await reset_limits()  # one address may register only a few people per hour
            people[name] = await (employee(http, admin, role) if role else customer(http, admin))
        await reset_limits()
        eve = await register(http)  # confirms the address in the browser
        token = await link_token(eve.email, "Confirm your address")
        finance = people["finance"]
        accounts = {
            "ana": await funded_account(people["ana"], finance, "9000.00"),
            "ben": await funded_account(people["ben"], finance, "10.00"),
            "cleo": await funded_account(people["cleo"], finance, "9000.00"),
            "dora": await funded_account(people["dora"], finance, "50.00"),
        }
        numbers = {
            n: (await people[n].get(f"/api/v1/accounts/{a}")).json()["account_number"] for n, a in accounts.items()
        }
    await reset_limits()
    print(
        json.dumps(
            {
                "people": {n: {"email": p.email, "password": p.password, "id": p.id} for n, p in people.items()},
                "eve": {"email": eve.email, "password": eve.password, "token": token},
                "discrepancy": invented_discrepancy(),
                "accounts": accounts,
                "numbers": numbers,
            }
        )
    )


asyncio.run(main())
