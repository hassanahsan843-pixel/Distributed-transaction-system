"""Acts as people who use the running stack through the gateway."""

import asyncio
import json
import os
import re
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import psycopg
from invariants import check_reporting
from redis.asyncio import Redis

GATEWAY = os.environ.get("DTPS_GATEWAY", "http://gateway:8080")
SECRETS = Path(os.environ.get("DTPS_ALL_SECRETS", "/secrets"))
ORIGIN = os.environ.get("DTPS_ORIGIN", "http://localhost:8080")
PASSWORD = "violet-Harbour-93-lamp"


def redis_url() -> str:
    """The Kubernetes stack has a password for Redis, and the one on a single computer has none."""
    file = SECRETS / "identity/dtps_redis_url"
    return file.read_text("utf-8") if file.exists() else "redis://redis:6379/0"


def kafka() -> dict[str, str]:
    """A connection that may do everything, to send events that no service would send."""
    file = SECRETS / "topics/passwords.json"
    if not file.exists():
        return {"bootstrap.servers": "kafka:9092"}
    password = json.loads(file.read_text("utf-8"))["admin"]
    login = {"sasl.mechanism": "PLAIN", "sasl.username": "admin", "sasl.password": password}
    return {"bootstrap.servers": "kafka:9094", "security.protocol": "SASL_PLAINTEXT"} | login


async def reset_limits() -> None:
    """All tests share one address, so limits of an earlier run would stop them."""
    redis: Redis = Redis.from_url(redis_url())
    async for key in redis.scan_iter("rate:*"):
        await redis.delete(key)
    await redis.aclose()


KILL_NOW, KILLED = Path("/tmp/kill-now"), Path("/tmp/killed")  # noqa: S108  a container of its own


def ready_for_kills() -> None:
    """Tells scripts/e2e.sh that the work is under way. A file, because pytest hides what a test prints."""
    KILL_NOW.touch()


def kill_rounds() -> int:
    """How many rounds of kills scripts/e2e.sh has finished. The work must go on until the last one."""
    return len(KILLED.read_text("utf-8").split()) if KILLED.exists() else 0


def database(service: str) -> str:
    return (SECRETS / f"{service}/dtps_database_url").read_text("utf-8").replace("+psycopg", "")


async def analytics_agree() -> bool | None:
    """For `until`: every transaction has arrived in the read model, and the totals equal a direct count."""
    found = await asyncio.to_thread(check_reporting, database("transaction"), database("reporting"))
    return None if found else True


def frequency_rules(enabled: bool) -> None:
    """Adds a new version of each rule about frequency, which is all that a change of a rule ever is."""
    copy = """INSERT INTO risk_rules (code, version, parameters, action, enabled, created_by)
              SELECT DISTINCT ON (code) code, version + 1, parameters, action, %s, created_by FROM risk_rules
               WHERE code IN ('HIGH_FREQUENCY','EXTREME_FREQUENCY','REPEATED_FAILURES') ORDER BY code, version DESC"""
    with psycopg.connect(database("risk"), autocommit=True) as connection:
        connection.execute(copy, (enabled,))


@contextmanager
def many_transfers_allowed() -> Iterator[None]:
    """A few accounts send hundreds of transfers in these tests, which the rules rightly stop."""
    frequency_rules(False)
    try:
        yield
    finally:
        frequency_rules(True)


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
            try:
                response = await self.post("/api/v1/accounts", body, **given)
            except httpx.TransportError:
                return None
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
    last = ""

    async def check() -> dict[str, Any] | None:
        nonlocal last
        response = await person.get(f"/api/v1/transactions/{transaction}")
        last = response.text
        final = {"COMPLETED", "REVERSED", "REJECTED", "FAILED", "CANCELLED", "EXPIRED"}
        return response.json() if response.status_code == 200 and response.json()["status"] in final else None

    try:
        return await until(check, seconds)
    except TimeoutError:
        raise AssertionError(f"not finished after {seconds} s: {last}") from None


async def mails(address: str, subject: str) -> list[dict[str, Any]]:
    """What the mail server has received for this address."""
    async with httpx.AsyncClient(base_url="http://mail:8025") as mail:
        query = {"query": f'to:"{address}" subject:"{subject}"'}
        found = (await mail.get("/api/v1/search", params=query)).json()["messages"]
        return [(await mail.get(f"/api/v1/message/{m['ID']}")).json() for m in found]


async def link_token(address: str, subject: str) -> str:
    async def check() -> str | None:
        found = await mails(address, subject)
        match = re.search(r"#token=([\w-]+)", found[0]["Text"]) if found else None
        return match[1] if match else None

    return await until(check, 40)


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
    token = await link_token(person.email, "Confirm your address")
    verified = await http.post("/api/v1/auth/verify-email", json={"token": token})
    assert verified.status_code == 204, verified.text
    assert (await person.login()).status_code == 200
    return person
