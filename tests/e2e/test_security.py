"""Attacks on the running system through the gateway. The names of the threats are in docs/threat-model."""

import re
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from dtps_kit.auth import CUSTOMER, PERMISSIONS
from e2e.client import (
    GATEWAY,
    Person,
    administrator,
    customer,
    employee,
    finished,
    funded_account,
    reset_limits,
    transfer,
    until,
)

pytestmark = pytest.mark.e2e
CONTRACTS = Path(__file__).resolve().parents[2] / "shared/api-contracts"
PERIOD = {"period_from": "2026-01-01", "period_to": "2026-01-31", "format": "CSV"}
WRITES = {"post", "put", "patch"}


def routes_of_customers() -> list[tuple[str, str]]:
    """Every public route with the identifier of an object that a customer may use."""
    found = []
    for path in sorted(CONTRACTS.glob("*.yaml")):
        for route, operations in (yaml.safe_load(path.read_text("utf-8")).get("paths") or {}).items():
            for method in sorted({"get", "delete", *WRITES} & operations.keys()):
                permission = operations[method]["x-permission"]
                if "{" in route and route.startswith("/api/") and CUSTOMER in PERMISSIONS.get(permission, ()):
                    found.append((method, route))
    return found


async def test_t07_nobody_reaches_the_objects_of_another_customer() -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        admin = await administrator(http)
        ana, eve = await customer(http, admin), await customer(http, admin)
        finance = await employee(http, admin, "FINANCE")
        a, b = await funded_account(ana, finance, "20.00"), await funded_account(ana, finance, "0.00")
        sent = await ana.post("/api/v1/transactions", transfer(a, b, "1.00"), **{"Idempotency-Key": uuid.uuid4().hex})
        transaction = (await finished(ana, sent.json()["id"]))["id"]
        report = await ana.post(
            f"/api/v1/accounts/{a}/statements",
            PERIOD,
            **{"Idempotency-Key": uuid.uuid4().hex},
        )
        assert report.status_code == 202, report.text

        async def message() -> str | None:
            items = (await ana.get("/api/v1/notifications")).json()["items"]
            return str(items[0]["id"]) if items else None

        objects = {
            "account_id": a,
            "transaction_id": transaction,
            "report_id": report.json()["id"],
            "notification_id": await until(message, 40),
        }
        bodies: dict[str, Any] = {"statements": PERIOD}
        routes = routes_of_customers()
        assert len(routes) >= 9

        async def ask(person: Person, method: str, route: str) -> httpx.Response:
            url = re.sub(r"\{(\w+)\}", lambda m: objects[m[1]], route)
            body = bodies.get(route.rsplit("/", 1)[1], {"reason": "Mine"}) if method in WRITES else None
            headers = person.headers | {"Idempotency-Key": uuid.uuid4().hex}
            return await http.request(method, url, json=body, headers=headers)

        for method, route in routes:
            stranger = await ask(eve, method, route)
            assert stranger.status_code == 404, f"{method} {route}: {stranger.status_code} {stranger.text}"
            assert ana.email not in stranger.text
        for method, route in routes:
            if method == "get":  # otherwise a 404 above would prove nothing
                assert (await ask(ana, method, route)).status_code == 200, f"{method} {route} for the owner"

        # Paying from the account of somebody else
        theft = transfer(a, await funded_account(eve, finance, "0.00"), "1.00")
        answer = await eve.post("/api/v1/transactions", theft, **{"Idempotency-Key": uuid.uuid4().hex})
        assert answer.status_code == 404, answer.text


async def test_t10_large_requests_are_refused() -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        admin = await administrator(http)
        ana = await customer(http, admin)
        large = {"description": "x" * 100_000}
        for path in ("/api/v1/transactions", "/api/v1/accounts"):
            answer = await ana.post(path, large, **{"Idempotency-Key": uuid.uuid4().hex})
            assert answer.status_code == 413, f"{path}: {answer.status_code}"
        assert (await http.post("/api/v1/auth/login", json=large)).status_code == 413
        for limit in ("100000", "0", "-1", "all"):
            for path in ("/api/v1/transactions", "/api/v1/notifications"):
                answer = await ana.get(path, limit=limit)
                assert answer.status_code == 422, f"{path}?limit={limit}: {answer.status_code}"
