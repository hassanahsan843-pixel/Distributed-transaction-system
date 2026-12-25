"""Password hashes, signing keys and random tokens."""

import asyncio
import hashlib
import secrets
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from dtps_kit.auth import USER_AUDIENCE
from dtps_kit.errors import unavailable
from dtps_kit.ids import encode

from identity_service.domain import ACCESS_TTL, SERVICE_TTL


class Passwords:
    """Argon2id, 64 MiB. A few at a time, so that logins cannot use all memory and processors.

    Threads of their own are the limit, because a request that is cut off cannot stop its calculation. Only so many
    wait as get their turn in a few seconds. Behind a longer queue, the work would be for people who have left.
    """

    def __init__(self, parallel: int = 3, waiting: int = 30) -> None:
        self._hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1)
        self._threads = ThreadPoolExecutor(parallel, "password")
        self._inside, self._most = 0, parallel + waiting
        self._unknown = self._hasher.hash(secrets.token_urlsafe(16))

    async def _calculate[T](self, work: Callable[[], T]) -> T:
        if self._inside >= self._most:
            raise unavailable("Too many people sign in at the moment. Try again in a few seconds")
        self._inside += 1
        try:
            return await asyncio.get_running_loop().run_in_executor(self._threads, work)
        finally:
            self._inside -= 1

    async def hash(self, password: str) -> str:
        return await self._calculate(lambda: self._hasher.hash(password))

    async def verify(self, stored: str | None, password: str) -> bool:
        """Takes the same time for an unknown user, so response time does not reveal who has an account."""

        def check() -> bool:
            try:
                return self._hasher.verify(stored or self._unknown, password) and stored is not None
            except VerificationError, InvalidHashError:
                return False

        return await self._calculate(check)


def new_token() -> tuple[str, bytes]:
    """A random token and the hash that is stored."""
    token = secrets.token_urlsafe(32)
    return token, token_hash(token)


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def key_id(key: Ed25519PublicKey) -> str:
    raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()[:16]


class SigningKeys:
    """Signs with one key. While keys change, a second one is published too: first the next key, then the previous."""

    def __init__(self, private_pem: str, issuer: str, second_public_pem: str | None = None) -> None:
        private = serialization.load_pem_private_key(private_pem.encode(), password=None)
        if not isinstance(private, Ed25519PrivateKey):
            raise ValueError("the signing key must be an Ed25519 key")
        self._private, self._issuer = private, issuer
        self._kid = key_id(private.public_key())
        self._public = {self._kid: private.public_key()}
        if second_public_pem:
            second = serialization.load_pem_public_key(second_public_pem.encode())
            if not isinstance(second, Ed25519PublicKey):
                raise ValueError("the second key must be an Ed25519 key")
            self._public[key_id(second)] = second

    async def key(self, kid: str) -> Any:
        return self._public.get(kid)

    def jwks(self) -> dict[str, list[dict[str, str]]]:
        algorithm = jwt.algorithms.OKPAlgorithm
        return {
            "keys": [
                {**algorithm.to_jwk(key, as_dict=True), "kid": kid, "use": "sig", "alg": "EdDSA"}
                for kid, key in self._public.items()
            ]
        }

    def _sign(self, claims: dict[str, Any], life: timedelta) -> str:
        now = datetime.now(UTC)
        standard = {"iss": self._issuer, "iat": now, "exp": now + life, "jti": str(uuid4())}
        return jwt.encode(standard | claims, self._private, algorithm="EdDSA", headers={"kid": self._kid})

    def access_token(self, user: UUID, session: UUID, roles: list[str]) -> str:
        claims = {"aud": USER_AUDIENCE, "sub": encode("usr", user), "sid": str(session), "roles": roles}
        return self._sign(claims, ACCESS_TTL)

    def service_token(self, client: str, audience: str, scopes: list[str]) -> str:
        return self._sign({"aud": audience, "sub": client, "scope": " ".join(scopes)}, SERVICE_TTL)
