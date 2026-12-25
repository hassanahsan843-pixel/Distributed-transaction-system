"""HTTP routes of identity. Contract: shared/api-contracts/identity.yaml."""

import hashlib
from datetime import datetime
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit
from uuid import UUID

from dtps_kit.auth import Principal, public, requires, requires_scope
from dtps_kit.errors import forbidden, unauthorized
from dtps_kit.ids import UserId
from dtps_kit.service import Resources, resources_of
from dtps_kit.web import Body, Limit, Page, client_ip, etag, expected_version, page, uuid_cursor
from fastapi import APIRouter, Cookie, Depends, Query, Request, Response
from pydantic import AfterValidator, BaseModel, Field

from identity_service.application import Client, Identity, Tokens
from identity_service.domain import SESSION_LIFE, clean_name, normalise_email

router = APIRouter()
COOKIE = "dtps_refresh"
COOKIE_PATH = "/api/v1/auth"

Email = Annotated[
    str,
    Field(max_length=254, pattern=r"^[^@\s\x00-\x1f\x7f]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$"),
    AfterValidator(normalise_email),
]
Name = Annotated[str, Field(min_length=1, max_length=120), AfterValidator(clean_name)]
Password = Annotated[str, Field(min_length=12, max_length=128)]
Token = Annotated[str, Field(min_length=32, max_length=256)]
Role = Literal["CUSTOMER", "ADMIN", "FINANCE", "RISK", "AUDITOR", "OPERATOR"]
Status = Literal["UNVERIFIED", "ACTIVE", "SUSPENDED"]


class PasswordBody(Body):
    model_config = Body.model_config | {"str_strip_whitespace": False}


class Register(PasswordBody):
    email: Email
    full_name: Name
    password: Password


class Login(PasswordBody):
    email: Email
    password: Annotated[str, Field(min_length=1, max_length=128)]


class EmailOnly(Body):
    email: Email


class TokenOnly(Body):
    token: Token


class ResetPassword(PasswordBody):
    token: Token
    new_password: Password


class Rename(Body):
    full_name: Name


class Reason(Body):
    reason: Annotated[str, Field(min_length=3, max_length=500)]


class SetRoles(Reason):
    roles: Annotated[list[Role], Field(max_length=6)]


class ServiceTokenRequest(PasswordBody):
    client_id: Annotated[str, Field(min_length=1, max_length=64)]
    client_secret: Annotated[str, Field(min_length=16, max_length=256)]
    audience: Annotated[str, Field(min_length=1, max_length=64)]
    scopes: Annotated[list[Annotated[str, Field(min_length=1, max_length=64)]], Field(min_length=1, max_length=10)]


class ActionTokenRequest(Body):
    purpose: Literal["VERIFY_EMAIL", "RESET_PASSWORD"]


class User(BaseModel):
    id: UserId
    email: str
    full_name: str
    status: Status
    roles: list[Role]
    version: int
    created_at: datetime

    @classmethod
    def of(cls, row: Any) -> Self:
        return cls.model_validate(row, from_attributes=True)


class AccessToken(BaseModel):
    access_token: str
    token_type: Literal["Bearer"] = "Bearer"  # noqa: S105
    expires_in: int


class Contact(BaseModel):
    email: str
    full_name: str


def use_cases(resources: Annotated[Resources, Depends(resources_of)]) -> Identity:
    return resources.extra["identity"]  # type: ignore[no-any-return]


def client_of(request: Request) -> Client:
    return Client(client_ip(request), request.headers.get("user-agent"))


def from_our_site(request: Request, resources: Annotated[Resources, Depends(resources_of)]) -> None:
    """The refresh cookie works only for requests that our own web applications send."""
    if request.headers.get("origin") not in resources.extra["origins"]:
        raise forbidden("The request does not come from an allowed site")


Cases = Annotated[Identity, Depends(use_cases)]
Caller = Annotated[Client, Depends(client_of)]
Res = Annotated[Resources, Depends(resources_of)]
Self_ = Annotated[Principal, Depends(requires("self"))]
Reader = Annotated[Principal, Depends(requires("users:read"))]
Manager = Annotated[Principal, Depends(requires("users:manage"))]


def _subject(*parts: str | None) -> str:
    """Email addresses are not stored in Redis."""
    return hashlib.sha256("\n".join(p or "" for p in parts).encode()).hexdigest()[:32]


def _signed_in(response: Response, tokens: Tokens) -> AccessToken:
    response.set_cookie(
        COOKIE,
        tokens.refresh,
        max_age=int(SESSION_LIFE.total_seconds()),
        path=COOKIE_PATH,
        secure=True,
        httponly=True,
        samesite="strict",
    )
    return AccessToken(access_token=tokens.access, expires_in=tokens.expires_in)


def _forget(response: Response) -> None:
    response.delete_cookie(COOKIE, path=COOKIE_PATH, secure=True, httponly=True, samesite="strict")


@router.post("/api/v1/users", status_code=202, dependencies=[Depends(public())])
async def register(body: Register, cases: Cases, client: Caller, res: Res) -> Response:
    await res.limiter.check("register", client.ip or "", 5, 3600)
    await cases.register(body.email, body.full_name, body.password, client)
    return Response(status_code=202)


@router.post("/api/v1/auth/verify-email", status_code=204, dependencies=[Depends(public())])
async def verify_email(body: TokenOnly, cases: Cases, client: Caller, res: Res) -> Response:
    await res.limiter.check("verify", client.ip or "", 10, 3600)
    await cases.verify_email(body.token, client)
    return Response(status_code=204)


@router.post("/api/v1/auth/resend-verification", status_code=202, dependencies=[Depends(public())])
async def resend(body: EmailOnly, cases: Cases, client: Caller, res: Res) -> Response:
    await res.limiter.check("resend", _subject(body.email), 3, 3600)
    await cases.request_link(body.email, "VERIFY_EMAIL", client)
    return Response(status_code=202)


@router.post("/api/v1/auth/password-reset", status_code=202, dependencies=[Depends(public())])
async def request_reset(body: EmailOnly, cases: Cases, client: Caller, res: Res) -> Response:
    await res.limiter.check("reset", _subject(body.email), 3, 3600)
    await cases.request_link(body.email, "RESET_PASSWORD", client)
    return Response(status_code=202)


@router.post("/api/v1/auth/password-reset/confirm", status_code=204, dependencies=[Depends(public())])
async def confirm_reset(body: ResetPassword, cases: Cases, client: Caller, res: Res) -> Response:
    await res.limiter.check("reset-confirm", client.ip or "", 10, 3600)
    await cases.reset_password(body.token, body.new_password, client)
    response = Response(status_code=204)
    _forget(response)
    return response


@router.post("/api/v1/auth/login", dependencies=[Depends(public())])
async def login(body: Login, response: Response, cases: Cases, client: Caller, res: Res) -> AccessToken:
    await res.limiter.check("login", _subject(body.email, client.ip), 5, 60)
    return _signed_in(response, await cases.login(body.email, body.password, client))


@router.post("/api/v1/auth/refresh", dependencies=[Depends(public("refresh-cookie")), Depends(from_our_site)])
async def refresh(
    response: Response,
    cases: Cases,
    client: Caller,
    res: Res,
    dtps_refresh: Annotated[str | None, Cookie(max_length=256)] = None,
) -> AccessToken:
    if not dtps_refresh:
        raise unauthorized()
    await res.limiter.check("refresh", _subject(client.ip), 600, 60)  # a whole office can have one address
    return _signed_in(response, await cases.refresh(dtps_refresh, client))


@router.post("/api/v1/auth/logout", status_code=204)
async def logout(user: Self_, cases: Cases, client: Caller) -> Response:
    await cases.logout(user, False, client)
    response = Response(status_code=204)
    _forget(response)
    return response


@router.post("/api/v1/auth/logout-all", status_code=204)
async def logout_all(user: Self_, cases: Cases, client: Caller) -> Response:
    await cases.logout(user, True, client)
    response = Response(status_code=204)
    _forget(response)
    return response


@router.get("/api/v1/users/me")
async def me(user: Self_, response: Response, cases: Cases) -> User:
    found = User.of(await cases.user(user.uid))
    etag(response, found.version)
    return found


@router.patch("/api/v1/users/me")
async def rename(
    body: Rename, user: Self_, response: Response, cases: Cases, version: Annotated[int, Depends(expected_version)]
) -> User:
    changed = User.of(await cases.rename(user, body.full_name, version))
    etag(response, changed.version)
    return changed


@router.get("/api/v1/admin/users")
async def users(
    _: Reader,
    cases: Cases,
    before: Annotated[UUID | None, Depends(uuid_cursor)],
    status: Status | None = None,
    email: Annotated[str | None, Query(min_length=1, max_length=254)] = None,
    limit: Limit = 25,
) -> Page[User]:
    rows = await cases.users(status, normalise_email(email) if email else None, before, limit)
    return page(rows, limit, User.of)


@router.get("/api/v1/admin/users/{user_id}")
async def user_detail(_: Reader, user_id: UserId, response: Response, cases: Cases) -> User:
    found = User.of(await cases.user(user_id))
    etag(response, found.version)
    return found


@router.post("/api/v1/admin/users/{user_id}/suspend")
async def suspend(actor: Manager, user_id: UserId, body: Reason, cases: Cases, client: Caller) -> User:
    return User.of(await cases.set_status(actor, user_id, True, body.reason, client))


@router.post("/api/v1/admin/users/{user_id}/reactivate")
async def reactivate(actor: Manager, user_id: UserId, body: Reason, cases: Cases, client: Caller) -> User:
    return User.of(await cases.set_status(actor, user_id, False, body.reason, client))


@router.put("/api/v1/admin/users/{user_id}/roles")
async def set_roles(
    actor: Manager,
    user_id: UserId,
    body: SetRoles,
    response: Response,
    cases: Cases,
    client: Caller,
    version: Annotated[int, Depends(expected_version)],
) -> User:
    changed = User.of(await cases.set_roles(actor, user_id, set(body.roles), body.reason, version, client))
    etag(response, changed.version)
    return changed


@router.post("/internal/v1/service-token", dependencies=[Depends(public("client-credentials"))])
async def service_token(body: ServiceTokenRequest, cases: Cases) -> AccessToken:
    tokens = await cases.service_token(body.client_id, body.client_secret, body.audience, body.scopes)
    return AccessToken(access_token=tokens.access, expires_in=tokens.expires_in)


@router.get("/internal/v1/sessions/{session_id}", dependencies=[Depends(requires_scope("identity:session"))])
async def session(session_id: UUID, cases: Cases) -> dict[str, bool]:
    return {"active": await cases.session_active(session_id)}


@router.get("/internal/v1/users/{user_id}/contact", dependencies=[Depends(requires_scope("identity:contact"))])
async def contact(user_id: UserId, cases: Cases) -> Contact:
    return Contact.model_validate(await cases.user(user_id), from_attributes=True)


@router.post(
    "/internal/v1/users/{user_id}/action-tokens",
    status_code=201,
    dependencies=[Depends(requires_scope("identity:action-token"))],
)
async def action_token(user_id: UserId, body: ActionTokenRequest, cases: Cases) -> dict[str, Any]:
    token, expires = await cases.create_action_token(user_id, body.purpose)
    return {"token": token, "expires_at": expires}


@router.get("/.well-known/jwks.json", dependencies=[Depends(public())])
async def jwks(res: Res) -> dict[str, list[dict[str, str]]]:
    return res.extra["keys"].jwks()  # type: ignore[no-any-return]


def is_origin(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme in {"http", "https"} and bool(parts.netloc) and value == f"{parts.scheme}://{parts.netloc}"
