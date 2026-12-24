"""Signs in a person with every role, and writes the sign-in for the attack scan. Run by scripts/attack.sh."""
# ruff: noqa: S101

import asyncio
import sys
from pathlib import Path

import httpx
from dtps_kit.auth import ROLES
from e2e.client import GATEWAY, administrator, customer, employee, funded_account, reset_limits


async def main(folder: Path) -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        admin = await administrator(http)
        attacker = await customer(http, admin)
        await funded_account(attacker, await employee(http, admin, "FINANCE"), "1000.00")
        path = f"/api/v1/admin/users/{attacker.id}"
        version = {"If-Match": (await admin.get(path)).headers["etag"]}
        body = {"roles": sorted(ROLES), "reason": "Attack scan"}
        answer = await http.put(f"{path}/roles", json=body, headers=admin.headers | version)
        assert answer.status_code == 200, answer.text
        assert (await attacker.login()).status_code == 200
    (folder / "header").write_text(attacker.headers["Authorization"], "utf-8")


asyncio.run(main(Path(sys.argv[1])))
