"""Calls between services, limits and local secrets."""

import asyncio
import contextlib
import stat
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dtps_kit import local_secrets
from dtps_kit.auth import RemoteKeys
from dtps_kit.context import NetworkCallInTransaction, in_transaction
from dtps_kit.errors import ApiError
from dtps_kit.http import CircuitBreaker, Refused, ServiceClient, ServiceTokens, UnknownOutcome
from dtps_kit.ratelimit import RateLimiter
from dtps_kit.settings import Settings
from prometheus_client import REGISTRY
from redis.asyncio import Redis

type Answer = Callable[[httpx.Request], httpx.Response]


def client_for(answer: Answer, requests: list[httpx.Request]) -> ServiceClient:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/internal/v1/service-token":
            return httpx.Response(200, json={"access_token": "token", "expires_in": 300})
        requests.append(request)
        return answer(request)

    connection = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    settings = Settings.model_validate({"environment": "ci", "database_url": "postgresql://unused"})
    return ServiceClient("ledger-service", "http://ledger", ServiceTokens(settings, connection), connection)


async def test_failed_call_is_repeated_and_then_unknown() -> None:
    seen: list[httpx.Request] = []
    client = client_for(lambda _: httpx.Response(503), seen)
    with pytest.raises(UnknownOutcome):
        await client.call("POST", "/x", "ledger:hold", attempts=3)
    assert len(seen) == 3
    assert {r.headers["authorization"] for r in seen} == {"Bearer token"}
    assert len({r.headers["x-correlation-id"] for r in seen}) == 1


async def test_definite_refusal_is_not_repeated() -> None:
    seen: list[httpx.Request] = []
    client = client_for(lambda _: httpx.Response(422, json={"code": "VALIDATION_ERROR"}), seen)
    with pytest.raises(Refused, match="422 VALIDATION_ERROR"):
        await client.call("POST", "/x", "ledger:hold")
    assert len(seen) == 1


async def test_second_attempt_can_succeed() -> None:
    seen: list[httpx.Request] = []
    client = client_for(lambda _: httpx.Response(200 if len(seen) > 1 else 500, json={"result": "ok"}), seen)
    assert await client.call("POST", "/x", "ledger:hold") == {"result": "ok"}


async def test_no_call_while_a_transaction_is_open() -> None:
    seen: list[httpx.Request] = []
    token = in_transaction.set(True)
    try:
        with pytest.raises(NetworkCallInTransaction):
            await client_for(lambda _: httpx.Response(200), seen).call("GET", "/x", "ledger:hold")
    finally:
        in_transaction.reset(token)
    assert seen == []


def test_circuit_breaker_opens_tries_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr("dtps_kit.http.time.monotonic", lambda: now[0])
    breaker = CircuitBreaker(window=10, minimum=4, cooldown=15)
    for ok in (True, True, False, False):
        assert breaker.allow()
        breaker.record(ok)
    assert not breaker.allow()
    now[0] += 15
    assert [breaker.allow() for _ in range(4)] == [True, True, True, False], "three trials"
    breaker.record(False)
    assert not breaker.allow(), "a failed trial starts the waiting time again"
    now[0] += 15
    assert breaker.allow()
    breaker.record(True)
    assert all(breaker.allow() for _ in range(10))


def test_trials_that_never_end_do_not_keep_the_circuit_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cancelled call reports nothing. Three of them once kept a circuit open until the next restart."""
    now = [100.0]
    monkeypatch.setattr("dtps_kit.http.time.monotonic", lambda: now[0])
    breaker = CircuitBreaker(window=10, minimum=1, cooldown=15, name="test")
    breaker.record(False)
    assert REGISTRY.get_sample_value("circuit_breaker_open", {"service": "test"}) == 1
    now[0] += 15
    assert [breaker.allow() for _ in range(4)] == [True, True, True, False]
    now[0] += 14
    assert not breaker.allow()
    now[0] += 1
    assert breaker.allow(), "nobody reported a result, so it tries again"
    breaker.record(True)
    assert REGISTRY.get_sample_value("circuit_breaker_open", {"service": "test"}) == 0


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    connection: Redis = Redis.from_url("redis://redis:6379/0")
    yield connection
    await connection.aclose()


async def allowed(limiter: RateLimiter, subject: str, calls: int, count: int) -> int:
    async def one() -> bool:
        try:
            await limiter.check("test", subject, count, 60)
        except ApiError as error:
            return not (error.status == 429 and error.retry_after)
        return True

    return sum(await asyncio.gather(*(one() for _ in range(calls))))


@pytest.mark.docker
async def test_limit_holds_across_replicas(redis: Redis) -> None:
    subject = uuid4().hex
    replicas = RateLimiter(redis), RateLimiter(redis)
    assert sum(await asyncio.gather(*(allowed(r, subject, 40, 10) for r in replicas))) == 10


async def test_limit_is_stricter_without_redis() -> None:
    down: Redis = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    assert await allowed(RateLimiter(down), "x", 20, 10) == 5
    await down.aclose()


def test_local_secrets_are_kept_and_separated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("dtps_kit.local_secrets.os.chown", lambda *_: None)
    local_secrets.create(tmp_path)

    def read() -> dict[str, Any]:
        return {str(p.relative_to(tmp_path)): p.read_text("utf-8") for p in tmp_path.rglob("*") if p.is_file()}

    first = read()
    local_secrets.create(tmp_path)
    assert read() == first
    assert "account_owner" in first["account-setup/dtps_migration_url"]
    owner_password = first["vault/account_owner"]
    assert not any(owner_password in v for k, v in first.items() if k.startswith(("account/", "ledger", "identity")))
    assert stat.S_IMODE((tmp_path / "account/dtps_database_url").stat().st_mode) == 0o400


def test_rotation_changes_what_it_should_and_nothing_else(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("dtps_kit.local_secrets.os.chown", lambda *_: None)

    def read() -> dict[str, str]:
        return {p.relative_to(tmp_path).as_posix(): p.read_text("utf-8") for p in tmp_path.rglob("*") if p.is_file()}

    def changed(before: dict[str, str]) -> set[str]:
        after = read()
        return {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}

    local_secrets.main([str(tmp_path)])
    first = read()
    signing, second = (
        {"identity/dtps_signing_key", "identity-setup/dtps_signing_key"},
        "identity/dtps_second_public_key",
    )
    local_secrets.main(["rotate", str(tmp_path), "signing-key", "publish"])
    assert changed(first) == {second, "vault/next_signing_key"}, "it still signs with the old key"
    published = read()
    assert "PRIVATE" not in published[second]
    local_secrets.main(["rotate", str(tmp_path), "signing-key", "switch"])
    switched = read()
    assert {switched[k] for k in signing} == {published["vault/next_signing_key"]}
    assert "vault/next_signing_key" not in switched
    assert switched[second] != published[second], "now the old key is the second one"
    local_secrets.main(["rotate", str(tmp_path), "signing-key", "leaked"])
    assert second not in read()
    assert not {read()[k] for k in signing} & {
        first["identity/dtps_signing_key"],
        switched["identity/dtps_signing_key"],
    }

    third = read()
    local_secrets.main(["rotate", str(tmp_path), "passwords"])
    kept = {"postgres/password", "bootstrap/admin_url", "identity-setup/dtps_admin_password"} | signing
    assert changed(third) == third.keys() - kept
    with pytest.raises(SystemExit):
        local_secrets.main(["rotate", str(tmp_path), "everything"])


async def test_a_withdrawn_key_stops_working_and_an_outage_of_identity_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, up = [1000.0], [True]
    monkeypatch.setattr("dtps_kit.auth.time.monotonic", lambda: now[0])
    key = Ed25519PrivateKey.generate().public_key()
    published = [jwt.algorithms.OKPAlgorithm.to_jwk(key, as_dict=True) | {"kid": k} for k in ("old", "new")]
    asked = []

    def identity(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json={"keys": published}) if up[0] else httpx.Response(503)

    async with httpx.AsyncClient(transport=httpx.MockTransport(identity)) as http:
        keys = RemoteKeys("http://identity:8000", http)
        assert await keys.key("old")
        assert await keys.key("old")
        assert len(asked) == 1, "a known key is not asked for each time"
        up[0] = False
        now[0] += 400
        assert await keys.key("old"), "Identity is down, so what is known still counts"
        assert await keys.key("old")
        assert len(asked) == 2, "and not every request waits for Identity"
        up[0] = True
        published.pop(0)
        now[0] += 400
        assert await keys.key("old") is None, "it was withdrawn"
        assert await keys.key("new")


async def test_calls_that_took_too_long_leave_no_trace_in_the_connection_pool() -> None:
    """In a load of three hours, cut-off calls used up all connections, and no call got out until a restart."""
    slow = asyncio.Event()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
            while True:
                await reader.readuntil(b"\r\n\r\n")
                if slow.is_set():
                    await asyncio.sleep(3)
                writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\n{}")
                await writer.drain()
        writer.close()

    class Tokens(ServiceTokens):
        async def get(self, audience: str, scope: str) -> str:
            return "token"

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    settings = Settings.model_validate({"environment": "ci", "database_url": "postgresql://unused"})
    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=4)) as http:
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"

        def client() -> ServiceClient:  # a new one each time, because its circuit breaker is not the question here
            return ServiceClient("ledger-service", url, Tokens(settings, http), http)

        slow.set()
        calls = [client().call("GET", "/x", "ledger:hold", within=0.3, attempts=1) for _ in range(40)]
        assert all(isinstance(r, UnknownOutcome) for r in await asyncio.gather(*calls, return_exceptions=True))
        slow.clear()
        for _ in range(8):
            assert await client().call("GET", "/x", "ledger:hold", within=5, attempts=1) == {}
    server.close()
