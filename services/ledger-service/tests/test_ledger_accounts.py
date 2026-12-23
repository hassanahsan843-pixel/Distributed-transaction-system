"""Ledger accounts and balances against real PostgreSQL."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from dtps_kit.events import Event, timestamp
from dtps_kit.ids import encode, new_id
from ledger_service.main import service
from support import Running, as_service, running, signed_in

pytestmark = pytest.mark.docker


@pytest.fixture
async def ledger() -> AsyncIterator[Running]:
    async with running(service) as started:
        yield started


def account_event(name: str, account: UUID, owner: UUID, version: int, status: str) -> dict[str, Any]:
    data: dict[str, Any] = {
        "account_id": encode("acc", account),
        "owner_id": encode("usr", owner),
        "type": "CHECKING",
        "currency": "USD",
        "status": status,
        "limits": {"per_transfer_limit": "1.00", "daily_limit": "1.00"},
        "created_at": timestamp(datetime.now(UTC)),
    } | ({"reason": "x"} if name == "account.status_changed" else {})
    return Event(name, "account-service", "account", account, version, data, "acc").envelope()


async def test_event_opens_one_account_with_zero_balance(ledger: Running) -> None:
    account, owner = new_id(), new_id()
    first = account_event("account.created", account, owner, 1, "PENDING_ACTIVATION")
    replayed = account_event("account.created", account, owner, 1, "PENDING_ACTIVATION")
    assert await ledger.receive(first, first, replayed) == ["processed", "duplicate", "processed"]
    opened = await ledger.events("ledger.account_opened")
    assert [e["causation_id"] for e in opened] == [first["event_id"]]
    path = f"/api/v1/accounts/{encode('acc', account)}/balance"
    balance = (await ledger.http.get(path, headers=signed_in("CUSTOMER", user=owner))).json()
    assert (balance["posted"], balance["held"], balance["available"], balance["version"]) == ("0.00", "0.00", "0.00", 0)
    assert (await ledger.http.get(path, headers=signed_in("CUSTOMER"))).status_code == 404
    assert (await ledger.http.get(path, headers=signed_in("AUDITOR"))).status_code == 200
    system = "/api/v1/accounts/acc_00000000000070008000000000000001/balance"
    assert (await ledger.http.get(system, headers=signed_in("AUDITOR"))).status_code == 404


async def test_status_follows_versions_and_closed_is_final(ledger: Running) -> None:
    account, owner = new_id(), new_id()
    name = "account.status_changed"

    async def status() -> str:
        return str((await ledger.rows("SELECT status FROM ledger_accounts WHERE id = :id", id=account))[0].status)

    async def set_balance(posted: int, held: int) -> None:
        statement = "UPDATE balance_projections SET posted = :posted, held = :held WHERE ledger_account_id = :id"
        await ledger.change(statement, posted=posted, held=held, id=account)

    await ledger.receive(account_event("account.created", account, owner, 1, "PENDING_ACTIVATION"))
    await ledger.receive(account_event(name, account, owner, 4, "SUSPENDED"))
    await ledger.receive(account_event(name, account, owner, 3, "ACTIVE"))
    assert await status() == "SUSPENDED", "an older event arrives late"
    await ledger.receive(account_event(name, account, owner, 5, "CLOSED"))
    assert await status() == "SUSPENDED", "only the ledger itself can close"

    path = f"/internal/v1/ledger-accounts/{encode('acc', account)}/close"
    caller = as_service("ledger-service", "ledger:close-account")
    for held in (0, 5):
        await set_balance(5, held)
        assert (await ledger.http.post(path, headers=caller)).json() == {"result": "BALANCE_NOT_ZERO"}
    await set_balance(0, 0)
    for _ in range(2):
        assert (await ledger.http.post(path, headers=caller)).json() == {"result": "CLOSED"}
    await ledger.receive(account_event(name, account, owner, 6, "ACTIVE"))
    assert await status() == "CLOSED"
    unknown = f"/internal/v1/ledger-accounts/{encode('acc', new_id())}/close"
    assert (await ledger.http.post(unknown, headers=caller)).status_code == 404
