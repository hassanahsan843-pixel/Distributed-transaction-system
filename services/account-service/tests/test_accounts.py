"""Accounts against real PostgreSQL and Redis. The ledger is replaced at the HTTP client."""

import asyncio
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from account_service.domain import AccountState, Limits, validate
from account_service.main import service
from dtps_kit.auth import Principal
from dtps_kit.errors import ApiError
from dtps_kit.events import Event
from dtps_kit.http import UnknownOutcome
from dtps_kit.ids import decode, encode, new_id
from dtps_kit.money import Money
from support import Running, as_service, running, signed_in

pytestmark = pytest.mark.docker
BODY = {"type": "CHECKING", "currency": "USD", "display_name": "Daily money"}


class FakeLedger:
    def __init__(self) -> None:
        self.answer: Any = {"result": "CLOSED"}

    async def call(self, *_: Any, **__: Any) -> Any:
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
async def accounts() -> AsyncIterator[Running]:
    async with running(service) as started:
        started.resources.extra["accounts"]._ledger = FakeLedger()
        yield started


def user_event(user: UUID, name: str = "user.verified", version: int = 2, **data: Any) -> dict[str, Any]:
    content = {"user_id": encode("usr", user), "status": "ACTIVE", "roles": ["CUSTOMER"]} | data
    if name in {"user.verified", "user.profile_changed"}:
        content.setdefault("masked_name", "A*** K***")
    return Event(name, "identity-service", "user", user, version, content, "usr").envelope()


def ledger_opened(account: str) -> dict[str, Any]:
    data = {"account_id": account, "currency": "USD"}
    identifier = decode("acc", account)
    return Event("ledger.account_opened", "ledger-service", "ledger_account", identifier, 0, data, "acc").envelope()


async def customer(app: Running) -> tuple[UUID, dict[str, str]]:
    user = new_id()
    assert await app.receive(user_event(user)) == ["processed"]
    return user, signed_in("CUSTOMER", user=user)


async def open_account(app: Running, headers: dict[str, str], key: str | None = None, **changes: Any) -> Any:
    given = headers | {"Idempotency-Key": key or uuid4().hex}
    return await app.http.post("/api/v1/accounts", json=BODY | changes, headers=given)


async def active(app: Running, headers: dict[str, str]) -> dict[str, Any]:
    account = (await open_account(app, headers)).json()
    await app.receive(ledger_opened(account["id"]))
    return dict((await app.http.get(f"/api/v1/accounts/{account['id']}", headers=headers)).json())


async def test_opening_an_account(accounts: Running) -> None:
    user, headers = await customer(accounts)
    response = await open_account(accounts, headers)
    account = response.json()
    assert response.status_code == 201
    assert response.headers["location"] == f"/api/v1/accounts/{account['id']}"
    assert (account["status"], account["owner_id"]) == ("PENDING_ACTIVATION", encode("usr", user))
    assert (account["per_transfer_limit"], account["daily_limit"]) == ("10000.00", "25000.00")

    opened, again = ledger_opened(account["id"]), ledger_opened(account["id"])
    assert await accounts.receive(opened, opened, again) == ["processed", "duplicate", "processed"]
    found = await accounts.http.get(f"/api/v1/accounts/{account['id']}", headers=headers)
    assert (found.json()["status"], found.headers["etag"]) == ("ACTIVE", '"2"')
    assert len(await accounts.events("account.activated")) == 1
    changes = (await accounts.http.get(f"/api/v1/accounts/{account['id']}/history", headers=headers)).json()["items"]
    assert [c["new_value"]["status"] for c in changes] == ["ACTIVE", "PENDING_ACTIVATION"]


async def test_same_key_opens_one_account(accounts: Running) -> None:
    _, headers = await customer(accounts)
    key = uuid4().hex
    responses = await asyncio.gather(*(open_account(accounts, headers, key) for _ in range(8)))
    assert {r.status_code for r in responses} == {201}
    assert len({r.json()["id"] for r in responses}) == 1
    assert sum("idempotency-replayed" in r.headers for r in responses) == 7
    assert len(await accounts.rows("SELECT 1 FROM accounts")) == len(await accounts.events("account.created")) == 1
    reused = await open_account(accounts, headers, key, display_name="Other")
    assert (reused.status_code, reused.json()["code"]) == (422, "IDEMPOTENCY_KEY_REUSED")
    _, other = await customer(accounts)
    assert (await open_account(accounts, other, key)).json()["id"] != responses[0].json()["id"]


@pytest.mark.parametrize("key", [None, "short", "x" * 129, "with a space in it"])
async def test_bad_keys(accounts: Running, key: str | None) -> None:
    _, headers = await customer(accounts)
    given = headers | ({"Idempotency-Key": key} if key else {})
    assert (await accounts.http.post("/api/v1/accounts", json=BODY, headers=given)).status_code == 400


async def test_failed_request_does_not_use_up_the_key(accounts: Running) -> None:
    user = new_id()
    headers, key = signed_in("CUSTOMER", user=user), uuid4().hex
    early = await open_account(accounts, headers, key)
    assert (early.status_code, early.json()["code"], early.headers["retry-after"]) == (503, "PROFILE_NOT_READY", "2")
    await accounts.receive(user_event(user))
    assert (await open_account(accounts, headers, key)).status_code == 201


async def test_ten_accounts_even_when_opened_at_the_same_time(accounts: Running) -> None:
    user, _ = await customer(accounts)
    actor = Principal("USER", user, new_id(), frozenset({"CUSTOMER"}))
    cases = accounts.resources.extra["accounts"]

    async def one() -> str:
        try:
            await cases.open(actor, uuid4().hex, BODY | {"owner_id": None}, lambda _: "{}")
        except ApiError as error:
            return error.code
        return "OPENED"

    results = await asyncio.gather(*(one() for _ in range(14)))
    assert sorted(results) == ["OPENED"] * 10 + ["TOO_MANY_ACCOUNTS"] * 4


async def test_who_can_open_for_whom(accounts: Running) -> None:
    user, headers = await customer(accounts)
    other, _ = await customer(accounts)
    owner = encode("usr", user)
    assert (await open_account(accounts, headers, owner_id=encode("usr", other))).status_code == 403
    admin = signed_in("ADMIN")
    assert (await open_account(accounts, admin)).status_code == 422, "an administrator is not a customer"
    assert (await open_account(accounts, admin, owner_id=owner)).json()["owner_id"] == owner
    assert (await open_account(accounts, admin, owner_id=encode("usr", new_id()))).status_code == 422
    assert (await open_account(accounts, headers, currency="EUR")).status_code == 422
    await accounts.receive(user_event(user, "user.status_changed", 3, status="SUSPENDED", reason="x"))
    assert (await open_account(accounts, headers)).json()["code"] == "OWNER_NOT_ACTIVE"


async def test_other_customers_accounts_do_not_exist(accounts: Running) -> None:
    _, headers = await customer(accounts)
    _, stranger = await customer(accounts)
    account = await active(accounts, headers)
    path = f"/api/v1/accounts/{account['id']}"
    missing = f"/api/v1/accounts/{encode('acc', new_id())}"
    for method, suffix, body in (("GET", "", None), ("GET", "/history", None), ("POST", "/close", {"reason": "mine"})):
        a = await accounts.http.request(method, path + suffix, json=body, headers=stranger)
        b = await accounts.http.request(method, missing + suffix, json=body, headers=stranger)
        assert a.status_code == b.status_code == 404
        assert a.json()["title"] == b.json()["title"]
    listed = await accounts.http.get("/api/v1/accounts", params={"owner_id": account["owner_id"]}, headers=stranger)
    assert listed.json()["items"] == []
    assert len((await accounts.http.get("/api/v1/accounts", headers=signed_in("AUDITOR"))).json()["items"]) == 1


async def test_lookup_shows_little_and_is_limited(accounts: Running) -> None:
    user, headers = await customer(accounts)
    account = await active(accounts, headers)
    _, sender = await customer(accounts)

    async def find(number: str) -> Any:
        return await accounts.http.post("/api/v1/accounts/lookup", json={"account_number": number}, headers=sender)

    found = await find(account["account_number"])
    assert found.json() == {"account_id": account["id"], "masked_name": "A*** K***", "currency": "USD"}
    await accounts.receive(user_event(user, "user.profile_changed", 5, masked_name="B*** K***"))
    await accounts.receive(user_event(user, "user.profile_changed", 4, masked_name="OLD***"))
    assert (await find(account["account_number"])).json()["masked_name"] == "B*** K***"
    codes = [(await find("000000000000")).status_code for _ in range(9)]
    assert codes == [404] * 8 + [429]


async def test_suspension_and_reactivation(accounts: Running) -> None:
    _, headers = await customer(accounts)
    account = await active(accounts, headers)
    admin, path = signed_in("ADMIN"), f"/api/v1/admin/accounts/{account['id']}"
    results = await asyncio.gather(
        *(accounts.http.post(f"{path}/suspend", json={"reason": "Fraud"}, headers=admin) for _ in range(4))
    )
    assert sorted(r.status_code for r in results) == [200, 409, 409, 409]
    event = (await accounts.events("account.status_changed"))[0]
    assert (event["data"]["status"], event["data"]["reason"], event["aggregate_version"]) == ("SUSPENDED", "Fraud", 3)
    body = {"account_number": account["account_number"]}
    assert (await accounts.http.post("/api/v1/accounts/lookup", json=body, headers=headers)).status_code == 404
    closing = f"/api/v1/accounts/{account['id']}/close"
    assert (await accounts.http.post(closing, json={"reason": "Bye"}, headers=headers)).status_code == 409
    again = await accounts.http.post(f"{path}/reactivate", json={"reason": "Checked"}, headers=admin)
    assert again.json()["status"] == "ACTIVE"
    assert (await accounts.http.post(f"{path}/suspend", json={"reason": " "}, headers=admin)).status_code == 422


async def test_closing_follows_the_ledger(accounts: Running) -> None:
    _, headers = await customer(accounts)
    account = await active(accounts, headers)
    ledger = accounts.resources.extra["accounts"]._ledger
    path = f"/api/v1/accounts/{account['id']}"

    async def close() -> Any:
        return await accounts.http.post(f"{path}/close", json={"reason": "Bye"}, headers=headers)

    ledger.answer = {"result": "BALANCE_NOT_ZERO"}
    assert (await close()).json()["code"] == "BALANCE_NOT_ZERO"
    ledger.answer = UnknownOutcome("timeout")
    assert (await close()).status_code == 503
    assert (await accounts.http.get(path, headers=headers)).json()["status"] == "ACTIVE"
    ledger.answer = {"result": "CLOSED"}
    assert (await close()).json()["status"] == "CLOSED"
    assert (await close()).status_code == 409, "closure is final"


async def test_limits_need_a_second_person(accounts: Running) -> None:
    _, headers = await customer(accounts)
    account = await active(accounts, headers)
    maker, checker = signed_in("ADMIN"), signed_in("ADMIN")

    async def ask(per: str, daily: str) -> Any:
        body = {"per_transfer_limit": per, "daily_limit": daily, "reason": "Asked by phone"}
        return await accounts.http.post(f"/api/v1/admin/accounts/{account['id']}/limits", json=body, headers=maker)

    async def decide(approval: str, verb: str, who: dict[str, str]) -> Any:
        path = f"/api/v1/limit-approvals/{approval}/{verb}"
        return await accounts.http.post(path, json={"reason": "Checked"}, headers=who)

    lower = await ask("500.00", "1000")
    assert (lower.status_code, lower.json()["per_transfer_limit"]) == (200, "500.00")
    assert (await ask("10000.00", "25000.00")).status_code == 200, "back to the default needs no approval"
    for wrong in (("0", "1"), ("2.00", "1.00"), ("1.001", "5.00"), ("-1", "5"), ("1e3", "9999")):
        assert (await ask(*wrong)).status_code == 422

    waiting = await ask("20000.00", "50000.00")
    assert (waiting.status_code, waiting.json()["status"]) == (202, "PENDING")
    assert (await ask("30000.00", "50000.00")).json()["code"] == "APPROVAL_PENDING"
    approval = waiting.json()["id"]
    assert (await decide(approval, "approve", maker)).status_code == 403
    results = await asyncio.gather(*(decide(approval, "approve", checker) for _ in range(3)))
    assert sorted(r.status_code for r in results) == [200, 409, 409]
    now = (await accounts.http.get(f"/api/v1/accounts/{account['id']}", headers=headers)).json()
    assert (now["per_transfer_limit"], now["daily_limit"]) == ("20000.00", "50000.00")

    second = (await ask("90000.00", "90000.00")).json()
    await accounts.change("UPDATE limit_approvals SET expires_at = now() - interval '1 s' WHERE status = 'PENDING'")
    assert (await decide(second["id"], "approve", checker)).json()["code"] == "INVALID_STATUS"
    listed = await accounts.http.get("/api/v1/limit-approvals", params={"status": "EXPIRED"}, headers=checker)
    assert [a["id"] for a in listed.json()["items"]] == [second["id"]]
    third = await ask("90000.00", "90000.00")
    assert third.status_code == 202, "an expired request does not block"
    assert (await decide(third.json()["id"], "reject", maker)).status_code == 403
    refused = await decide(third.json()["id"], "reject", checker)
    assert (refused.status_code, refused.json()["status"]) == (200, "REJECTED")
    assert (await decide(third.json()["id"], "approve", checker)).json()["code"] == "INVALID_STATUS"
    now = (await accounts.http.get(f"/api/v1/accounts/{account['id']}", headers=headers)).json()
    assert (now["per_transfer_limit"], now["daily_limit"]) == ("20000.00", "50000.00"), "nothing changed"


async def test_validation_endpoint(accounts: Running) -> None:
    owner, headers = await customer(accounts)
    source, target = await active(accounts, headers), await active(accounts, headers)
    body: dict[str, Any] = {
        "transaction_type": "TRANSFER",
        "initiated_by": encode("usr", owner),
        "source_account_id": source["id"],
        "destination_account_id": target["id"],
        "amount": "10.00",
        "currency": "USD",
    }

    async def check(audience: str = "account-service", **changes: Any) -> Any:
        caller = as_service(audience, "account:validate")
        path = "/internal/v1/accounts/validate-transfer"
        return await accounts.http.post(path, json=body | changes, headers=caller)

    good = (await check()).json()
    assert (good["result"], good["daily_limit"], good["source_owner_id"]) == ("VALID", "25000.00", body["initiated_by"])
    assert (await check(source_account_id=encode("acc", new_id()))).json()["result"] == "ACCOUNT_NOT_ACTIVE"
    assert (await check(destination_account_id=encode("acc", new_id()))).json()["result"] == "DESTINATION_UNAVAILABLE"
    assert (await check(currency="EUR")).json()["result"] == "CURRENCY_MISMATCH"
    assert (await check(amount="0.00")).status_code == 422
    assert (await check("ledger-service")).status_code == 401, "a token for another service"


OWNER, OTHER = new_id(), new_id()


def state(status: str = "ACTIVE", owner: UUID = OWNER, currency: str = "USD", user: str = "ACTIVE") -> AccountState:
    return AccountState(new_id(), owner, status, currency, Limits(Decimal(100), Decimal(200)), user)


SAME = state()


@pytest.mark.parametrize(
    ("kind", "source", "destination", "amount", "expected"),
    [
        ("TRANSFER", state(), state(owner=OTHER), "100.00", "VALID"),
        ("TRANSFER", state(), state(), "100.01", "LIMIT_EXCEEDED"),
        ("TRANSFER", state(owner=OTHER), state(), "1", "ACCOUNT_NOT_ACTIVE"),
        ("TRANSFER", None, state(), "1", "ACCOUNT_NOT_ACTIVE"),
        ("TRANSFER", state(), None, "1", "DESTINATION_UNAVAILABLE"),
        ("TRANSFER", state("SUSPENDED"), state(), "1", "ACCOUNT_NOT_ACTIVE"),
        ("TRANSFER", state(user="SUSPENDED"), state(), "1", "ACCOUNT_NOT_ACTIVE"),
        ("TRANSFER", state(), state("SUSPENDED"), "1", "DESTINATION_UNAVAILABLE"),
        ("TRANSFER", state(), state("PENDING_ACTIVATION"), "1", "DESTINATION_UNAVAILABLE"),
        ("TRANSFER", SAME, SAME, "1", "DESTINATION_UNAVAILABLE"),
        ("DEPOSIT", None, state(), "9999", "VALID"),
        ("DEPOSIT", None, state("SUSPENDED"), "1", "DESTINATION_UNAVAILABLE"),
        ("REVERSAL", state("SUSPENDED"), state("SUSPENDED"), "9999", "VALID"),
        ("REVERSAL", state("CLOSED"), state(), "1", "ACCOUNT_NOT_ACTIVE"),
        ("ADJUSTMENT", state(), None, "9999", "VALID"),
    ],
)
def test_transfer_rules(kind: Any, source: Any, destination: Any, amount: str, expected: str) -> None:
    assert validate(kind, OWNER, source, destination, Money.parse(amount, "USD")) == expected
