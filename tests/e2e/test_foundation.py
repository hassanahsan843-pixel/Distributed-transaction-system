"""Gate G1 through the gateway: UC-01, UC-02, UC-10, tracing and the outer defences. Run with scripts/e2e.sh."""

import asyncio
import os
import socket
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from e2e.client import GATEWAY, ORIGIN, Person, administrator, customer, reset_limits

pytestmark = pytest.mark.e2e


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as client:
        yield client


@pytest.fixture
async def admin(http: httpx.AsyncClient) -> Person:
    return await administrator(http)


@pytest.fixture
async def ana(http: httpx.AsyncClient, admin: Person) -> Person:
    return await customer(http, admin)


async def test_session_through_the_gateway(http: httpx.AsyncClient, ana: Person) -> None:
    response = await ana.login()
    token = response.cookies["dtps_refresh"]
    http.cookies.clear()
    headers = {"Cookie": f"dtps_refresh={token}", "Origin": ORIGIN}
    renewed = await http.post("/api/v1/auth/refresh", headers=headers)
    assert renewed.status_code == 200
    http.cookies.clear()
    assert (await ana.post("/api/v1/auth/logout-all")).status_code == 204
    assert (await ana.get("/api/v1/users/me")).status_code == 401


async def test_account_opening(ana: Person, admin: Person, http: httpx.AsyncClient) -> None:
    key = uuid.uuid4().hex
    first = await ana.open_account(key)
    assert first["status"] == "PENDING_ACTIVATION"
    assert await ana.open_account(key) == first
    await ana.wait_for_status(first["id"], "ACTIVE")
    balance = (await ana.get(f"/api/v1/accounts/{first['id']}/balance")).json()
    assert (balance["posted"], balance["available"]) == ("0.00", "0.00")

    ben = await customer(http, admin)
    for path in ("", "/balance", "/history"):
        assert (await ben.get(f"/api/v1/accounts/{first['id']}{path}")).status_code == 404
    found = await ben.post("/api/v1/accounts/lookup", {"account_number": first["account_number"]})
    assert found.json() == {"account_id": first["id"], "masked_name": "A*** L***", "currency": "USD"}


async def test_suspension_and_closing(ana: Person, admin: Person) -> None:
    account = (await ana.open_account())["id"]
    await ana.wait_for_status(account, "ACTIVE")
    path = f"/api/v1/admin/accounts/{account}"
    reason = {"reason": "Suspicious activity"}
    assert (await ana.post(f"{path}/suspend", reason)).status_code == 403
    assert (await admin.post(f"{path}/suspend", reason)).json()["status"] == "SUSPENDED"
    assert (await ana.post(f"/api/v1/accounts/{account}/close", reason)).status_code == 409
    assert (await admin.post(f"{path}/reactivate", reason)).json()["status"] == "ACTIVE"
    closed = await ana.post(f"/api/v1/accounts/{account}/close", {"reason": "No longer needed"})
    assert closed.json()["status"] == "CLOSED", closed.text
    history = (await admin.get(f"/api/v1/accounts/{account}/history")).json()["items"]
    assert [h["new_value"]["status"] for h in history] == [
        "CLOSED",
        "ACTIVE",
        "SUSPENDED",
        "ACTIVE",
        "PENDING_ACTIVATION",
    ]


async def test_suspended_user_is_stopped_everywhere(ana: Person, admin: Person) -> None:
    await ana.open_account()
    suspended = await admin.post(f"/api/v1/admin/users/{ana.id}/suspend", {"reason": "Fraud"})
    assert suspended.status_code == 200
    assert (await ana.get("/api/v1/accounts")).status_code == 401
    assert (await ana.login()).json()["code"] == "USER_SUSPENDED"


def raw(path: str, headers: str = "") -> int:
    """Send the path exactly as written, because HTTP clients clean it up."""
    host, port = GATEWAY.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port)), 5) as connection:
        connection.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n{headers}\r\n".encode())
        return int(connection.recv(64).split()[1])


async def test_gateway_hides_everything_internal(ana: Person, http: httpx.AsyncClient) -> None:
    token = f"Authorization: {ana.headers['Authorization']}\r\n"
    hidden = [
        "/internal/v1/sessions/0197a3c2-7d0e-7c55-9c0e-2f1b7a4f9d10",
        "/internal/v1/service-token",
        "/api/v1/../../internal/v1/service-token",
        "/api/v1/users/..%2f..%2f..%2finternal/v1/service-token",
        "/api/v1/users/%2e%2e/%2e%2e/%2e%2e/internal/v1/service-token",
        "/api/v1//../../internal/v1/service-token",
        "/metrics",
        "/health/ready",
        "/.well-known/jwks.json",
        "/api/v1/unknown",
    ]
    answers = {path: await asyncio.to_thread(raw, path, token) for path in hidden}
    assert all(status in {400, 404} for status in answers.values()), answers
    # Every other path is a page of the web application, which holds no data
    pages = [await http.get(path) for path in ("/", "/healthz", "/no-such-page")]
    assert [page.status_code for page in pages] == [200, 200, 200]
    assert all("<div id=" in page.text for page in (pages[0], pages[2]))

    missing = await http.get("/api/v1/accounts")
    assert (missing.status_code, missing.json()["code"]) == (401, "UNAUTHORIZED")
    assert missing.headers["content-type"] == "application/problem+json"
    unknown = await ana.get("/api/v1/unknown")
    assert (unknown.status_code, unknown.json()["code"]) == (404, "NOT_FOUND")
    assert await asyncio.to_thread(raw, "/api/v1/users/me", token + "X_Client_IP: 1.1.1.1\r\n") == 400


async def test_client_cannot_choose_its_address(http: httpx.AsyncClient) -> None:
    """Otherwise the login limit could be avoided with a new address for each attempt."""
    body = {"email": "nobody@example.com", "password": "x" * 12}
    codes = []
    for i in range(7):
        headers = {"X-Client-IP": f"9.9.9.{i}", "X-Forwarded-For": f"8.8.8.{i}"}
        codes.append((await http.post("/api/v1/auth/login", json=body, headers=headers)).status_code)
    assert codes == [401] * 5 + [429] * 2


def flood(count: int) -> list[int]:
    """Requests one after another on one connection, without the cost of an HTTP library."""
    host, port = GATEWAY.removeprefix("http://").split(":")
    codes = []
    with socket.create_connection((host, int(port)), 20) as connection, connection.makefile("rb") as answers:
        for _ in range(count):
            connection.sendall(b"GET /api/v1/health HTTP/1.1\r\nHost: x\r\n\r\n")
            codes.append(int(answers.readline().split()[1]))
            length = 0
            while (line := answers.readline()) != b"\r\n":
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":")[1])
            answers.read(length)
    return codes


async def test_flood_from_one_address_is_limited(http: httpx.AsyncClient) -> None:
    started = time.monotonic()
    parts = await asyncio.gather(*(asyncio.to_thread(flood, 200) for _ in range(20)))
    seconds = time.monotonic() - started
    codes = [code for part in parts for code in part]
    assert set(codes) == {200, 429}
    # A burst of 200, and 100 more each second. Each gateway counts for itself
    assert codes.count(200) <= int(os.environ.get("DTPS_GATEWAYS", "1")) * (200 + 100 * (seconds + 1))
    refused = [r for r in [await http.get("/api/v1/health") for _ in range(5)] if r.status_code == 429]
    assert all(r.json()["code"] == "RATE_LIMITED" and r.headers["retry-after"] == "1" for r in refused)
    await asyncio.sleep(2.5)
    assert (await http.get("/api/v1/health")).status_code == 200


@pytest.mark.skipif(not os.environ.get("DTPS_TEMPO"), reason="needs the profile `obs`")
async def test_one_trace_covers_account_kafka_and_ledger(ana: Person) -> None:
    trace = uuid.uuid4().hex
    account = await ana.open_account(traceparent=f"00-{trace}-{uuid.uuid4().hex[:16]}-01")
    await ana.wait_for_status(account["id"], "ACTIVE")

    expected = {
        ("account-service", "POST /api/v1/accounts"),
        ("ledger-service", "consume dtps.account.events.v1"),
        ("account-service", "consume dtps.ledger.events.v1"),
    }
    found: set[tuple[str, str]] = set()
    answer = ""
    for _ in range(45):
        async with httpx.AsyncClient() as tempo:
            response = await tempo.get(f"{os.environ['DTPS_TEMPO']}/api/traces/{trace}")
        answer = response.text
        if response.status_code == 200:
            found = service_spans(response.json())
        if expected <= found:
            return
        await asyncio.sleep(1)
    pytest.fail(f"found {found}, last answer {answer[:300]}")


def service_spans(trace: dict[str, Any]) -> set[tuple[str, str]]:
    found = set()
    for batch in trace.get("batches") or trace.get("resourceSpans") or []:
        attributes = {a["key"]: a["value"].get("stringValue") for a in batch["resource"]["attributes"]}
        found |= {(str(attributes["service.name"]), s["name"]) for scope in batch["scopeSpans"] for s in scope["spans"]}
    return found


@pytest.mark.skipif(not os.environ.get("DTPS_TEMPO"), reason="needs the profile `obs`")
async def test_a_request_is_found_in_the_collected_logs(ana: Person) -> None:
    """Loki finds a request by its correlation identifier, and no line repeats what a person entered."""
    name = f"Private {uuid.uuid4().hex}"
    body = {"type": "CHECKING", "currency": "USD", "display_name": name}
    response = await ana.post("/api/v1/accounts", body, **{"Idempotency-Key": uuid.uuid4().hex})
    assert response.status_code in {201, 202}, response.text
    correlation = response.headers["x-correlation-id"]
    query = {"query": f'{{service_name=~".+"}} |= "{correlation}"', "since": "10m"}
    found: dict[str, list[str]] = {}
    for _ in range(45):
        async with httpx.AsyncClient() as loki:
            answer = await loki.get("http://loki:3100/loki/api/v1/query_range", params=query)
        assert answer.status_code == 200, answer.text
        for stream in answer.json()["data"]["result"]:
            found[stream["stream"]["service_name"]] = [line for _, line in stream["values"]]
        if "account-service" in found:
            break
        await asyncio.sleep(1)
    assert "account-service" in found, f"found lines of {set(found)}"
    assert name not in str(found)
    assert ana.email not in str(found)
