"""Who is calling, and what may they do. Every route needs a permission (SEC-01 to SEC-03)."""

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from uuid import UUID

import httpx
import jwt
from fastapi import Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from dtps_kit.errors import forbidden, unauthorized, unavailable
from dtps_kit.http import ServiceClient, UnknownOutcome
from dtps_kit.ids import decode
from dtps_kit.ratelimit import RateLimiter

log = logging.getLogger(__name__)
USER_AUDIENCE = "dtps-api"
CUSTOMER, ADMIN, FINANCE, RISK, AUDITOR, OPERATOR = "CUSTOMER", "ADMIN", "FINANCE", "RISK", "AUDITOR", "OPERATOR"
ROLES = frozenset({CUSTOMER, ADMIN, FINANCE, RISK, AUDITOR, OPERATOR})

# SRS 2.2. A permission that is missing here is denied to everyone
PERMISSIONS: dict[str, frozenset[str]] = {
    "self": ROLES,
    "users:read": frozenset({ADMIN}),
    "users:manage": frozenset({ADMIN}),
    "accounts:create": frozenset({CUSTOMER, ADMIN}),
    "accounts:read": frozenset({CUSTOMER, ADMIN, FINANCE, RISK, AUDITOR}),
    "accounts:read-history": frozenset({CUSTOMER, ADMIN, AUDITOR}),
    "accounts:lookup": frozenset({CUSTOMER}),
    "accounts:close": frozenset({CUSTOMER, ADMIN}),
    "accounts:manage": frozenset({ADMIN}),
    "accounts:manage-limits": frozenset({ADMIN}),
    "accounts:approve-limits": frozenset({ADMIN}),
    "transactions:create": frozenset({CUSTOMER}),
    "transactions:read": frozenset({CUSTOMER, ADMIN, FINANCE, RISK, AUDITOR}),
    "transactions:cancel": frozenset({CUSTOMER, ADMIN}),
    "transactions:reverse": frozenset({FINANCE}),
    "transactions:deposit": frozenset({FINANCE}),
    "transactions:adjust": frozenset({FINANCE}),
    "transactions:approve": frozenset({FINANCE}),
    "ledger:read-balance": frozenset({CUSTOMER, ADMIN, FINANCE, RISK, AUDITOR}),
    "ledger:read": frozenset({FINANCE, AUDITOR}),
    "reports:read-balances": frozenset({CUSTOMER, ADMIN, FINANCE, RISK, AUDITOR}),
    "risk:review": frozenset({RISK}),
    "risk:read-models": frozenset({RISK, AUDITOR}),
    "risk:manage-models": frozenset({RISK}),
    "reconciliation:read": frozenset({FINANCE, AUDITOR}),
    "reconciliation:run": frozenset({FINANCE}),
    "reports:statement": frozenset({CUSTOMER, FINANCE}),
    "reports:create": frozenset({FINANCE}),
    "reports:read": frozenset({CUSTOMER, FINANCE}),
    "analytics:read": frozenset({ADMIN, FINANCE, OPERATOR}),
    "audit:read": frozenset({ADMIN, AUDITOR}),
    "dlq:read": frozenset({OPERATOR}),
    "ops:health": frozenset({OPERATOR, ADMIN}),
    "ops:metrics": frozenset({OPERATOR}),
    "dlq:replay": frozenset({OPERATOR}),
}
# If Redis is down, these may continue without a session check. Everything else asks Identity
LOW_RISK = frozenset({"self", "accounts:read", "accounts:read-history", "ledger:read-balance", "transactions:read"})


@dataclass(frozen=True)
class Principal:
    kind: Literal["USER", "SERVICE"]
    user_id: UUID | None = None
    session_id: UUID | None = None
    roles: frozenset[str] = frozenset()
    service: str | None = None
    scopes: frozenset[str] = frozenset()

    @property
    def uid(self) -> UUID:
        if self.user_id is None:
            raise unauthorized()
        return self.user_id

    def sees_all(self, permission: str) -> bool:
        """True when a staff role, not only the customer role, grants the permission."""
        return bool((self.roles - {CUSTOMER}) & PERMISSIONS[permission])


class KeySource(Protocol):
    async def key(self, kid: str) -> Any: ...


class RemoteKeys:
    """Public keys from Identity. Known ones outlive an outage of it, and end soon after it withdraws them."""

    AGAIN = 300.0

    def __init__(self, url: str, http: httpx.AsyncClient) -> None:
        self._url, self._http = f"{url.rstrip('/')}/.well-known/jwks.json", http
        self._keys: dict[str, Any] = {}
        self._checked = self._tried = float("-inf")

    async def key(self, kid: str) -> Any:
        now = time.monotonic()
        known = kid in self._keys
        if now - self._checked > (self.AGAIN if known else 5) and not (known and now - self._tried < 10):
            self._tried = now  # while Identity is down, only one request in ten seconds waits for it
            try:
                response = await self._http.get(self._url, timeout=1)
                response.raise_for_status()
                self._keys = {k["kid"]: jwt.PyJWK(k, algorithm="EdDSA").key for k in response.json()["keys"]}
                self._checked = time.monotonic()
            except (httpx.HTTPError, ValueError, KeyError, jwt.PyJWTError) as error:
                if not known:
                    raise unavailable("Sign-in cannot be verified at the moment") from error
        return self._keys.get(kid)


@dataclass
class Security:
    service: str
    issuer: str
    keys: KeySource
    redis: Redis
    identity: ServiceClient | None = None
    limiter: RateLimiter | None = None
    local_session_check: Callable[[UUID], Awaitable[bool]] | None = None
    requests_per_minute: int = 300
    _algorithms: list[str] = field(default_factory=lambda: ["EdDSA"])

    async def _claims(self, request: Request, audience: str) -> dict[str, Any]:
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise unauthorized()
        try:
            key = await self.keys.key(str(jwt.get_unverified_header(token).get("kid", "")))
            if key is None:
                raise unauthorized("The token is not valid")
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=self._algorithms,
                audience=audience,
                issuer=self.issuer,
                options={"require": ["exp", "iat", "sub", "aud", "iss"]},
            )
        except jwt.PyJWTError as error:
            raise unauthorized("The token is not valid") from error
        return claims

    async def user(self, request: Request, permission: str) -> Principal:
        claims = await self._claims(request, USER_AUDIENCE)
        try:
            principal = Principal(
                "USER", decode("usr", claims["sub"]), UUID(claims["sid"]), frozenset(claims["roles"]) & ROLES
            )
        except (KeyError, ValueError, TypeError) as error:
            raise unauthorized("The token is not valid") from error
        if not principal.roles & PERMISSIONS.get(permission, frozenset()):
            raise forbidden()
        if not await self._session_active(principal, permission):
            raise unauthorized("The session has ended")
        if self.limiter:
            await self.limiter.check("user", str(principal.user_id), self.requests_per_minute, 60)
        return principal

    async def _session_active(self, principal: Principal, permission: str) -> bool:
        session = principal.session_id
        assert session is not None  # noqa: S101
        try:
            return not await self.redis.exists(f"revoked:{session}")
        except RedisError, OSError:
            log.warning("session list is unavailable")
        if permission in LOW_RISK:
            return True
        if self.local_session_check:
            return await self.local_session_check(session)
        if self.identity is None:
            raise unavailable()
        try:
            answer = await self.identity.call("GET", f"/internal/v1/sessions/{session}", "identity:session", within=1)
        except UnknownOutcome as error:
            raise unavailable("The session cannot be verified at the moment") from error
        return bool(answer["active"])

    async def caller(self, request: Request, scope: str) -> Principal:
        claims = await self._claims(request, self.service)
        scopes = frozenset(str(claims.get("scope", "")).split())
        if scope not in scopes:
            raise forbidden()
        return Principal("SERVICE", service=str(claims["sub"]), scopes=scopes)


type Guard = Callable[[Request], Awaitable[Principal]]


def _named(guard: Any, permission: str, internal: bool) -> Guard:
    guard.permission, guard.internal = permission, internal
    return guard  # type: ignore[no-any-return]


def requires(permission: str) -> Guard:
    """Dependency: a signed-in user whose role has the permission."""
    if permission not in PERMISSIONS:
        raise ValueError(f"unknown permission {permission}")

    async def guard(request: Request) -> Principal:
        return await request.app.state.security.user(request, permission)  # type: ignore[no-any-return]

    return _named(guard, permission, False)


def requires_scope(scope: str) -> Guard:
    """Dependency: another service with the scope."""

    async def guard(request: Request) -> Principal:
        return await request.app.state.security.caller(request, scope)  # type: ignore[no-any-return]

    return _named(guard, scope, True)


def public(label: str = "public") -> Guard:
    """Marks a route that deliberately needs no token."""

    async def guard(request: Request) -> Principal:
        return Principal("USER")

    return _named(guard, label, False)
