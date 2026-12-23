"""Runs a service in this process against real PostgreSQL and Redis, with its real migrations and database roles."""

import asyncio
import json
import os
import random
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import cache
from typing import Any, Literal
from uuid import UUID

import httpx
import psycopg
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dtps_kit.bootstrap import create_service_database
from dtps_kit.consumer import Handler, process
from dtps_kit.db import execute, fetch_all
from dtps_kit.ids import new_id
from dtps_kit.service import Resources, Service
from fastapi import FastAPI
from identity_service.crypto import SigningKeys
from psycopg import sql

POSTGRES = os.environ.get("DTPS_TEST_POSTGRES_URL", "")
REDIS = os.environ.get("DTPS_TEST_REDIS_URL", "redis://redis:6379/0")
ISSUER = "https://dtps.local"
ORIGIN = "https://app.dtps.test"
PEM = (
    Ed25519PrivateKey.generate()
    .private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    .decode()
)


@cache
def keys() -> SigningKeys:
    return SigningKeys(PEM, ISSUER)


def plain_url(app: Running, role: Literal["app", "owner"]) -> str:
    """For tools that open the test database themselves."""
    settings = app.resources.settings
    url = settings.database_url if role == "app" else settings.migration_url
    assert url is not None
    return url.get_secret_value().replace("+psycopg", "")


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def signed_in(*roles: str, user: UUID | None = None, session: UUID | None = None) -> dict[str, str]:
    return bearer(keys().access_token(user or new_id(), session or new_id(), list(roles)))


def as_service(audience: str, *scopes: str) -> dict[str, str]:
    return bearer(keys().service_token("test-service", audience, list(scopes)))


@dataclass
class Running:
    http: httpx.AsyncClient
    resources: Resources
    app: FastAPI
    handlers: Mapping[str, Handler]

    async def rows(self, statement: str, **values: Any) -> list[Any]:
        async with self.resources.db.transaction() as connection:
            return list(await fetch_all(connection, statement, **values))

    async def change(self, statement: str, **values: Any) -> None:
        async with self.resources.db.transaction() as connection:
            await execute(connection, statement, **values)

    async def events(self, name: str | None = None) -> list[dict[str, Any]]:
        rows = await self.rows("SELECT event_type, payload FROM outbox_events ORDER BY id")
        return [r.payload for r in rows if name in {None, r.event_type}]

    async def receive(self, *events: dict[str, Any]) -> list[str]:
        raw = [json.dumps(e).encode() for e in events]
        return [await process(self.resources.db, self.resources.name, self.handlers, r) for r in raw]


@asynccontextmanager
async def running(
    service: Service, transport: httpx.AsyncBaseTransport | None = None, **settings: Any
) -> AsyncIterator[Running]:
    short = service.name.removesuffix("-service")
    database = f"test_{short}_{uuid.uuid4().hex[:12]}"
    await asyncio.to_thread(create_service_database, POSTGRES, short, "owner-test", "app-test", database)
    host = POSTGRES.split("@")[1].split("/")[0]
    values: dict[str, Any] = {
        "environment": "ci",
        "redis_url": REDIS,
        "database_url": f"postgresql+psycopg://{short}_app:app-test@{host}/{database}",
        "migration_url": f"postgresql+psycopg://{short}_owner:owner-test@{host}/{database}",
    }
    configured = service.settings(**values | settings)
    try:
        await asyncio.to_thread(service.migrate, configured)
        resources = Resources(service.name, configured, transport)
        if short != "identity":
            resources.extra["keys"] = keys()
        app = service.app(resources)
        # Defects surface as 500 responses, as they do in production
        own = httpx.ASGITransport(app, raise_app_exceptions=False)
        # Each test has its own address, because limits count by address
        address = ".".join(str(random.randint(1, 250)) for _ in range(4))
        async with httpx.AsyncClient(
            transport=own, base_url="https://test", headers={"X-Client-IP": address}
        ) as client:
            handlers = {k: v for s in service.all_subscriptions() for k, v in s.handlers.items()}
            yield Running(client, resources, app, handlers)
        await resources.close()
    finally:
        with psycopg.connect(POSTGRES, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(database)))
