"""Creates people for one browser run, as JSON. Browsers can read neither secrets nor the test mail server."""

import asyncio
import json

import httpx
from e2e.client import GATEWAY, administrator, customer, employee, funded_account, reset_limits


async def main() -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        admin = await administrator(http)
        finance = await employee(http, admin, "FINANCE")
        people = {
            "admin": await employee(http, admin, "ADMIN"),
            "admin2": await employee(http, admin, "ADMIN"),
            "finance": finance,
            "finance2": await employee(http, admin, "FINANCE"),
            "risk": await employee(http, admin, "RISK"),
            "auditor": await employee(http, admin, "AUDITOR"),
            "operator": await employee(http, admin, "OPERATOR"),
            "ana": await customer(http, admin),
            "ben": await customer(http, admin),
        }
        accounts = {
            "ana": await funded_account(people["ana"], finance, "9000.00"),
            "ben": await funded_account(people["ben"], finance, "10.00"),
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
