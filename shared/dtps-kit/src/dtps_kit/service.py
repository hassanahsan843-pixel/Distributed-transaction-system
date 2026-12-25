"""Starts the processes of a service: serve, relay, consume and migrate (C4 section 3.2)."""

import asyncio
import signal
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import uvicorn
import uvloop
from alembic import command
from alembic.config import Config
from fastapi import APIRouter, FastAPI, Request
from prometheus_client import start_http_server
from redis.asyncio import Redis
from sqlalchemy import text

from dtps_kit import failpoints, logs, tracing
from dtps_kit.auth import KeySource, RemoteKeys, Security
from dtps_kit.consumer import EventConsumer, Handler, Subscription
from dtps_kit.db import BACKGROUND, PATIENCE, Database
from dtps_kit.events import load_schemas
from dtps_kit.http import ServiceClient, ServiceTokens
from dtps_kit.ratelimit import RateLimiter
from dtps_kit.relay import KafkaSender, run_relay
from dtps_kit.settings import Settings


class Resources:
    """Connections shared by the parts of one process."""

    def __init__(self, name: str, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.name, self.settings = name, settings
        self.db = Database(settings.database_url.get_secret_value(), settings.pool_size)
        self.redis: Redis = Redis.from_url(
            settings.redis_url.get_secret_value(), socket_timeout=0.5, socket_connect_timeout=0.5
        )
        self.http = httpx.AsyncClient(transport=transport, limits=httpx.Limits(max_connections=20))
        self.tokens = ServiceTokens(settings, self.http)
        self.limiter = RateLimiter(self.redis)
        self.extra: dict[str, Any] = {}
        self.closing: list[Callable[[], Awaitable[None]]] = []

    def client(self, audience: str, url: str) -> ServiceClient:
        return ServiceClient(audience, url, self.tokens, self.http)

    async def ready(self) -> None:
        async with asyncio.timeout(2), self.db.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    async def close(self) -> None:
        for close in self.closing:
            await close()
        await self.http.aclose()
        await self.redis.aclose()
        await self.db.close()


def resources_of(request: Request) -> Resources:
    """FastAPI dependency."""
    return request.app.state.resources  # type: ignore[no-any-return]


@dataclass
class Service:
    name: str
    settings: type[Settings]
    routers: list[APIRouter]
    migrations: Path
    configure: Callable[[Resources], None] = lambda _: None
    topics: list[str] = field(default_factory=list)
    handlers: Mapping[str, Handler] = field(default_factory=dict)
    # Further consumer groups, or groups with other rules than "repeat in place without limit"
    subscriptions: list[Subscription] = field(default_factory=list)
    commands: Mapping[str, Callable[[Resources], Awaitable[None]]] = field(default_factory=dict)
    # Like commands, but they run until they are told to stop
    loops: Mapping[str, Callable[[Resources, asyncio.Event], Awaitable[None]]] = field(default_factory=dict)

    # Runs inside the API process, for work that a request starts and nobody waits for
    beside_api: Callable[[Resources, asyncio.Event], Awaitable[None]] | None = None

    def all_subscriptions(self) -> list[Subscription]:
        return [*([Subscription(self.topics, self.handlers)] if self.topics else []), *self.subscriptions]

    def app(self, resources: Resources) -> FastAPI:
        from dtps_kit.web import create_app

        @asynccontextmanager
        async def lifespan(_: FastAPI) -> AsyncIterator[None]:
            stop = asyncio.Event()
            beside = asyncio.ensure_future(self.beside_api(resources, stop)) if self.beside_api else None
            yield
            stop.set()
            if beside:
                await beside
            await resources.close()

        self.configure(resources)
        app = create_app(self.name, self.routers, resources.ready, lifespan)
        keys: KeySource = resources.extra.get("keys") or RemoteKeys(resources.settings.identity_url, resources.http)
        app.state.resources = resources
        app.state.security = Security(
            self.name,
            resources.settings.issuer,
            keys,
            resources.redis,
            resources.client("identity-service", resources.settings.identity_url),
            resources.limiter,
            resources.extra.get("session_check"),
            resources.settings.requests_per_minute,
        )
        return app

    def migrate(self, settings: Settings) -> None:
        url = settings.migration_url or settings.database_url
        config = Config()
        config.set_main_option("script_location", str(Path(__file__).parent / "alembic"))
        config.set_main_option("version_locations", str(self.migrations))
        config.set_main_option("path_separator", "os")
        config.attributes["url"] = url.get_secret_value()
        command.upgrade(config, "head")

    def main(self) -> None:
        name = sys.argv[1] if len(sys.argv) > 1 else "serve"
        settings = self.settings()  # type: ignore[call-arg]
        logs.configure(self.name, settings.log_level, settings.otlp_endpoint)
        tracing.configure(self.name, settings.otlp_endpoint)
        failpoints.activate(settings.failpoint)
        load_schemas()
        if name == "serve":
            # Uvicorn stops accepting on SIGTERM and gives running requests time to finish
            uvicorn.run(
                self.app(Resources(self.name, settings)),
                host="0.0.0.0",  # noqa: S104
                port=8000,
                log_config=None,
                server_header=False,
                timeout_graceful_shutdown=20,
            )
        elif name == "migrate":
            self.migrate(settings)
        elif name in {"relay", "consume", "background", *self.commands, *self.loops}:
            asyncio.run(self._background(name, settings), loop_factory=uvloop.new_event_loop)
        else:
            sys.exit(f"unknown command {name}")

    async def _background(self, name: str, settings: Settings) -> None:
        stop = asyncio.Event()
        for number in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(number, stop.set)
        PATIENCE.set(BACKGROUND)
        resources = Resources(self.name, settings)
        try:
            self.configure(resources)
            if name in self.commands:
                await self.commands[name](resources)
                return
            start_http_server(8000)
            if name != "background":
                await self._loop(name, resources, stop)
                return
            names = ["relay", *(["consume"] if self.all_subscriptions() else []), *self.loops]
            # If one part fails, the whole process ends and is started again
            async with asyncio.TaskGroup() as group:
                for part in names:
                    group.create_task(self._loop(part, resources, stop))
        finally:
            await resources.close()

    async def _loop(self, name: str, resources: Resources, stop: asyncio.Event) -> None:
        kafka = resources.settings.kafka()
        if name in self.loops:
            await self.loops[name](resources, stop)
        elif name == "relay":
            await run_relay(resources.db, KafkaSender(kafka), stop)
        else:
            async with asyncio.TaskGroup() as group:
                for subscription in self.all_subscriptions():
                    group.create_task(EventConsumer(kafka, self.name, subscription, resources.db).run(stop))
