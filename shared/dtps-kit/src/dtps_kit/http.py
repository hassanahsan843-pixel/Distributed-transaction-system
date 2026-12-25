"""Calls to other services: time limits, bounded retries, circuit breaker, service tokens (Blueprint 6.11)."""

import asyncio
import random
import time
from collections import deque
from typing import Any

import httpx
from prometheus_client import Gauge

from dtps_kit.context import correlation_id, forbid_open_transaction
from dtps_kit.settings import Settings


class UnknownOutcome(Exception):
    """No definite answer. The call may or may not have had an effect, so it is never treated as failed."""


class Refused(Exception):
    """The other service gave a definite 4xx answer."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"{status} {code}")
        self.status, self.code = status, code


OPEN = Gauge("circuit_breaker_open", "1 while calls to this service are not tried", ["service"])


class CircuitBreaker:
    def __init__(self, window: float = 10, minimum: int = 20, cooldown: float = 15, name: str = "") -> None:
        self._open = OPEN.labels(name)
        self._window, self._minimum, self._cooldown = window, minimum, cooldown
        self._calls: deque[tuple[float, bool]] = deque()
        self._opened_at: float | None = None
        self._trials, self._tried_at = 0, 0.0

    def allow(self) -> bool:
        if self._opened_at is None:
            return True
        now = time.monotonic()
        if now - self._opened_at < self._cooldown:
            return False
        if self._trials >= 3:
            if now - self._tried_at < self._cooldown:
                return False
            self._trials = 0  # all three were cancelled, and a cancelled call reports nothing
        self._trials, self._tried_at = self._trials + 1, now
        return True

    def record(self, ok: bool) -> None:
        now = time.monotonic()
        if self._opened_at is not None:
            # One failed trial opens it again, one success closes it
            self._opened_at, self._trials = (None if ok else now), 0
            self._open.set(not ok)
            self._calls.clear()
            return
        self._calls.append((now, ok))
        while self._calls and self._calls[0][0] < now - self._window:
            self._calls.popleft()
        failures = sum(not good for _, good in self._calls)
        if len(self._calls) >= self._minimum and failures * 2 >= len(self._calls):
            self._opened_at, self._trials = now, 0
            self._open.set(1)


class ServiceTokens:
    """Gets and caches tokens for calling one other service."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self._settings, self._client = settings, client
        self._cache: dict[tuple[str, str], tuple[str, float]] = {}
        self._lock = asyncio.Lock()

    async def get(self, audience: str, scope: str) -> str:
        async with self._lock:
            token, expires = self._cache.get((audience, scope), ("", 0.0))
            if time.monotonic() < expires - 30:
                return token
            try:
                response = await self._client.post(
                    f"{self._settings.identity_url}/internal/v1/service-token",
                    json={
                        "client_id": self._settings.client_id,
                        "client_secret": self._settings.client_secret.get_secret_value(),
                        "audience": audience,
                        "scopes": [scope],
                    },
                    timeout=1,
                )
                response.raise_for_status()
                body = response.json()
            except httpx.HTTPError as error:
                if token and time.monotonic() < expires:
                    return token
                raise UnknownOutcome("no service token") from error
            self._cache[audience, scope] = (body["access_token"], time.monotonic() + body["expires_in"])
            return str(body["access_token"])


class ServiceClient:
    """Use only for calls that are safe to repeat."""

    def __init__(self, audience: str, base_url: str, tokens: ServiceTokens, http: httpx.AsyncClient) -> None:
        self._audience, self._base, self._tokens, self._http = audience, base_url.rstrip("/"), tokens, http
        self._breaker = CircuitBreaker(name=audience)

    async def call(
        self, method: str, path: str, scope: str, json: Any = None, within: float = 2, attempts: int = 2
    ) -> Any:
        forbid_open_transaction()
        for attempt in range(1, attempts + 1):
            if not self._breaker.allow():
                raise UnknownOutcome(f"{self._audience}: circuit is open")
            try:
                headers = {
                    "Authorization": f"Bearer {await self._tokens.get(self._audience, scope)}",
                    "X-Correlation-ID": str(correlation_id()),
                    "X-DTPS-Service": self._audience,
                }
                # Never `asyncio.timeout` here. A call that is cut off from outside keeps its place in the connection
                # pool for ever, and after some of them no call gets out any more
                limit = httpx.Timeout(within, connect=within / 4, pool=within / 4)
                response = await self._http.request(
                    method, self._base + path, json=json, headers=headers, timeout=limit
                )
            except (httpx.HTTPError, UnknownOutcome) as error:
                failure: Exception = error
            else:
                if response.status_code < 400:
                    self._breaker.record(True)
                    return response.json() if response.content else None
                if response.status_code < 500 and response.status_code != 429:
                    self._breaker.record(True)
                    try:
                        code = str(response.json().get("code", "UNKNOWN"))
                    except ValueError:
                        code = "UNKNOWN"
                    raise Refused(response.status_code, code)
                failure = UnknownOutcome(f"status {response.status_code}")
            self._breaker.record(False)
            if attempt == attempts:
                raise UnknownOutcome(f"{self._audience}: {type(failure).__name__}") from failure
            await asyncio.sleep(random.uniform(0, 0.1 * 2**attempt))  # noqa: S311
        raise AssertionError("unreachable")
