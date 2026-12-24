"""The web application that every service starts from."""

import base64
import binascii
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from dtps_kit.context import correlation_id, parse_correlation_id, set_correlation_id
from dtps_kit.db import sqlstate
from dtps_kit.errors import ApiError, conflict, invalid, unavailable
from dtps_kit.http import UnknownOutcome

log = logging.getLogger(__name__)
REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "route", "status"])
DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP request time",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.15, 0.2, 0.3, 0.5, 0.8, 1, 2, 5),
)
MAX_BODY = 64 * 1024


class Body(BaseModel):
    """Base of request bodies: unknown fields are refused, so nothing can be set by accident (SEC-04)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None


Limit = Annotated[int, Query(ge=1, le=100)]


type Cursor = Annotated[str | None, Query(min_length=1, max_length=512)]


def _encode_cursor(value: object) -> str:
    return base64.urlsafe_b64encode(str(value).encode()).decode().rstrip("=")


def _decode_cursor[T](cursor: str | None, kind: Callable[[str], T]) -> T | None:
    if cursor is None:
        return None
    try:
        return kind(base64.urlsafe_b64decode(cursor + "==").decode())
    except (ValueError, binascii.Error) as error:
        raise invalid("cursor", "INVALID", "The cursor is not valid") from error


def uuid_cursor(cursor: Cursor = None) -> UUID | None:
    return _decode_cursor(cursor, UUID)


def number_cursor(cursor: Cursor = None) -> int | None:
    return _decode_cursor(cursor, int)


def page[T](rows: Sequence[Any], limit: int, convert: Callable[[Any], T]) -> Page[T]:
    """Rows must have been read with `LIMIT limit + 1`, newest first."""
    more = len(rows) > limit
    cursor = _encode_cursor(rows[limit - 1].id) if more else None
    return Page(items=[convert(r) for r in rows[:limit]], next_cursor=cursor)


def expected_version(if_match: str | None = Header(default=None)) -> int:
    match = re.fullmatch(r'(?:W/)?"(\d{1,18})"', if_match or "")
    if not match:
        raise ApiError(400, "IF_MATCH_REQUIRED", "Send the ETag of the version you are changing in If-Match")
    return int(match[1])


def etag(response: Response, version: int) -> None:
    response.headers["ETag"] = f'"{version}"'


def stale() -> ApiError:
    return conflict("STALE_VERSION", "The resource has changed. Load it again")


def client_ip(request: Request) -> str | None:
    """The gateway sets this header and removes any value sent by a client."""
    return request.headers.get("x-client-ip") or (request.client.host if request.client else None)


def problem(error: ApiError) -> JSONResponse:
    headers = {"Retry-After": str(error.retry_after)} if error.retry_after else None
    body = {
        "type": f"https://dtps.local/errors/{error.code.lower().replace('_', '-')}",
        "title": error.title,
        "status": error.status,
        "code": error.code,
        "correlation_id": str(correlation_id()),
        "errors": error.errors,
    }
    return JSONResponse(body, error.status, headers, "application/problem+json")


class _BodyTooLarge(Exception):
    pass


TOO_LARGE = ApiError(413, "BODY_TOO_LARGE", "The request is too large")


class Edge:
    """Correlation ID, body limit, metrics and one log line for each request.

    Callers name the service they mean. After a restart, the address of one service can belong to another one while
    callers still use it. A 404 from the wrong service would look like a final refusal, so the answer is 503, which
    everybody repeats with the same key.
    """

    def __init__(self, app: ASGIApp, name: str) -> None:
        self._app, self._name = app, name.removesuffix("-service").encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"].startswith(("/health/", "/metrics")):
            await self._app(scope, receive, send)
            return
        started, status, size, begun, refusing = time.perf_counter(), 500, 0, False, False
        headers = dict(scope["headers"])
        set_correlation_id(parse_correlation_id(headers.get(b"x-correlation-id", b"").decode("latin-1")))

        async def limited() -> Message:
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > MAX_BODY:
                raise _BodyTooLarge
            return message

        async def outgoing(message: Message) -> None:
            nonlocal status, begun
            if size > MAX_BODY and not refusing:
                return  # the framework answers 400 when reading fails. The right answer follows below
            if message["type"] == "http.response.start":
                status, begun = message["status"], True
                message["headers"] = [
                    *message.get("headers", []),
                    (b"x-correlation-id", str(correlation_id()).encode()),
                    (b"x-content-type-options", b"nosniff"),
                    (b"cache-control", b"no-store"),
                ]
            await send(message)

        try:
            meant = headers.get(b"x-dtps-service", self._name).removesuffix(b"-service")
            if meant != self._name:
                log.warning("request for another service", extra={"code": meant.decode("latin-1")[:40]})
                await problem(unavailable())(scope, receive, outgoing)
                return
            with contextlib.suppress(_BodyTooLarge):
                await self._app(scope, limited, outgoing)
            if size > MAX_BODY and not begun:
                refusing = True
                await problem(TOO_LARGE)(scope, receive, outgoing)
        except Exception:
            log.exception("request failed")
            if not begun:
                error = ApiError(500, "INTERNAL_ERROR", "Something went wrong")
                await problem(error)(scope, receive, outgoing)
        finally:
            seconds = time.perf_counter() - started
            route = getattr(scope.get("route"), "path", "unmatched")
            REQUESTS.labels(scope["method"], route, status).inc()
            DURATION.labels(scope["method"], route).observe(seconds)
            fields = {"method": scope["method"], "route": route, "status": status}
            log.info("request", extra=fields | {"duration_ms": round(seconds * 1000)})


async def _api_error(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, ApiError)  # noqa: S101
    return problem(error)


async def _validation_error(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)  # noqa: S101
    details = error.errors()
    if any(d["type"] == "json_invalid" for d in details):
        return problem(ApiError(400, "MALFORMED_REQUEST", "The body is not valid JSON"))
    # The rejected value is not repeated, because it can be a password
    errors = [
        {"field": ".".join(map(str, d["loc"][1:])), "code": d["type"].upper(), "message": d["msg"]} for d in details
    ]
    return problem(ApiError(422, "VALIDATION_ERROR", "Some fields are not valid", errors=errors))


async def _http_error(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, HTTPException)  # noqa: S101
    code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(error.status_code, "REQUEST_REFUSED")
    return problem(ApiError(error.status_code, code, str(error.detail)))


async def _dependency_error(_: Request, error: Exception) -> JSONResponse:
    if isinstance(error, DBAPIError):
        state = sqlstate(error)
        # Constraint violations and SQL mistakes are defects, not outages
        if state is not None and state[:2] not in {"08", "40", "53", "55", "57"}:
            log.error("database refused a statement", extra={"code": state})
            return problem(ApiError(500, "INTERNAL_ERROR", "Something went wrong"))
    log.warning("dependency unavailable", extra={"error_type": type(error).__name__})
    return problem(unavailable())


def create_app(
    title: str, routers: list[APIRouter], ready: Callable[[], Awaitable[None]], lifespan: Any = None
) -> FastAPI:
    app = FastAPI(title=title, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    for router in routers:
        app.include_router(router)

    @app.get("/health/live", include_in_schema=False)
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", include_in_schema=False)
    async def is_ready() -> JSONResponse:
        try:
            await ready()
        except Exception:
            log.warning("not ready")
            return JSONResponse({"status": "unavailable"}, 503)
        return JSONResponse({"status": "ok"})

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(HTTPException, _http_error)
    for dependency in (DBAPIError, PoolTimeout, UnknownOutcome):
        app.add_exception_handler(dependency, _dependency_error)
    app.add_middleware(Edge, name=title)
    FastAPIInstrumentor.instrument_app(app, excluded_urls="health/.*,metrics")
    return app
