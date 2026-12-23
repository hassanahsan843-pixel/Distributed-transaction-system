"""Use cases of identity. Each one opens its own database transaction.

Lock order: user, then session, then token.
"""

import asyncio
import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dtps_kit import audit
from dtps_kit.auth import Principal
from dtps_kit.db import Database, execute, fetch_all, fetch_one
from dtps_kit.errors import ApiError, conflict, forbidden, invalid, not_found, unauthorized
from dtps_kit.events import Event, publish
from dtps_kit.ids import encode, new_id
from dtps_kit.web import stale
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from identity_service.crypto import Passwords, SigningKeys, new_token, token_hash
from identity_service.domain import (
    ACCESS_TTL,
    ACTION_STATUSES,
    ACTION_TTL,
    AUDIENCES,
    REFRESH_IDLE,
    REUSE_GRACE,
    SERVICE_SCOPES,
    SERVICE_TTL,
    SESSION_LIFE,
    masked_name,
    password_problem,
)

log = logging.getLogger(__name__)
PRODUCER = "identity-service"
_USER = """SELECT u.*, coalesce((SELECT array_agg(role ORDER BY role) FROM user_roles r WHERE r.user_id = u.id),
                                '{}') AS roles
             FROM users u"""


@dataclass(frozen=True)
class Client:
    ip: str | None
    agent: str | None


@dataclass(frozen=True)
class Tokens:
    access: str
    refresh: str
    expires_in: int = int(ACCESS_TTL.total_seconds())


def _event(name: str, user: Any, **data: Any) -> Event:
    base = {"user_id": encode("usr", user.id), "status": user.status, "roles": list(user.roles)}
    return Event(name, PRODUCER, "user", user.id, user.version, base | data, "usr")


async def _load(connection: AsyncConnection, user_id: UUID, lock: bool = False) -> Row[Any]:
    if lock:
        await execute(connection, "SELECT 1 FROM users WHERE id = :id FOR UPDATE", id=user_id)
    user = await fetch_one(connection, f"{_USER} WHERE u.id = :id", id=user_id)
    if user is None:
        raise not_found()
    return user


def check_password(password: str, email: str, field: str = "password") -> None:
    if problem := password_problem(password, email):
        raise invalid(field, "WEAK_PASSWORD", problem)


class Identity:
    def __init__(self, db: Database, redis: Redis, passwords: Passwords, keys: SigningKeys) -> None:
        self._db, self._redis, self._passwords, self._keys = db, redis, passwords, keys
        self._background: set[asyncio.Task[None]] = set()

    # Registration and email

    async def register(self, email: str, full_name: str, password: str, client: Client) -> None:
        check_password(password, email)
        hashed = await self._passwords.hash(password)  # also for a known email, so that time is the same
        user_id = new_id()

        async def work(connection: AsyncConnection) -> None:
            created = await fetch_one(
                connection,
                """INSERT INTO users (id, email, full_name, password_hash) VALUES (:id, :email, :name, :hash)
                   ON CONFLICT (lower(email)) DO NOTHING RETURNING id""",
                id=user_id,
                email=email,
                name=full_name,
                hash=hashed,
            )
            if created is None:
                await self._registered_before(connection, email, client)
                return
            await execute(connection, "INSERT INTO user_roles (user_id, role) VALUES (:id, 'CUSTOMER')", id=user_id)
            user = await _load(connection, user_id)
            await publish(connection, _event("user.registered", user), self._link_wanted(user, "VERIFY_EMAIL"))
            await audit.record(connection, PRODUCER, None, "user.register", "user", user_id, source_ip=client.ip)

        await self._db.run(work)

    async def _registered_before(self, connection: AsyncConnection, email: str, client: Client) -> None:
        user = await self._by_email(connection, email)
        if user is None:
            return
        if user.status == "UNVERIFIED":
            await publish(connection, self._link_wanted(user, "VERIFY_EMAIL"))
        else:
            data = {"user_id": encode("usr", user.id)}
            await publish(
                connection,
                Event("user.registration_repeated", PRODUCER, "user", user.id, user.version, data, "usr"),
            )
        await audit.record(
            connection, PRODUCER, None, "user.register", "user", user.id, "DENIED", "EMAIL_IN_USE", client.ip
        )

    @staticmethod
    def _link_wanted(user: Any, purpose: str) -> Event:
        data = {"user_id": encode("usr", user.id), "purpose": purpose}
        return Event("user.action_token_requested", PRODUCER, "user", user.id, user.version, data, "usr")

    @staticmethod
    async def _by_email(connection: AsyncConnection, email: str) -> Row[Any] | None:
        return await fetch_one(connection, f"{_USER} WHERE lower(u.email) = :email", email=email)

    async def request_link(self, email: str, purpose: str, client: Client) -> None:
        """Always succeeds, so the answer does not reveal whether the address is known."""
        async with self._db.transaction() as connection:
            user = await self._by_email(connection, email)
            if user is not None and user.status in ACTION_STATUSES[purpose]:
                await publish(connection, self._link_wanted(user, purpose))
                action = "user.request_verification" if purpose == "VERIFY_EMAIL" else "user.request_password_reset"
                await audit.record(connection, PRODUCER, None, action, "user", user.id, source_ip=client.ip)

    async def create_action_token(self, user_id: UUID, purpose: str) -> tuple[str, datetime]:
        """A new token makes earlier ones for the same purpose useless."""
        token, digest = new_token()
        expires = datetime.now(UTC) + ACTION_TTL[purpose]
        async with self._db.transaction() as connection:
            user = await _load(connection, user_id, lock=True)
            if user.status not in ACTION_STATUSES[purpose]:
                raise conflict("LINK_NOT_NEEDED", "The user does not need this link")
            await execute(
                connection,
                """UPDATE action_tokens SET used_at = now()
                    WHERE user_id = :id AND purpose = :purpose AND used_at IS NULL""",
                id=user_id,
                purpose=purpose,
            )
            await execute(
                connection,
                """INSERT INTO action_tokens (id, user_id, purpose, token_hash, expires_at)
                   VALUES (:id, :user, :purpose, :hash, :expires)""",
                id=new_id(),
                user=user_id,
                purpose=purpose,
                hash=digest,
                expires=expires,
            )
        return token, expires

    async def _use_token(self, connection: AsyncConnection, token: str, purpose: str) -> Row[Any]:
        problem = invalid("token", "TOKEN_INVALID", "The link is not valid or has expired. Request a new one")
        digest = token_hash(token)
        found = await fetch_one(connection, "SELECT user_id FROM action_tokens WHERE token_hash = :hash", hash=digest)
        if found is None:
            raise problem
        user = await _load(connection, found.user_id, lock=True)
        used = await execute(
            connection,
            """UPDATE action_tokens SET used_at = now()
                WHERE token_hash = :hash AND purpose = :purpose AND used_at IS NULL AND expires_at > now()""",
            hash=digest,
            purpose=purpose,
        )
        if used.rowcount != 1 or user.status not in ACTION_STATUSES[purpose]:
            raise problem
        return user

    async def verify_email(self, token: str, client: Client) -> None:
        async with self._db.transaction() as connection:
            user = await self._use_token(connection, token, "VERIFY_EMAIL")
            await self._activate(connection, user.id)
            await audit.record(connection, PRODUCER, None, "user.verify_email", "user", user.id, source_ip=client.ip)

    @staticmethod
    async def _activate(connection: AsyncConnection, user_id: UUID) -> None:
        await execute(
            connection,
            """UPDATE users SET status = 'ACTIVE', email_verified_at = now(), version = version + 1,
                                updated_at = now() WHERE id = :id""",
            id=user_id,
        )
        user = await _load(connection, user_id)
        await publish(connection, _event("user.verified", user, masked_name=masked_name(user.full_name)))

    async def reset_password(self, token: str, password: str, client: Client) -> None:
        hashed = await self._passwords.hash(password)
        async with self._db.transaction() as connection:
            user = await self._use_token(connection, token, "RESET_PASSWORD")
            check_password(password, user.email, "new_password")
            await execute(
                connection,
                "UPDATE users SET password_hash = :hash, version = version + 1, updated_at = now() WHERE id = :id",
                hash=hashed,
                id=user.id,
            )
            if user.status == "UNVERIFIED":  # the link proves that the address belongs to the user
                await self._activate(connection, user.id)
            ended = await self._revoke(connection, user.id, "PASSWORD_RESET")
            await audit.record(connection, PRODUCER, None, "user.password_reset", "user", user.id, source_ip=client.ip)
        await self._deny(ended)

    # Sessions

    async def login(self, email: str, password: str, client: Client) -> Tokens:
        async with self._db.transaction() as connection:
            user = await self._by_email(connection, email)
        correct = await self._passwords.verify(user.password_hash if user else None, password)

        async def work(connection: AsyncConnection) -> Tokens | ApiError:
            if user is None or not correct:
                await self._denied(connection, user.id if user else None, "INVALID_CREDENTIALS", client)
                return unauthorized("The email or password is not correct")
            now_user = await _load(connection, user.id, lock=True)
            if now_user.password_hash != user.password_hash:
                return unauthorized("The email or password is not correct")
            if now_user.status != "ACTIVE":
                code = "EMAIL_NOT_VERIFIED" if now_user.status == "UNVERIFIED" else "USER_SUSPENDED"
                await self._denied(connection, user.id, code, client)
                title = (
                    "Verify your email address first" if now_user.status == "UNVERIFIED" else "The user is suspended"
                )
                return ApiError(401, code, title)
            session = new_id()
            await execute(
                connection,
                """INSERT INTO sessions (id, user_id, ip, user_agent, absolute_expires_at)
                   VALUES (:id, :user, CAST(:ip AS inet), :agent, now() + :life)""",
                id=session,
                user=user.id,
                ip=client.ip,
                agent=(client.agent or "")[:300] or None,
                life=SESSION_LIFE,
            )
            actor = Principal("USER", user.id, session, frozenset(now_user.roles))
            await audit.record(connection, PRODUCER, actor, "session.login", "session", session, source_ip=client.ip)
            return await self._issue(connection, now_user, session)

        # A refusal is returned, not raised, because the audit record must be committed
        result = await self._db.run(work)
        if isinstance(result, ApiError):
            raise result
        return result

    @staticmethod
    async def _denied(connection: AsyncConnection, user_id: UUID | None, reason: str, client: Client) -> None:
        await audit.record(
            connection, PRODUCER, None, "session.login", "user", user_id, "DENIED", reason, source_ip=client.ip
        )

    async def _issue(self, connection: AsyncConnection, user: Any, session: UUID) -> Tokens:
        refresh, digest = new_token()
        await execute(
            connection,
            """INSERT INTO refresh_tokens (id, session_id, token_hash, expires_at)
               SELECT :id, id, :hash, least(now() + :idle, absolute_expires_at) FROM sessions WHERE id = :session""",
            id=new_id(),
            hash=digest,
            idle=REFRESH_IDLE,
            session=session,
        )
        return Tokens(self._keys.access_token(user.id, session, list(user.roles)), refresh)

    async def refresh(self, token: str, client: Client) -> Tokens:
        ended: list[UUID] = []
        expired = unauthorized("The session has ended")

        async def work(connection: AsyncConnection) -> Tokens | ApiError:
            ended.clear()
            found = await fetch_one(
                connection,
                """SELECT t.id, t.session_id, s.user_id FROM refresh_tokens t JOIN sessions s ON s.id = t.session_id
                    WHERE t.token_hash = :hash""",
                hash=token_hash(token),
            )
            if found is None:
                return expired
            user = await _load(connection, found.user_id, lock=True)
            row = await fetch_one(
                connection,
                """SELECT s.revoked_at IS NOT NULL AS revoked, t.used_at IS NOT NULL AS used,
                          t.expires_at <= now() OR s.absolute_expires_at <= now() AS expired,
                          coalesce(t.used_at > now() - CAST(:grace AS interval), false) AS recent
                     FROM refresh_tokens t JOIN sessions s ON s.id = t.session_id WHERE t.id = :id
                      FOR UPDATE""",
                grace=REUSE_GRACE,
                id=found.id,
            )
            if row is None or row.revoked:
                return expired
            if row.used:
                if row.recent:
                    return conflict("REFRESH_IN_PROGRESS", "The session was just renewed. Try again")
                # Someone else has a copy of this token
                ended.extend(await self._revoke(connection, user.id, "REFRESH_REUSE", found.session_id))
                await audit.record(
                    connection,
                    PRODUCER,
                    None,
                    "session.refresh",
                    "user",
                    user.id,
                    "DENIED",
                    "REFRESH_REUSE",
                    client.ip,
                )
                return expired
            if row.expired or user.status != "ACTIVE":
                return expired
            await execute(connection, "UPDATE refresh_tokens SET used_at = now() WHERE id = :id", id=found.id)
            return await self._issue(connection, user, found.session_id)

        result = await self._db.run(work)
        await self._deny(ended)
        if isinstance(result, ApiError):
            raise result
        return result

    async def logout(self, actor: Principal, everywhere: bool, client: Client) -> None:
        async with self._db.transaction() as connection:
            await _load(connection, actor.uid, lock=True)
            reason = "LOGOUT_ALL" if everywhere else "LOGOUT"
            ended = await self._revoke(connection, actor.uid, reason, None if everywhere else actor.session_id)
            await audit.record(
                connection, PRODUCER, actor, f"session.{reason.lower()}", "user", actor.uid, source_ip=client.ip
            )
        await self._deny(ended)

    @staticmethod
    async def _revoke(connection: AsyncConnection, user: UUID, reason: str, session: UUID | None = None) -> list[UUID]:
        rows = await fetch_all(
            connection,
            """UPDATE sessions SET revoked_at = now(), revoke_reason = :reason
                WHERE user_id = :user AND revoked_at IS NULL AND absolute_expires_at > now()
                  AND (CAST(:session AS uuid) IS NULL OR id = :session)
            RETURNING id""",
            user=user,
            reason=reason,
            session=session,
        )
        for row in rows:
            data = {"session_id": str(row.id), "user_id": encode("usr", user), "reason": reason}
            await publish(connection, Event("session.revoked", PRODUCER, "session", row.id, 1, data, None, key=user))
        return [row.id for row in rows]

    async def _deny(self, sessions: list[UUID]) -> None:
        """Stop the access tokens of ended sessions. They expire on their own after ten minutes."""
        if not sessions:
            return
        try:
            await self._write_denied(sessions)
        except RedisError, OSError:
            log.warning("ended sessions are not in Redis yet, trying again")
            task = asyncio.create_task(self._deny_later(sessions))
            self._background.add(task)
            task.add_done_callback(self._background.discard)

    async def _write_denied(self, sessions: list[UUID]) -> None:
        async with self._redis.pipeline(transaction=False) as pipe:
            for session in sessions:
                pipe.set(f"revoked:{session}", "1", ex=int(ACCESS_TTL.total_seconds()) + 60)
            await pipe.execute()

    async def _deny_later(self, sessions: list[UUID]) -> None:
        for _ in range(int(ACCESS_TTL.total_seconds())):
            await asyncio.sleep(1)
            try:
                return await self._write_denied(sessions)
            except RedisError, OSError:
                continue

    async def session_active(self, session: UUID) -> bool:
        async with self._db.transaction() as connection:
            row = await fetch_one(
                connection,
                "SELECT 1 FROM sessions WHERE id = :id AND revoked_at IS NULL AND absolute_expires_at > now()",
                id=session,
            )
        return row is not None

    # Users

    async def user(self, user_id: UUID) -> Row[Any]:
        async with self._db.transaction() as connection:
            return await _load(connection, user_id)

    async def users(self, status: str | None, email: str | None, before: UUID | None, limit: int) -> Any:
        pattern = None
        if email:
            pattern = email.replace("\\", r"\\").replace("%", r"\%").replace("_", r"\_") + "%"
        async with self._db.transaction() as connection:
            return await fetch_all(
                connection,
                f"""{_USER} WHERE (CAST(:status AS text) IS NULL OR u.status = :status)
                             AND (CAST(:pattern AS text) IS NULL OR lower(u.email) LIKE :pattern)
                             AND (CAST(:before AS uuid) IS NULL OR u.id < :before)
                           ORDER BY u.id DESC LIMIT :limit""",
                status=status,
                pattern=pattern,
                before=before,
                limit=limit + 1,
            )

    async def rename(self, actor: Principal, name: str, version: int) -> Row[Any]:
        async with self._db.transaction() as connection:
            user = await _load(connection, actor.uid, lock=True)
            if user.version != version:
                raise stale()
            await execute(
                connection,
                "UPDATE users SET full_name = :name, version = version + 1, updated_at = now() WHERE id = :id",
                name=name,
                id=user.id,
            )
            user = await _load(connection, user.id)
            await publish(connection, _event("user.profile_changed", user, masked_name=masked_name(name)))
            await audit.record(connection, PRODUCER, actor, "user.rename", "user", user.id)
            return user

    async def set_status(self, actor: Principal, user_id: UUID, suspend: bool, reason: str, client: Client) -> Row[Any]:
        if user_id == actor.user_id:
            raise forbidden("You cannot change your own status")
        ended: list[UUID] = []
        async with self._db.transaction() as connection:
            user = await _load(connection, user_id, lock=True)
            if (user.status == "SUSPENDED") == suspend:
                raise conflict("INVALID_STATUS", f"The user is {user.status}")
            status = "SUSPENDED" if suspend else "ACTIVE" if user.email_verified_at else "UNVERIFIED"
            await execute(
                connection,
                "UPDATE users SET status = :status, version = version + 1, updated_at = now() WHERE id = :id",
                status=status,
                id=user_id,
            )
            user = await _load(connection, user_id)
            await publish(connection, _event("user.status_changed", user, reason=reason))
            if suspend:
                ended = await self._revoke(connection, user_id, "USER_SUSPENDED")
            action = "user.suspend" if suspend else "user.reactivate"
            await audit.record(connection, PRODUCER, actor, action, "user", user_id, reason=reason, source_ip=client.ip)
        await self._deny(ended)
        return user

    async def set_roles(
        self, actor: Principal, user_id: UUID, roles: set[str], reason: str, version: int, client: Client
    ) -> Row[Any]:
        if user_id == actor.user_id:
            raise forbidden("You cannot change your own roles")
        async with self._db.transaction() as connection:
            user = await _load(connection, user_id, lock=True)
            if user.version != version:
                raise stale()
            before = set(user.roles)
            if before == roles:
                return user
            await execute(
                connection,
                "DELETE FROM user_roles WHERE user_id = :id AND role = ANY(:roles)",
                id=user_id,
                roles=sorted(before - roles),
            )
            for role in sorted(roles - before):
                await execute(
                    connection,
                    "INSERT INTO user_roles (user_id, role, granted_by) VALUES (:id, :role, :by)",
                    id=user_id,
                    role=role,
                    by=actor.user_id,
                )
            await execute(
                connection, "UPDATE users SET version = version + 1, updated_at = now() WHERE id = :id", id=user_id
            )
            user = await _load(connection, user_id)
            await publish(connection, _event("user.role_changed", user, changed_by=encode("usr", actor.uid)))
            ended = await self._revoke(connection, user_id, "ROLES_CHANGED")
            await audit.record(
                connection,
                PRODUCER,
                actor,
                "user.set_roles",
                "user",
                user_id,
                reason=reason,
                source_ip=client.ip,
                details={"before": sorted(before), "after": sorted(roles)},
            )
        await self._deny(ended)
        return user

    # Services

    async def service_token(self, client_id: str, secret: str, audience: str, scopes: list[str]) -> Tokens:
        async with self._db.transaction() as connection:
            client = await fetch_one(
                connection, "SELECT * FROM service_clients WHERE client_id = :id AND active", id=client_id
            )
        # The secret is a random 256-bit value, so a fast hash is enough
        digest = hashlib.sha256(secret.encode()).hexdigest()
        if not secrets.compare_digest(digest, client.secret_hash if client else "0" * 64) or client is None:
            raise unauthorized("The client is not known")
        allowed = set(client.scopes)
        if not set(scopes) <= allowed or any(AUDIENCES.get(s.split(":")[0]) != audience for s in scopes):
            raise forbidden("The client may not request these scopes")
        return Tokens(self._keys.service_token(client_id, audience, scopes), "", int(SERVICE_TTL.total_seconds()))

    async def seed_clients(self, hashes: dict[str, str]) -> None:
        async with self._db.transaction() as connection:
            for client_id, scopes in SERVICE_SCOPES.items():
                await execute(
                    connection,
                    """INSERT INTO service_clients (client_id, secret_hash, scopes, active)
                       VALUES (:id, :hash, :scopes, true) ON CONFLICT (client_id) DO UPDATE
                       SET secret_hash = excluded.secret_hash, scopes = excluded.scopes, rotated_at = now()""",
                    id=client_id,
                    hash=hashes[client_id],
                    scopes=scopes,
                )

    async def ensure_admin(self, email: str, password: str) -> None:
        """Create the first administrator. Does nothing if the address is in use."""
        hashed = await self._passwords.hash(password)
        user_id = new_id()
        async with self._db.transaction() as connection:
            created = await fetch_one(
                connection,
                """INSERT INTO users (id, email, full_name, password_hash)
                   VALUES (:id, :email, 'First Administrator', :hash)
                   ON CONFLICT (lower(email)) DO NOTHING RETURNING id""",
                id=user_id,
                email=email,
                hash=hashed,
            )
            if created is None:
                return
            await execute(connection, "INSERT INTO user_roles (user_id, role) VALUES (:id, 'ADMIN')", id=user_id)
            await self._activate(connection, user_id)
            await audit.record(connection, PRODUCER, None, "user.create_first_admin", "user", user_id)
