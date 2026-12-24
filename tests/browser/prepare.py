"""Creates people for one browser run, as JSON. Browsers can read neither secrets nor the test mail server."""

import asyncio
import json

import httpx
from e2e.client import GATEWAY, Person, administrator, customer, employee, funded_account, reset_limits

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
}


async def main() -> None:
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        await reset_limits()
        admin = await administrator(http)
        people: dict[str, Person] = {}
        for name, role in ROLES.items():
            await reset_limits()  # one address may register only a few people per hour
            people[name] = await (employee(http, admin, role) if role else customer(http, admin))
        finance = people["finance"]
        accounts = {
            "ana": await funded_account(people["ana"], finance, "9000.00"),
            "ben": await funded_account(people["ben"], finance, "10.00"),
            "cleo": await funded_account(people["cleo"], finance, "9000.00"),
        }
        numbers = {
            n: (await people[n].get(f"/api/v1/accounts/{a}")).json()["account_number"] for n, a in accounts.items()
        }
    await reset_limits()
    print(
        json.dumps(
            {
                "people": {n: {"email": p.email, "password": p.password, "id": p.id} for n, p in people.items()},
                "accounts": accounts,
                "numbers": numbers,
            }
        )
    )


asyncio.run(main())
