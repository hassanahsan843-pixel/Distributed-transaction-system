"""Identity against real PostgreSQL and Redis."""

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dtps_kit import logs
from dtps_kit.auth import USER_AUDIENCE
from dtps_kit.ids import encode, new_id
from identity_service.application import Client
from identity_service.domain import SERVICE_SCOPES, masked_name, password_problem
from identity_service.main import service
from redis.asyncio import Redis
from support import ORIGIN, PEM, Running, as_service, bearer, keys, running, signed_in

pytestmark = pytest.mark.docker
PASSWORD = "violet-Harbour-93-lamp"
NEW_PASSWORD = "copper-Meadow-41-tide"
SECRET = "s" * 43
HASHES = {name: hashlib.sha256(SECRET.encode()).hexdigest() for name in SERVICE_SCOPES}


@pytest.fixture
async def identity() -> AsyncIterator[Running]:
    async with running(service, signing_key=PEM, allowed_origins=[ORIGIN], client_hashes=HASHES) as started:
        await started.resources.extra["identity"].seed_clients(HASHES)
        yield started


async def register(app: Running, email: str = "ana@example.com", name: str = "Ana Maria Lopez") -> UUID:
    body = {"email": email, "full_name": name, "password": PASSWORD}
    response = await app.http.post("/api/v1/users", json=body)
    assert response.status_code == 202, response.text
    found: UUID = (await app.rows("SELECT id FROM users WHERE email = :e", e=email.lower()))[0].id
    return found


async def link(app: Running, user: UUID, purpose: str) -> str:
    response = await app.http.post(
        f"/internal/v1/users/{encode('usr', user)}/action-tokens",
        json={"purpose": purpose},
        headers=as_service("identity-service", "identity:action-token"),
    )
    assert response.status_code == 201, response.text
    return str(response.json()["token"])


async def verified(app: Running, email: str = "ana@example.com") -> UUID:
    user = await register(app, email)
    token = await link(app, user, "VERIFY_EMAIL")
    assert (await app.http.post("/api/v1/auth/verify-email", json={"token": token})).status_code == 204
    return user


async def login(app: Running, email: str = "ana@example.com", password: str = PASSWORD) -> Any:
    return await app.http.post("/api/v1/auth/login", json={"email": email, "password": password})


async def refresh(app: Running, token: str, origin: str | None = ORIGIN) -> Any:
    app.http.cookies.clear()
    headers = {"Cookie": f"dtps_refresh={token}"} | ({"Origin": origin} if origin else {})
    return await app.http.post("/api/v1/auth/refresh", headers=headers)


async def test_registration_to_login(identity: Running) -> None:
    user = await register(identity, "Ana@Example.com")
    assert (await login(identity)).json()["code"] == "EMAIL_NOT_VERIFIED"
    token = await link(identity, user, "VERIFY_EMAIL")
    assert (await identity.http.post("/api/v1/auth/verify-email", json={"token": token})).status_code == 204
    assert (await identity.http.post("/api/v1/auth/verify-email", json={"token": token})).status_code == 422

    response = await login(identity)
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    for part in ("httponly", "secure", "samesite=strict", "path=/api/v1/auth"):
        assert part in cookie
    profile = await identity.http.get("/api/v1/users/me", headers=bearer(response.json()["access_token"]))
    assert profile.json() | {"created_at": ""} == {
        "id": encode("usr", user),
        "email": "ana@example.com",
        "full_name": "Ana Maria Lopez",
        "status": "ACTIVE",
        "roles": ["CUSTOMER"],
        "version": 2,
        "created_at": "",
    }
    assert (await identity.events("user.verified"))[0]["data"]["masked_name"] == "A*** L***"


async def test_repeated_registration_gives_the_same_answer(identity: Running) -> None:
    await verified(identity)
    body = {"email": "ANA@example.com", "full_name": "Someone Else", "password": NEW_PASSWORD}
    response = await identity.http.post("/api/v1/users", json=body)
    assert (response.status_code, response.content) == (202, b"")
    assert len(await identity.events("user.registration_repeated")) == 1
    assert (await login(identity)).status_code == 200, "the first password still works"
    assert len(await identity.rows("SELECT 1 FROM users")) == 1


async def test_simultaneous_registration_creates_one_user(identity: Running) -> None:
    cases = identity.resources.extra["identity"]
    await asyncio.gather(*(cases.register("a@example.com", f"N {i}", PASSWORD, Client(None, None)) for i in range(8)))
    assert len(await identity.rows("SELECT 1 FROM users")) == 1
    assert len(await identity.events("user.registered")) == 1


async def test_wrong_password_and_unknown_email_look_the_same(identity: Running) -> None:
    await verified(identity)
    wrong, unknown = await login(identity, password="x" * 14), await login(identity, "nobody@example.com")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() | {"correlation_id": ""} == unknown.json() | {"correlation_id": ""}


async def test_new_link_makes_the_old_one_useless_and_links_expire(identity: Running) -> None:
    user = await register(identity)
    old, new = await link(identity, user, "VERIFY_EMAIL"), await link(identity, user, "VERIFY_EMAIL")
    url = "/api/v1/auth/verify-email"
    assert (await identity.http.post(url, json={"token": old})).json()["errors"][0]["code"] == "TOKEN_INVALID"
    await identity.change("UPDATE action_tokens SET expires_at = now() - interval '1 second'")
    assert (await identity.http.post(url, json={"token": new})).status_code == 422
    reset = await link(identity, user, "RESET_PASSWORD")
    assert (await identity.http.post(url, json={"token": reset})).status_code == 422, "wrong purpose"


async def test_reused_refresh_token_ends_the_session(identity: Running) -> None:
    await verified(identity)
    first = (await login(identity)).cookies["dtps_refresh"]
    renewed = await refresh(identity, first)
    assert renewed.status_code == 200
    second = renewed.cookies["dtps_refresh"]
    assert second != first
    assert (await refresh(identity, first)).status_code == 409, "two tabs within ten seconds"

    await identity.change("UPDATE refresh_tokens SET used_at = used_at - interval '11 s' WHERE used_at IS NOT NULL")
    assert (await refresh(identity, first)).status_code == 401
    assert (await refresh(identity, second)).status_code == 401, "the thief and the owner both lose the session"
    access = bearer(renewed.json()["access_token"])
    assert (await identity.http.get("/api/v1/users/me", headers=access)).status_code == 401
    assert (await identity.events("session.revoked"))[0]["data"]["reason"] == "REFRESH_REUSE"


async def test_simultaneous_refresh_succeeds_once(identity: Running) -> None:
    await verified(identity)
    token = (await login(identity)).cookies["dtps_refresh"]
    responses = await asyncio.gather(*(refresh(identity, token) for _ in range(8)))
    assert sorted(r.status_code for r in responses) == [200] + [409] * 7


@pytest.mark.parametrize("origin", [None, "https://evil.example", "null", ORIGIN + ".evil.example"])
async def test_refresh_needs_our_origin(identity: Running, origin: str | None) -> None:
    await verified(identity)
    token = (await login(identity)).cookies["dtps_refresh"]
    assert (await refresh(identity, token, origin)).status_code == 403


async def test_logout_everywhere_and_one_session(identity: Running) -> None:
    await verified(identity)
    a, b, c = [bearer((await login(identity)).json()["access_token"]) for _ in range(3)]
    assert (await identity.http.post("/api/v1/auth/logout", headers=a)).status_code == 204
    statuses = [(await identity.http.get("/api/v1/users/me", headers=h)).status_code for h in (a, b, c)]
    assert statuses == [401, 200, 200]
    assert (await identity.http.post("/api/v1/auth/logout-all", headers=b)).status_code == 204
    assert (await identity.http.get("/api/v1/users/me", headers=c)).status_code == 401


async def test_password_reset_ends_all_sessions(identity: Running) -> None:
    user = await verified(identity)
    session = await login(identity)
    unknown = await identity.http.post("/api/v1/auth/password-reset", json={"email": "nobody@example.com"})
    known = await identity.http.post("/api/v1/auth/password-reset", json={"email": "ana@example.com"})
    assert (unknown.status_code, unknown.content) == (known.status_code, known.content) == (202, b"")
    token = await link(identity, user, "RESET_PASSWORD")
    url = "/api/v1/auth/password-reset/confirm"
    weak = await identity.http.post(url, json={"token": token, "new_password": "Password1234!"})
    assert weak.json()["errors"][0]["field"] == "new_password"
    body = {"token": token, "new_password": NEW_PASSWORD}
    assert (await identity.http.post(url, json=body)).status_code == 204, "a refused password does not use the link"
    assert (await identity.http.post(url, json=body)).status_code == 422
    assert (await refresh(identity, session.cookies["dtps_refresh"])).status_code == 401
    assert (await login(identity)).status_code == 401
    assert (await login(identity, password=NEW_PASSWORD)).status_code == 200


async def test_another_confirmation_mail(identity: Running) -> None:
    await register(identity)
    before = len(await identity.events("user.action_token_requested"))

    async def resend(email: str) -> tuple[int, bytes]:
        response = await identity.http.post("/api/v1/auth/resend-verification", json={"email": email})
        return response.status_code, response.content

    assert await resend("nobody@example.com") == await resend("ana@example.com") == (202, b"")
    asked = (await identity.events("user.action_token_requested"))[before:]
    assert [e["data"]["purpose"] for e in asked] == ["VERIFY_EMAIL"], "only for the person who exists"


async def test_change_of_name(identity: Running) -> None:
    user = await verified(identity)
    mine = bearer((await login(identity)).json()["access_token"])
    old = (await identity.http.get("/api/v1/users/me", headers=mine)).headers["etag"]

    async def rename(name: str) -> Any:
        return await identity.http.patch("/api/v1/users/me", json={"full_name": name}, headers=mine | {"If-Match": old})

    changed = await rename("Ana Silva")
    assert (changed.status_code, changed.json()["full_name"]) == (200, "Ana Silva")
    assert changed.headers["etag"] != old
    assert (await rename("Ana Costa")).json()["code"] == "STALE_VERSION"
    (event,) = await identity.events("user.profile_changed")
    assert (event["data"]["user_id"], event["data"]["masked_name"]) == (encode("usr", user), "A*** S***")
    records = [e["data"] for e in await identity.events("audit.recorded") if e["data"]["action"] == "user.rename"]
    assert [r["actor_id"] for r in records] == [encode("usr", user)]
    assert "Silva" not in str(records)


async def test_suspension_works_at_once(identity: Running) -> None:
    user = await verified(identity)
    session = await login(identity)
    admin = signed_in("ADMIN")
    path = f"/api/v1/admin/users/{encode('usr', user)}"
    assert (await identity.http.post(f"{path}/suspend", json={"reason": "Fraud"}, headers=admin)).status_code == 200
    access = bearer(session.json()["access_token"])
    assert (await identity.http.get("/api/v1/users/me", headers=access)).status_code == 401
    assert (await refresh(identity, session.cookies["dtps_refresh"])).status_code == 401
    assert (await login(identity)).json()["code"] == "USER_SUSPENDED"
    assert (await identity.http.post(f"{path}/suspend", json={"reason": "Again"}, headers=admin)).status_code == 409
    restored = await identity.http.post(f"{path}/reactivate", json={"reason": "Checked"}, headers=admin)
    assert restored.json()["status"] == "ACTIVE"
    assert (await login(identity)).status_code == 200


async def test_role_change(identity: Running) -> None:
    user = await verified(identity)
    # The person who grants a role must exist, because the grant is recorded
    admin_id = await verified(identity, "admin@example.com")
    admin = signed_in("ADMIN", user=admin_id)
    session = await login(identity)
    path = f"/api/v1/admin/users/{encode('usr', user)}/roles"
    body = {"roles": ["CUSTOMER", "FINANCE"], "reason": "New job"}
    assert (await identity.http.put(path, json=body, headers=admin)).status_code == 400
    stale = await identity.http.put(path, json=body, headers=admin | {"If-Match": '"1"'})
    assert stale.json()["code"] == "STALE_VERSION"
    changed = await identity.http.put(path, json=body, headers=admin | {"If-Match": '"2"'})
    assert changed.json()["roles"] == ["CUSTOMER", "FINANCE"]
    access = bearer(session.json()["access_token"])
    assert (await identity.http.get("/api/v1/users/me", headers=access)).status_code == 401
    mine = f"/api/v1/admin/users/{encode('usr', admin_id)}/roles"
    assert (await identity.http.put(mine, json=body, headers=admin | {"If-Match": '"2"'})).status_code == 403


async def test_admin_search_treats_wildcards_as_text(identity: Running) -> None:
    for name in ("a_b", "axb", "ab"):
        await register(identity, f"{name}@example.com")
    found = await identity.http.get("/api/v1/admin/users", params={"email": "a_"}, headers=signed_in("ADMIN"))
    assert [u["email"] for u in found.json()["items"]] == ["a_b@example.com"]
    seen: list[str] = []
    cursor = None
    while True:
        params = {"limit": "2"} | ({"cursor": cursor} if cursor else {})
        page = (await identity.http.get("/api/v1/admin/users", params=params, headers=signed_in("ADMIN"))).json()
        seen += [u["email"] for u in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == ["ab@example.com", "axb@example.com", "a_b@example.com"]


async def test_login_attempts_are_limited(identity: Running) -> None:
    answers = [await login(identity, "nobody@example.com") for _ in range(6)]
    assert [a.status_code for a in answers] == [401] * 5 + [429]
    assert int(answers[-1].headers["retry-after"]) >= 1


async def test_service_tokens_are_narrow(identity: Running) -> None:
    async def ask(**changes: Any) -> Any:
        body: dict[str, Any] = {
            "client_id": "account-service",
            "client_secret": SECRET,
            "audience": "ledger-service",
            "scopes": ["ledger:close-account"],
        }
        return await identity.http.post("/internal/v1/service-token", json=body | changes)

    token = (await ask()).json()["access_token"]
    key = await keys().key(jwt.get_unverified_header(token)["kid"])
    claims = jwt.decode(token, key, ["EdDSA"], audience="ledger-service")
    assert (claims["sub"], claims["scope"]) == ("account-service", "ledger:close-account")
    assert claims["exp"] - claims["iat"] == 300
    assert (await ask(client_secret="x" * 43)).status_code == 401
    assert (await ask(client_id="unknown")).status_code == 401
    assert (await ask(scopes=["ledger:post"])).status_code == 403
    assert (await ask(audience="identity-service")).status_code == 403


async def test_forged_tokens_are_refused(identity: Running) -> None:
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "iss": "https://dtps.local",
        "aud": USER_AUDIENCE,
        "sub": encode("usr", new_id()),
        "sid": str(uuid4()),
        "roles": ["ADMIN"],
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    public = keys().jwks()["keys"][0]
    private = keys()._private

    def sign(key: Any = private, algorithm: str = "EdDSA", drop: str | None = None, **changes: Any) -> str:
        content = {k: v for k, v in (claims | changes).items() if k != drop}
        return jwt.encode(content, key, algorithm, headers={"kid": public["kid"]})

    async def status(token: str) -> int:
        response = await identity.http.get("/api/v1/admin/users", headers=bearer(token))
        return int(response.status_code)

    assert await status(sign()) == 200
    forged = {
        "no signature": sign(None, "none"),
        "public key as shared secret": sign(public["x"] * 2, "HS256"),
        "another key": sign(Ed25519PrivateKey.generate()),
        "expired": sign(exp=now - timedelta(seconds=1)),
        "another audience": sign(aud="identity-service"),
        "another issuer": sign(iss="https://other.example"),
        "no expiry": sign(drop="exp"),
        "no session": sign(drop="sid"),
        "service token": keys().service_token("account-service", USER_AUDIENCE, ["users:read"]),
        "garbage": "not-a-token",
    }
    assert {name: await status(token) for name, token in forged.items()} == dict.fromkeys(forged, 401)
    assert await status(sign(roles="ADMIN")) == 403, "a text is not a list of roles"


async def test_bad_input_is_refused_without_echo(identity: Running) -> None:
    body = {"email": "a@example.com", "full_name": "A", "password": PASSWORD}
    extra = await identity.http.post("/api/v1/users", json=body | {"roles": ["ADMIN"]})
    assert extra.status_code == 422
    short = await identity.http.post("/api/v1/users", json=body | {"password": "tiny-pw"})
    assert short.status_code == 422
    assert "tiny-pw" not in short.text
    broken = await identity.http.post("/api/v1/users", content=b"{", headers={"Content-Type": "application/json"})
    assert (broken.status_code, broken.json()["code"]) == (400, "MALFORMED_REQUEST")
    large = await identity.http.post("/api/v1/users", json=body | {"full_name": "x" * 70_000})
    assert large.status_code == 413


async def test_no_secret_reaches_events_or_logs(identity: Running, capsys: pytest.CaptureFixture[str]) -> None:
    logs.configure("identity-service", "DEBUG")
    user = await verified(identity)
    session = await login(identity)
    token = await link(identity, user, "RESET_PASSWORD")
    body = {"token": token, "new_password": NEW_PASSWORD}
    await identity.http.post("/api/v1/auth/password-reset/confirm", json=body)
    everything = json.dumps(await identity.events()) + capsys.readouterr().out
    assert '"route": "/api/v1/auth/login"' in everything, "the log was captured"
    secrets = [PASSWORD, NEW_PASSWORD, token, session.cookies["dtps_refresh"], session.json()["access_token"]]
    for secret in [*secrets, "ana@example.com", "Lopez", "$argon2"]:
        assert secret not in everything


async def test_redis_outage(identity: Running) -> None:
    await verified(identity)
    session = await login(identity)
    access = bearer(session.json()["access_token"])
    down: Redis = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    security, cases = identity.app.state.security, identity.resources.extra["identity"]
    working, security.redis, cases._redis = security.redis, down, down
    assert (await identity.http.get("/api/v1/users/me", headers=access)).status_code == 200
    staff = await identity.http.get("/api/v1/admin/users", headers=signed_in("ADMIN"))
    assert staff.status_code == 401, "a staff route asks the database, which does not know this session"
    assert (await identity.http.post("/api/v1/auth/logout", headers=access)).status_code == 204
    cases._redis = security.redis = working
    async with asyncio.timeout(5):  # the background task writes the ended session as soon as Redis is back
        while (await identity.http.get("/api/v1/users/me", headers=access)).status_code != 401:
            await asyncio.sleep(0.1)


async def test_first_administrator_is_created_once(identity: Running) -> None:
    cases = identity.resources.extra["identity"]
    await cases.ensure_admin("root@example.com", PASSWORD)
    await cases.ensure_admin("root@example.com", NEW_PASSWORD)
    response = await login(identity, "root@example.com")
    assert response.status_code == 200
    found = await identity.http.get("/api/v1/admin/users", headers=bearer(response.json()["access_token"]))
    assert found.json()["items"][0]["roles"] == ["ADMIN"]


EASY = [
    "Password1234!",
    "P@ssw0rd2024",
    "aaaaaaaaaaaa",
    "abababababab",
    "123456789012",
    "qwertyuiopas",
    "welcome-2026!!",
    "letmeinletmein",
    "anastasia-2026",
]


@pytest.mark.parametrize("password", EASY)
def test_easy_passwords(password: str) -> None:
    assert password_problem(password, "anastasia@example.com")


@pytest.mark.parametrize("password", [PASSWORD, NEW_PASSWORD, "correct horse battery staple", "кошка-молоко-93"])
def test_good_passwords(password: str) -> None:
    assert password_problem(password, "anastasia@example.com") is None


@pytest.mark.parametrize(
    ("name", "masked"), [("Ana", "A***"), ("Ana Maria Lopez", "A*** L***"), ("Žofie Ó", "Ž*** Ó***")]
)
def test_masked_name(name: str, masked: str) -> None:
    assert masked_name(name) == masked
