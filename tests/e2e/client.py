"""Acts as people who use the running stack through the gateway."""

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from redis.asyncio import Redis

GATEWAY = os.environ.get("DTPS_GATEWAY", "http://gateway:8080")
SECRETS = Path(os.environ.get("DTPS_ALL_SECRETS", "/secrets"))
ORIGIN = "http://localhost:8080"
PASSWORD = "violet-Harbour-93-lamp"


async def reset_limits() -> None:
    """All tests share one address, so limits of an earlier run would stop them."""
    redis: Redis = Redis.from_url("redis://redis:6379/0")
    async for key in redis.scan_iter("rate:*"):
        await redis.delete(key)
    await redis.aclose()


async def until[T](check: Callable[[], Awaitable[T | None]], seconds: float = 20) -> T:
    async with asyncio.timeout(seconds):
        while True:
            if (result := await check()) is not None:
                return result
            await asyncio.sleep(0.1)


@dataclass
class Person:
    http: httpx.AsyncClient
    email: str
    password: str
    headers: dict[str, str] = field(default_factory=dict)
    id: str = ""

    async def login(self) -> httpx.Response:
        body = {"email": self.email, "password": self.password}
        response = await self.http.post("/api/v1/auth/login", json=body)
        if response.status_code == 200:
            self.headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
            self.id = (await self.get("/api/v1/users/me")).json()["id"]
        return response

    async def get(self, path: str, **params: Any) -> httpx.Response:
        return await self.http.get(path, params=params, headers=self.headers)

    async def post(self, path: str, body: Any = None, **headers: str) -> httpx.Response:
        return await self.http.post(path, json=body, headers=self.headers | headers)

    async def open_account(self, key: str | None = None, **headers: str) -> dict[str, Any]:
        body = {"type": "CHECKING", "currency": "USD", "display_name": "Main"}
        given = {"Idempotency-Key": key or uuid.uuid4().hex} | headers

        async def attempt() -> dict[str, Any] | None:
            response = await self.post("/api/v1/accounts", body, **given)
            # 503 for a moment after registration, until the account service knows the user
            if response.status_code == 503:
                return None
            assert response.status_code == 201, response.text
            return dict(response.json())

        return await until(attempt)

    async def wait_for_status(self, account: str, status: str, seconds: float = 20) -> dict[str, Any]:
        async def check() -> dict[str, Any] | None:
            response = await self.get(f"/api/v1/accounts/{account}")
            return response.json() if response.status_code == 200 and response.json()["status"] == status else None

        return await until(check, seconds)


async def employee(http: httpx.AsyncClient, admin: Person, role: str) -> Person:
    """A new person with one staff role instead of the customer role."""
    person = await customer(http, admin)
    path = f"/api/v1/admin/users/{person.id}"
    version = (await admin.get(path)).headers["etag"]
    body = {"roles": [role], "reason": "End-to-end test"}
    changed = await http.put(f"{path}/roles", json=body, headers=admin.headers | {"If-Match": version})
    assert changed.status_code == 200, changed.text
    assert (await person.login()).status_code == 200
    return person


async def funded_account(owner: Person, operator: Person, amount: str) -> str:
    account = str((await owner.open_account())["id"])
    await owner.wait_for_status(account, "ACTIVE")
    if amount != "0.00":
        body = {"account_id": account, "amount": amount, "currency": "USD", "reason": "Opening deposit"}
        reference = {"external_reference": uuid.uuid4().hex}
        answer = await operator.post("/api/v1/deposits", body | reference, **{"Idempotency-Key": uuid.uuid4().hex})
        assert answer.status_code == 202, answer.text
        await finished(operator, answer.json()["transaction"]["id"])
    return account


def transfer(source: str, target: str, amount: str) -> dict[str, str]:
    return {"source_account_id": source, "destination_account_id": target, "amount": amount, "currency": "USD"}


async def finished(person: Person, transaction: str, seconds: float = 60) -> dict[str, Any]:
    async def check() -> dict[str, Any] | None:
        response = await person.get(f"/api/v1/transactions/{transaction}")
        final = {"COMPLETED", "REVERSED", "REJECTED", "FAILED", "CANCELLED", "EXPIRED"}
        return response.json() if response.status_code == 200 and response.json()["status"] in final else None

    return await until(check, seconds)


async def service_token(audience: str, scope: str) -> dict[str, str]:
    """Phase 3 builds the Notification Service. Until then the tests ask for links in its name."""
    body = {
        "client_id": "notification-service",
        "client_secret": (SECRETS / "notification/dtps_client_secret").read_text("utf-8"),
        "audience": audience,
        "scopes": [scope],
    }
    async with httpx.AsyncClient(base_url="http://identity:8000") as identity:
        response = await identity.post("/internal/v1/service-token", json=body)
    response.raise_for_status()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def administrator(http: httpx.AsyncClient) -> Person:
    admin = Person(http, "admin@dtps.local", (SECRETS / "identity-setup/dtps_admin_password").read_text("utf-8"))
    assert (await admin.login()).status_code == 200
    return admin


async def register(http: httpx.AsyncClient) -> Person:
    person = Person(http, f"user-{uuid.uuid4().hex[:12]}@example.com", PASSWORD)
    body = {"email": person.email, "full_name": "Ana Lopez", "password": person.password}
    response = await http.post("/api/v1/users", json=body)
    assert response.status_code == 202, response.text
    return person


async def customer(http: httpx.AsyncClient, admin: Person) -> Person:
    """UC-01: register, open the link, log in."""
    person = await register(http)
    assert (await person.login()).json()["code"] == "EMAIL_NOT_VERIFIED"
    found = await admin.get("/api/v1/admin/users", email=person.email)
    user = found.json()["items"][0]["id"]
    async with httpx.AsyncClient(base_url="http://identity:8000") as identity:
        made = await identity.post(
            f"/internal/v1/users/{user}/action-tokens",
            json={"purpose": "VERIFY_EMAIL"},
            headers=await service_token("identity-service", "identity:action-token"),
        )
    verified = await http.post("/api/v1/auth/verify-email", json={"token": made.json()["token"]})
    assert verified.status_code == 204, verified.text
    assert (await person.login()).status_code == 200
    return person
