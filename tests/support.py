"""Runs a service in this process against real PostgreSQL and Redis, with its real migrations and database roles."""

import asyncio
import json
import os
import random
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import httpx
import psycopg
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dtps_kit import audit
from dtps_kit.bootstrap import create_service_database
from dtps_kit.consumer import Handler, process
from dtps_kit.db import execute, fetch_all
from dtps_kit.ids import encode, new_id
from dtps_kit.service import Resources, Service
from fastapi import FastAPI
from identity_service.crypto import SigningKeys
from psycopg import sql
from starlette.types import ASGIApp, Message, Receive, Scope, Send

POSTGRES = os.environ.get("DTPS_TEST_POSTGRES_URL", "")
REDIS = os.environ.get("DTPS_TEST_REDIS_URL", "redis://redis:6379/0")
ISSUER = "https://dtps.local"
ORIGIN = "https://app.dtps.test"
SCHEMAS = Path(__file__).resolve().parents[1] / "shared/event-schemas"
PEM = (
    Ed25519PrivateKey.generate()
    .private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    .decode()
)


# Settings of the Reporting Service in tests that need no files
STORAGE: dict[str, Any] = {"s3_access_key": "none", "s3_secret_key": "none"}


def example(name: str, version: int = 1, **data: Any) -> dict[str, Any]:
    """An event as in its schema, with other data. A new event each time."""
    found: dict[str, Any] = json.loads((SCHEMAS / name / "v1.json").read_text("utf-8"))["examples"][0]
    changed = {"event_id": encode("evt", new_id()), "aggregate_version": version, "data": found["data"] | data}
    return found | changed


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


# Every route that changes something must write an audit record (FR-13). conftest.py looks at this after the last test
NOT_RECORDED = {
    "POST /api/v1/accounts/lookup": "changes nothing",
    "POST /api/v1/auth/refresh": "continues a session whose start is recorded. Only a refused one is recorded",
    "POST /api/v1/notifications/{notification_id}/read": "only how somebody sees their own messages",
    "PUT /api/v1/notification-preferences": "only how somebody sees their own messages",
}
offered: set[str] = set()
succeeded: dict[str, bool] = {}  # route -> whether one of its requests wrote an audit record
_records: ContextVar[list[str] | None] = ContextVar("records", default=None)
_record = audit.record


async def _noted(connection: Any, producer: str, actor: Any, action: str, *args: Any, **more: Any) -> None:
    await _record(connection, producer, actor, action, *args, **more)
    if (records := _records.get()) is not None:
        records.append(action)


audit.record = _noted


def without_a_record() -> list[str]:
    return sorted(route for route, recorded in succeeded.items() if not recorded and route not in NOT_RECORDED)


def watched(app: ASGIApp) -> ASGIApp:
    async def call(scope: Scope, receive: Receive, send: Send) -> None:
        status = 0

        async def outgoing(message: Message) -> None:
            nonlocal status
            status = message.get("status", status)
            await send(message)

        records: list[str] = []
        token = _records.set(records)
        try:
            await app(scope, receive, outgoing)
        finally:
            _records.reset(token)
        changing = scope.get("method") in {"POST", "PUT", "PATCH", "DELETE"} and scope["path"].startswith("/api/")
        if changing and 200 <= status < 300:
            route = scope["path"]
            for name, value in scope.get("path_params", {}).items():
                route = route.replace(f"/{value}", f"/{{{name}}}")
            route = f"{scope['method']} {getattr(scope.get('route'), 'path', route)}"
            succeeded[route] = succeeded.get(route, False) or bool(records)

    return call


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
        for path, methods in app.openapi()["paths"].items():
            if path.startswith("/api/"):
                offered.update(f"{m.upper()} {path}" for m in methods if m in {"post", "put", "patch", "delete"})
        # Defects surface as 500 responses, as they do in production
        own = httpx.ASGITransport(watched(app), raise_app_exceptions=False)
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
