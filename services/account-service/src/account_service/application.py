"""Use cases of accounts. Lock order: verified user, then account, then approval."""

import json
import secrets
from collections.abc import Callable, Sequence
from typing import Any
from uuid import UUID

from dtps_kit import audit
from dtps_kit.auth import CUSTOMER, Principal
from dtps_kit.db import Database, execute, fetch_all, fetch_one
from dtps_kit.errors import ApiError, conflict, forbidden, invalid, not_found
from dtps_kit.events import Event, publish, timestamp
from dtps_kit.failpoints import failpoint
from dtps_kit.http import ServiceClient
from dtps_kit.idempotency import claim, fingerprint, replay, save_response
from dtps_kit.ids import encode, new_id
from dtps_kit.money import Money
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from account_service.domain import (
    APPROVAL_LIFE,
    MAX_ACCOUNTS,
    SUPPORTED_CURRENCIES,
    AccountState,
    Limits,
    TransactionType,
    ValidationResult,
    validate,
)

PRODUCER = "account-service"
# An old request is shown as expired even before anything has changed its row
_APPROVAL = """SELECT id, account_id, per_transfer_limit, daily_limit, reason, requested_by, decided_by, expires_at,
                      created_at, CASE WHEN status = 'PENDING' AND expires_at <= now() THEN 'EXPIRED' ELSE status END
                      AS status FROM limit_approvals"""


def money(value: Any, currency: str) -> str:
    return str(Money(value, currency))


def event(name: str, account: Any, **extra: Any) -> Event:
    data = {
        "account_id": encode("acc", account.id),
        "owner_id": encode("usr", account.owner_id),
        "type": account.type,
        "currency": account.currency,
        "status": account.status,
        "limits": {
            "per_transfer_limit": money(account.per_transfer_limit, account.currency),
            "daily_limit": money(account.daily_limit, account.currency),
        },
        "created_at": timestamp(account.created_at),
    }
    return Event(name, PRODUCER, "account", account.id, account.version, data | extra, "acc")


async def lock_account(connection: AsyncConnection, account_id: UUID) -> Row[Any]:
    account = await fetch_one(connection, "SELECT * FROM accounts WHERE id = :id FOR UPDATE", id=account_id)
    if account is None:
        raise not_found()
    return account


async def add_history(
    connection: AsyncConnection, account: UUID, field: str, old: Any, new: Any, reason: str, by: UUID
) -> None:
    await execute(
        connection,
        """INSERT INTO account_history (account_id, field, old_value, new_value, reason, changed_by)
           VALUES (:account, :field, CAST(:old AS jsonb), CAST(:new AS jsonb), :reason, :by)""",
        account=account,
        field=field,
        old=json.dumps(old),
        new=json.dumps(new),
        reason=reason,
        by=by,
    )


async def change_status(connection: AsyncConnection, account: Any, status: str, reason: str, by: UUID) -> Row[Any]:
    changed = (
        await execute(
            connection,
            """UPDATE accounts SET status = :status, version = version + 1, updated_at = now()
                WHERE id = :id RETURNING *""",
            status=status,
            id=account.id,
        )
    ).one()
    await add_history(connection, account.id, "status", {"status": account.status}, {"status": status}, reason, by)
    name = "account.activated" if account.status == "PENDING_ACTIVATION" else "account.status_changed"
    await publish(connection, event(name, changed, **({} if name == "account.activated" else {"reason": reason})))
    return changed


class Accounts:
    def __init__(self, db: Database, ledger: ServiceClient) -> None:
        self._db, self._ledger = db, ledger

    async def open(
        self, actor: Principal, key: str, request: dict[str, Any], render: Callable[[Any], str]
    ) -> tuple[Any, bool]:
        """The stored response body, and whether it is a replay."""
        owner: UUID = request["owner_id"] or actor.uid
        if owner != actor.uid and not actor.sees_all("accounts:create"):
            raise forbidden("You can open accounts only for yourself")
        if owner == actor.uid and CUSTOMER not in actor.roles:
            raise invalid("owner_id", "REQUIRED", "Choose the customer who will own the account")
        if request["currency"] not in SUPPORTED_CURRENCIES:
            raise invalid("currency", "UNSUPPORTED_CURRENCY", "This currency is not supported")
        digest = fingerprint("open_account", {**request, "owner_id": encode("usr", owner)})
        account_id = new_id()

        async def work(connection: AsyncConnection) -> tuple[Any, bool]:
            if not await claim(connection, actor.uid, key, digest, "account", account_id, 201):
                known = await replay(connection, actor.uid, key, digest)
                if known is None:
                    raise RuntimeError("the claimed key has disappeared")
                _, body, resource = known
                # After 90 days the body is gone, and the current state is returned (Blueprint 3.1)
                return body or json.loads(render(await lock_account(connection, resource))), True
            account = await self._create(connection, actor, account_id, owner, request)
            body = render(account)
            await save_response(connection, actor.uid, key, body)
            return json.loads(body), False

        result = await self._db.run(work)
        failpoint("account.after_create")
        return result

    async def _create(
        self, connection: AsyncConnection, actor: Principal, account_id: UUID, owner: UUID, request: dict[str, Any]
    ) -> Row[Any]:
        # The lock makes requests for the same owner wait, so the maximum holds
        user = await fetch_one(connection, "SELECT * FROM verified_users WHERE user_id = :id FOR UPDATE", id=owner)
        if user is None:
            if owner == actor.uid:
                # Only verified users can log in, so the event with this user has not arrived yet
                raise ApiError(503, "PROFILE_NOT_READY", "Your profile is being prepared. Try again", retry_after=2)
            raise invalid("owner_id", "OWNER_NOT_VERIFIED", "The owner is not a verified user")
        if user.status != "ACTIVE":
            raise conflict("OWNER_NOT_ACTIVE", "The owner is not active")
        owned = await fetch_all(
            connection, "SELECT 1 FROM accounts WHERE owner_id = :owner AND status <> 'CLOSED'", owner=owner
        )
        if len(owned) >= MAX_ACCOUNTS:
            raise conflict("TOO_MANY_ACCOUNTS", f"A customer can have {MAX_ACCOUNTS} accounts")
        for _ in range(5):
            account = await fetch_one(
                connection,
                """INSERT INTO accounts (id, owner_id, account_number, type, currency, display_name, owner_masked_name)
                   VALUES (:id, :owner, :number, :type, :currency, :name, :masked)
                   ON CONFLICT (account_number) DO NOTHING RETURNING *""",
                id=account_id,
                owner=owner,
                number=f"{secrets.randbelow(9 * 10**11) + 10**11}",
                type=request["type"],
                currency=request["currency"],
                name=request["display_name"],
                masked=user.masked_name,
            )
            if account is not None:
                break
        else:
            raise RuntimeError("no free account number was found")
        await add_history(connection, account.id, "status", None, {"status": account.status}, "Opened", actor.uid)
        await publish(connection, event("account.created", account))
        await audit.record(connection, PRODUCER, actor, "account.open", "account", account.id)
        return account

    async def list(
        self, actor: Principal, status: str | None, owner: UUID | None, before: UUID | None, limit: int
    ) -> Sequence[Row[Any]]:
        own = None if actor.sees_all("accounts:read") else actor.uid
        async with self._db.transaction() as connection:
            return await fetch_all(
                connection,
                """SELECT * FROM accounts
                    WHERE (CAST(:own AS uuid) IS NULL OR owner_id = :own)
                      AND (CAST(:owner AS uuid) IS NULL OR owner_id = :owner)
                      AND (CAST(:status AS text) IS NULL OR status = :status)
                      AND (CAST(:before AS uuid) IS NULL OR id < :before)
                    ORDER BY id DESC LIMIT :limit""",
                own=own,
                owner=owner,
                status=status,
                before=before,
                limit=limit + 1,
            )

    async def _visible(
        self, connection: AsyncConnection, actor: Principal, account_id: UUID, permission: str
    ) -> Row[Any]:
        account = await fetch_one(connection, "SELECT * FROM accounts WHERE id = :id", id=account_id)
        if account is None or (account.owner_id != actor.uid and not actor.sees_all(permission)):
            raise not_found()
        return account

    async def get(self, actor: Principal, account_id: UUID) -> Row[Any]:
        async with self._db.transaction() as connection:
            return await self._visible(connection, actor, account_id, "accounts:read")

    async def history(self, actor: Principal, account_id: UUID, before: int | None, limit: int) -> Sequence[Row[Any]]:
        async with self._db.transaction() as connection:
            await self._visible(connection, actor, account_id, "accounts:read-history")
            return await fetch_all(
                connection,
                """SELECT * FROM account_history WHERE account_id = :id
                      AND (CAST(:before AS bigint) IS NULL OR id < :before) ORDER BY id DESC LIMIT :limit""",
                id=account_id,
                before=before,
                limit=limit + 1,
            )

    async def lookup(self, number: str) -> Row[Any]:
        async with self._db.transaction() as connection:
            account = await fetch_one(
                connection,
                "SELECT * FROM accounts WHERE account_number = :number AND status = 'ACTIVE'",
                number=number,
            )
        if account is None:
            raise not_found()
        return account

    async def close(self, actor: Principal, account_id: UUID, reason: str) -> Row[Any]:
        async with self._db.transaction() as connection:
            account = await self._visible(connection, actor, account_id, "accounts:close")
        if account.status != "ACTIVE":
            raise conflict("INVALID_STATUS", f"The account is {account.status}")
        # The ledger decides, under its own lock. From then on it accepts no entries (BR-20)
        answer = await self._ledger.call(
            "POST", f"/internal/v1/ledger-accounts/{encode('acc', account_id)}/close", "ledger:close-account"
        )
        if answer["result"] != "CLOSED":
            raise conflict("BALANCE_NOT_ZERO", "The account still has a balance or reserved money")
        failpoint("account.after_ledger_close")
        async with self._db.transaction() as connection:
            account = await lock_account(connection, account_id)
            if account.status == "CLOSED":
                return account
            # The ledger account is closed for good, so this also completes if someone suspended it meanwhile
            changed = await change_status(connection, account, "CLOSED", reason, actor.uid)
            await audit.record(connection, PRODUCER, actor, "account.close", "account", account_id, reason=reason)
            return changed

    async def set_suspended(self, actor: Principal, account_id: UUID, suspend: bool, reason: str) -> Row[Any]:
        needed, status = ("ACTIVE", "SUSPENDED") if suspend else ("SUSPENDED", "ACTIVE")
        async with self._db.transaction() as connection:
            account = await lock_account(connection, account_id)
            if account.status != needed:
                raise conflict("INVALID_STATUS", f"The account is {account.status}")
            changed = await change_status(connection, account, status, reason, actor.uid)
            action = "account.suspend" if suspend else "account.reactivate"
            await audit.record(connection, PRODUCER, actor, action, "account", account_id, reason=reason)
            return changed

    # Limits

    async def change_limits(
        self, actor: Principal, account_id: UUID, limits: Limits, reason: str
    ) -> tuple[Row[Any], bool]:
        """The changed account, or the approval request and True."""
        if not limits.consistent:
            raise invalid("daily_limit", "LIMITS_INCONSISTENT", "The daily limit must not be below the transfer limit")
        async with self._db.transaction() as connection:
            account = await lock_account(connection, account_id)
            if account.status == "CLOSED":
                raise conflict("INVALID_STATUS", "The account is CLOSED")
            if not limits.needs_approval(Limits(account.per_transfer_limit, account.daily_limit)):
                return await self._apply_limits(connection, actor, account, limits, reason), False
            await execute(
                connection,
                """UPDATE limit_approvals SET status = 'EXPIRED'
                    WHERE account_id = :id AND status = 'PENDING' AND expires_at <= now()""",
                id=account_id,
            )
            if await fetch_one(
                connection,
                "SELECT 1 FROM limit_approvals WHERE account_id = :id AND status = 'PENDING' LIMIT 1",
                id=account_id,
            ):
                raise conflict("APPROVAL_PENDING", "Another limit change is waiting for approval")
            approval_id = new_id()
            await execute(
                connection,
                """INSERT INTO limit_approvals
                          (id, account_id, per_transfer_limit, daily_limit, reason, requested_by, expires_at)
                   VALUES (:id, :account, :per, :daily, :reason, :by, now() + :life)""",
                id=approval_id,
                account=account_id,
                per=limits.per_transfer,
                daily=limits.daily,
                reason=reason,
                by=actor.uid,
                life=APPROVAL_LIFE,
            )
            await audit.record(
                connection, PRODUCER, actor, "account.request_limits", "approval", approval_id, reason=reason
            )
            return (await execute(connection, f"{_APPROVAL} WHERE id = :id", id=approval_id)).one(), True

    @staticmethod
    async def _apply_limits(
        connection: AsyncConnection, actor: Principal, account: Any, limits: Limits, reason: str
    ) -> Row[Any]:
        changed = (
            await execute(
                connection,
                """UPDATE accounts SET per_transfer_limit = :per, daily_limit = :daily, version = version + 1,
                                       updated_at = now() WHERE id = :id RETURNING *""",
                per=limits.per_transfer,
                daily=limits.daily,
                id=account.id,
            )
        ).one()

        def show(row: Any) -> dict[str, str]:
            return {
                "per_transfer_limit": money(row.per_transfer_limit, row.currency),
                "daily_limit": money(row.daily_limit, row.currency),
            }

        await add_history(connection, account.id, "limits", show(account), show(changed), reason, actor.uid)
        await publish(connection, event("account.limits_changed", changed))
        await audit.record(
            connection,
            PRODUCER,
            actor,
            "account.change_limits",
            "account",
            account.id,
            reason=reason,
            details={"before": show(account), "after": show(changed)},
        )
        return changed

    async def approvals(self, status: str | None, before: UUID | None, limit: int) -> Sequence[Row[Any]]:
        async with self._db.transaction() as connection:
            return await fetch_all(
                connection,
                f"""SELECT * FROM ({_APPROVAL}) a WHERE (CAST(:status AS text) IS NULL OR status = :status)
                       AND (CAST(:before AS uuid) IS NULL OR id < :before) ORDER BY id DESC LIMIT :limit""",  # noqa: S608  constant text
                status=status,
                before=before,
                limit=limit + 1,
            )

    async def decide(self, actor: Principal, approval_id: UUID, approve: bool, reason: str) -> Row[Any]:
        async with self._db.transaction() as connection:
            found = await fetch_one(connection, "SELECT account_id FROM limit_approvals WHERE id = :id", id=approval_id)
            if found is None:
                raise not_found()
            account = await lock_account(connection, found.account_id)
            await execute(connection, "SELECT 1 FROM limit_approvals WHERE id = :id FOR UPDATE", id=approval_id)
            approval = (await execute(connection, f"{_APPROVAL} WHERE id = :id", id=approval_id)).one()
            if approval.requested_by == actor.uid:
                raise forbidden("Another person must decide your request")
            if approval.status != "PENDING":
                raise conflict("INVALID_STATUS", f"The request is {approval.status}")
            if approve and account.status == "CLOSED":
                raise conflict("INVALID_STATUS", "The account is CLOSED")
            await execute(
                connection,
                "UPDATE limit_approvals SET status = :status, decided_by = :by, decided_at = now() WHERE id = :id",
                status="APPROVED" if approve else "REJECTED",
                by=actor.uid,
                id=approval_id,
            )
            if approve:
                limits = Limits(approval.per_transfer_limit, approval.daily_limit)
                await self._apply_limits(connection, actor, account, limits, approval.reason)
            action = "account.approve_limits" if approve else "account.reject_limits"
            await audit.record(connection, PRODUCER, actor, action, "approval", approval_id, reason=reason)
            return (await execute(connection, f"{_APPROVAL} WHERE id = :id", id=approval_id)).one()

    # Used by the Transaction Service

    async def validate_transfer(
        self, kind: TransactionType, initiated_by: UUID, source: UUID | None, destination: UUID | None, amount: Money
    ) -> tuple[ValidationResult, AccountState | None, AccountState | None]:
        async with self._db.transaction() as connection:
            rows = await fetch_all(
                connection,
                """SELECT a.*, u.status AS owner_status FROM accounts a
                     LEFT JOIN verified_users u ON u.user_id = a.owner_id WHERE a.id = ANY(:ids)""",
                ids=[i for i in (source, destination) if i],
            )
        states = {
            r.id: AccountState(
                r.id, r.owner_id, r.status, r.currency, Limits(r.per_transfer_limit, r.daily_limit), r.owner_status
            )
            for r in rows
        }
        given = states.get(source) if source else None, states.get(destination) if destination else None
        # An unknown account is not the same as an account that was left out
        if source and given[0] is None:
            return "ACCOUNT_NOT_ACTIVE", *given
        if destination and given[1] is None:
            return "DESTINATION_UNAVAILABLE", *given
        return validate(kind, initiated_by, *given, amount), *given
