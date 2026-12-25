"""Holds and postings against real PostgreSQL. After every test, all balances must equal their entries."""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from dtps_kit.db import execute
from dtps_kit.ids import encode, new_id
from invariants import check_ledger
from ledger_service.domain import ADJUSTMENTS, CASH_CLEARING
from ledger_service.main import service
from support import Running, as_service, plain_url, running, signed_in

pytestmark = pytest.mark.docker
CALLER = as_service("ledger-service", "ledger:hold", "ledger:post", "ledger:read-statement", "ledger:close-account")


class Ledger:
    def __init__(self, app: Running) -> None:
        self.app = app

    async def call(self, path: str, body: dict[str, Any]) -> Any:
        # 503 means busy, and every command is safe to repeat
        while (
            response := await self.app.http.post(f"/internal/v1/{path}", json=body, headers=CALLER)
        ).status_code == 503:
            await asyncio.sleep(0.1)
        assert response.status_code == 200, response.text
        return response.json()

    async def account(self, funds: str | None = None) -> UUID:
        account = new_id()
        async with self.app.resources.db.transaction() as connection:
            await execute(
                connection,
                """INSERT INTO ledger_accounts (id, kind, code, owner_id, normal_side, currency)
                   VALUES (:id, 'CUSTOMER', :code, :id, 'CREDIT', 'USD')""",
                id=account,
                code=f"CUSTOMER_{account.hex}",
            )
            await execute(connection, "INSERT INTO balance_projections (ledger_account_id) VALUES (:id)", id=account)
        if funds:
            assert (await self.post("DEPOSIT", CASH_CLEARING, account, funds))["result"] == "POSTED"
        return account

    async def hold(self, account: UUID, amount: str, transaction: UUID | None = None, kind: str = "TRANSFER") -> Any:
        body = {"transaction_id": encode("txn", transaction or new_id()), "transaction_type": kind}
        body |= {"account_id": encode("acc", account), "amount": amount, "currency": "USD"}
        return await self.call("holds", body | {"ttl_seconds": 900})

    async def release(self, transaction: UUID, account: UUID, amount: str) -> Any:
        body = {"account_id": encode("acc", account), "amount": amount, "currency": "USD"}
        return await self.call(f"holds/{encode('txn', transaction)}/release", body)

    async def post(
        self,
        kind: str,
        debit: UUID,
        credit: UUID,
        amount: str,
        transaction: UUID | None = None,
        reverses: str | None = None,
    ) -> Any:
        body = {"transaction_id": encode("txn", transaction or new_id()), "journal_type": kind, "amount": amount}
        body |= {"debit_account_id": encode("acc", debit), "credit_account_id": encode("acc", credit)}
        extra = {"currency": "USD", "reverses_journal_id": reverses, "correlation_id": str(new_id())}
        return await self.call("journals", body | extra | {"description": None})

    async def transfer(self, source: UUID, target: UUID, amount: str, transaction: UUID | None = None) -> str:
        transaction = transaction or new_id()
        held = await self.hold(source, amount, transaction)
        if held["result"] != "ACTIVE":
            return str(held["result"])
        return str((await self.post("TRANSFER", source, target, amount, transaction))["result"])

    async def balance(self, account: UUID) -> tuple[str, str]:
        path = f"/api/v1/accounts/{encode('acc', account)}/balance"
        found = (await self.app.http.get(path, headers=signed_in("AUDITOR"))).json()
        return found["posted"], found["held"]


@pytest.fixture
async def ledger() -> AsyncIterator[Ledger]:
    async with running(service, pool_size=15) as started:
        yield Ledger(started)
        assert await asyncio.to_thread(check_ledger, plain_url(started, "owner")) == []


async def test_transfer_moves_the_exact_amount_once(ledger: Ledger) -> None:
    a, b, transaction = await ledger.account("100.00"), await ledger.account(), new_id()
    assert await ledger.hold(a, "30.10", transaction) == {"result": "ACTIVE", "replayed": False}
    assert await ledger.hold(a, "30.1", transaction) == {"result": "ACTIVE", "replayed": True}
    assert (await ledger.hold(a, "30.11", transaction))["result"] == "COMMAND_CONFLICT"
    assert await ledger.balance(a) == ("100.00", "30.10")
    first = await ledger.post("TRANSFER", a, b, "30.10", transaction)
    again = await ledger.post("TRANSFER", a, b, "30.10", transaction)
    assert (first["result"], first["replayed"], again) == ("POSTED", False, first | {"replayed": True})
    assert (await ledger.post("TRANSFER", a, b, "30.11", transaction))["result"] == "COMMAND_CONFLICT"
    assert (await ledger.post("TRANSFER", b, a, "30.10", transaction))["result"] == "COMMAND_CONFLICT"
    assert (await ledger.balance(a), await ledger.balance(b)) == (("69.90", "0.00"), ("30.10", "0.00"))
    captured = await ledger.release(transaction, a, "30.10")
    assert captured == {"result": "ALREADY_CAPTURED", "journal_id": first["journal_id"]}
    assert (await ledger.hold(a, "30.10", transaction))["result"] == "HOLD_CLOSED"

    causes = [e["data"]["cause"] for e in await ledger.app.events("ledger.balance_changed")]
    assert causes == ["POSTING", "HOLD_PLACED", "POSTING", "POSTING"]
    versions = [e["aggregate_version"] for e in await ledger.app.events("ledger.balance_changed")]
    assert versions == [1, 2, 3, 1]


async def test_release_before_hold_blocks_the_late_hold(ledger: Ledger) -> None:
    """CC-11"""
    a, transaction = await ledger.account("100.00"), new_id()
    for _ in range(2):
        assert (await ledger.release(transaction, a, "50.00"))["result"] == "RELEASED"
    assert (await ledger.hold(a, "50.00", transaction))["result"] == "HOLD_CLOSED"
    assert (await ledger.post("TRANSFER", a, await ledger.account(), "50.00", transaction))[
        "result"
    ] == "HOLD_NOT_ACTIVE"
    assert await ledger.balance(a) == ("100.00", "0.00")
    results = []
    for _ in range(15):
        transaction = new_id()
        held, released = await asyncio.gather(
            ledger.hold(a, "50.00", transaction), ledger.release(transaction, a, "50.00")
        )
        results.append(held["result"])
        assert released["result"] == "RELEASED"
        assert await ledger.balance(a) == ("100.00", "0.00"), "whoever was first, nothing stays held"
    assert set(results) <= {"ACTIVE", "HOLD_CLOSED"}


async def test_given_up_deposit_cannot_be_posted_later(ledger: Ledger) -> None:
    a = await ledger.account()
    for _ in range(15):
        transaction = new_id()
        posted, released = await asyncio.gather(
            ledger.post("DEPOSIT", CASH_CLEARING, a, "5.00", transaction),
            ledger.release(transaction, CASH_CLEARING, "5.00"),
        )
        outcome = posted["result"], released["result"]
        assert outcome in {("POSTED", "ALREADY_CAPTURED"), ("HOLD_NOT_ACTIVE", "RELEASED")}


async def test_refusals_change_nothing(ledger: Ledger) -> None:
    a, b, unknown = await ledger.account("100.00"), await ledger.account(), new_id()
    assert (await ledger.hold(a, "100.01"))["result"] == "INSUFFICIENT_FUNDS"
    assert (await ledger.hold(unknown, "1.00"))["result"] == "ACCOUNT_NOT_ACTIVE"
    assert (await ledger.hold(CASH_CLEARING, "1.00"))["result"] == "ACCOUNT_NOT_ACTIVE"
    assert (await ledger.post("TRANSFER", a, b, "1.00"))["result"] == "HOLD_NOT_ACTIVE"
    assert (await ledger.post("TRANSFER", CASH_CLEARING, b, "1.00"))["result"] == "COMMAND_CONFLICT"
    assert (await ledger.post("DEPOSIT", ADJUSTMENTS, b, "1.00"))["result"] == "COMMAND_CONFLICT"
    assert (await ledger.post("ADJUSTMENT", a, b, "1.00"))["result"] == "COMMAND_CONFLICT"
    assert (await ledger.post("REVERSAL", a, b, "1.00", reverses=encode("jrn", new_id())))[
        "result"
    ] == "COMMAND_CONFLICT"
    assert (await ledger.post("DEPOSIT", CASH_CLEARING, unknown, "1.00"))["result"] == "DESTINATION_UNAVAILABLE"

    transaction = new_id()
    await ledger.hold(a, "10.00", transaction)
    await ledger.app.change("UPDATE ledger_accounts SET status = 'SUSPENDED' WHERE id = :id", id=b)
    assert (await ledger.post("TRANSFER", a, b, "10.00", transaction))["result"] == "DESTINATION_UNAVAILABLE"
    assert await ledger.balance(a) == ("100.00", "10.00"), "the hold remains for the workflow to release"
    assert (await ledger.post("ADJUSTMENT", ADJUSTMENTS, b, "1.00"))["result"] == "POSTED", "an approved correction"
    for amount in ("0", "-1.00", "1.001", "1e2"):
        body = {"account_id": encode("acc", a), "amount": amount, "currency": "USD"}
        path = f"/internal/v1/holds/{encode('txn', new_id())}/release"
        assert (await ledger.app.http.post(path, json=body, headers=CALLER)).status_code == 422


async def test_reversal_mirrors_the_original_once(ledger: Ledger) -> None:
    a, b, transaction = await ledger.account("100.00"), await ledger.account(), new_id()
    await ledger.hold(a, "40.00", transaction)
    original = (await ledger.post("TRANSFER", a, b, "40.00", transaction))["journal_id"]

    async def reverse(debit: UUID, credit: UUID, amount: str, journal: str) -> tuple[str, str | None]:
        back = new_id()
        if debit != CASH_CLEARING:
            assert (await ledger.hold(debit, amount, back, "REVERSAL"))["result"] == "ACTIVE"
        answer = await ledger.post("REVERSAL", debit, credit, amount, back, journal)
        if answer["result"] != "POSTED":
            await ledger.release(back, debit, amount)
        return answer["result"], answer["journal_id"]

    assert (await reverse(b, a, "39.00", original))[0] == "COMMAND_CONFLICT"
    assert (await reverse(a, b, "40.00", original))[0] == "COMMAND_CONFLICT"
    result, journal = await reverse(b, a, "40.00", original)
    assert result == "POSTED"
    assert journal is not None
    assert (await ledger.balance(a), await ledger.balance(b)) == (("100.00", "0.00"), ("0.00", "0.00"))
    await ledger.transfer(a, b, "40.00")
    assert (await reverse(b, a, "40.00", original))[0] == "COMMAND_CONFLICT", "only once"
    assert (await reverse(a, b, "40.00", journal))[0] == "COMMAND_CONFLICT", "a reversal is final"
    headers = signed_in("AUDITOR")
    shown = (await ledger.app.http.get(f"/api/v1/ledger/journals/{journal}", headers=headers)).json()
    assert (shown["type"], shown["reverses_journal_id"], len(shown["entries"])) == ("REVERSAL", original, 2)


async def test_expired_hold_gives_money_back_and_cannot_be_posted(ledger: Ledger) -> None:
    a, b, transaction = await ledger.account("10.00"), await ledger.account(), new_id()
    await ledger.hold(a, "10.00", transaction)
    cases = ledger.app.resources.extra["ledger"]
    assert await cases.expire_holds() == 0
    await ledger.app.change("UPDATE holds SET expires_at = now() - interval '1 s'")
    assert sum(await asyncio.gather(cases.expire_holds(), cases.expire_holds())) == 1
    assert await ledger.balance(a) == ("10.00", "0.00")
    assert (await ledger.post("TRANSFER", a, b, "10.00", transaction))["result"] == "HOLD_NOT_ACTIVE"
    assert (await ledger.app.events("ledger.balance_changed"))[-1]["data"]["cause"] == "HOLD_EXPIRED"


async def test_changed_balances_are_calculated_from_the_entries_again(ledger: Ledger) -> None:
    a, b, c = await ledger.account("50.00"), await ledger.account("20.00"), await ledger.account("5.00")
    await ledger.hold(a, "30.00")
    change = (
        "UPDATE balance_projections SET posted = posted + :posted, held = held + :held WHERE ledger_account_id = :id"
    )
    cases = ledger.app.resources.extra["ledger"]
    assert await cases.recalculate() == []
    await ledger.app.change(change, posted=1000, held=-10, id=a)
    # Transfers go on at the same time, and none of them may be lost
    sent = [ledger.transfer(b, c, "1.00") for _ in range(8)]
    done, again, *_ = await asyncio.gather(cases.recalculate(), cases.recalculate(), *sent)
    assert [account for account, _ in done + again] == [a], "corrected once"
    assert [await ledger.balance(x) for x in (a, b, c)] == [("50.00", "30.00"), ("12.00", "0.00"), ("13.00", "0.00")]
    (record,) = await ledger.app.events("audit.recorded")
    assert (record["data"]["action"], record["data"]["target_id"]) == ("balance.recalculate", encode("acc", a))
    # Entries that cannot cover the holds need a person
    await ledger.app.change("UPDATE holds SET amount = 60 WHERE ledger_account_id = :id", id=a)
    ((account, result),) = await cases.recalculate()
    assert (account, result[:13]) == (a, "NOT corrected")
    await ledger.app.change("UPDATE holds SET amount = 30 WHERE ledger_account_id = :id", id=a)
    assert await cases.recalculate() == []


async def test_concurrent_transfers_never_overspend(ledger: Ledger) -> None:
    """CC-01 and CC-02 at the ledger"""
    a, b = await ledger.account("100.00"), await ledger.account()
    assert Counter(await asyncio.gather(*(ledger.transfer(a, b, "80.00") for _ in range(2)))) == {
        "POSTED": 1,
        "INSUFFICIENT_FUNDS": 1,
    }
    c = await ledger.account("1000.00")
    results = Counter(await asyncio.gather(*(ledger.transfer(c, b, "20.00") for _ in range(100))))
    assert results == {"POSTED": 50, "INSUFFICIENT_FUNDS": 50}
    assert (await ledger.balance(c), await ledger.balance(b)) == (("0.00", "0.00"), ("1080.00", "0.00"))


async def test_opposite_transfers_do_not_block_each_other(ledger: Ledger) -> None:
    """CC-04 and CC-05 at the ledger"""
    a, b, c = [await ledger.account("5000.00") for _ in range(3)]
    pairs = [(a, b), (b, a), (a, c), (c, b)] * 30
    assert Counter(await asyncio.gather(*(ledger.transfer(x, y, "7.00") for x, y in pairs))) == {"POSTED": 120}
    assert [(await ledger.balance(x))[0] for x in (a, b, c)] == ["4790.00", "5210.00", "5000.00"]


async def test_same_posting_many_times_at_once(ledger: Ledger) -> None:
    """CC-12 at the ledger"""
    a, b, transaction = await ledger.account("50.00"), await ledger.account(), new_id()
    await ledger.hold(a, "50.00", transaction)
    answers = await asyncio.gather(*(ledger.post("TRANSFER", a, b, "50.00", transaction) for _ in range(30)))
    assert Counter((r["result"], r["replayed"]) for r in answers) == {("POSTED", False): 1, ("POSTED", True): 29}
    assert len({r["journal_id"] for r in answers}) == 1


async def test_close_against_incoming_credit(ledger: Ledger) -> None:
    """CC-10"""
    a = await ledger.account("100.00")
    outcomes = set()
    for _ in range(10):
        b, transaction = await ledger.account(), new_id()
        await ledger.hold(a, "1.00", transaction)
        posted, closed = await asyncio.gather(
            ledger.post("TRANSFER", a, b, "1.00", transaction),
            ledger.call(f"ledger-accounts/{encode('acc', b)}/close", {}),
        )
        outcomes.add((posted["result"], closed["result"], (await ledger.balance(b))[0]))
        await ledger.release(transaction, a, "1.00")
    assert outcomes <= {("POSTED", "BALANCE_NOT_ZERO", "1.00"), ("DESTINATION_UNAVAILABLE", "CLOSED", "0.00")}


async def test_statement_and_entries(ledger: Ledger) -> None:
    a, b = await ledger.account("100.00"), await ledger.account()
    middle = datetime.now(UTC)
    for _ in range(3):
        await ledger.transfer(a, b, "10.00")
    end = datetime.now(UTC) + timedelta(seconds=1)
    http, account = ledger.app.http, encode("acc", a)
    path = f"/internal/v1/ledger-accounts/{account}/statement"
    params: dict[str, Any] = {"posted_from": middle.isoformat(), "posted_to": end.isoformat(), "limit": 2}
    first = (await http.get(path, params=params, headers=CALLER)).json()
    second = (await http.get(path, params=params | {"cursor": first["next_cursor"]}, headers=CALLER)).json()
    assert (first["opening_balance"], first["closing_balance"]) == ("100.00", "70.00")
    assert [e["balance_after"] for e in first["entries"] + second["entries"]] == ["90.00", "80.00", "70.00"]
    assert second["next_cursor"] is None
    auditor = signed_in("AUDITOR")
    newest = await http.get(f"/api/v1/ledger/accounts/{account}/entries", params={"limit": 1}, headers=auditor)
    assert newest.json()["items"][0]["balance_after"] == "70.00"
    total = (await http.get("/api/v1/ledger/trial-balance", headers=auditor)).json()["totals"]
    assert total == [{"currency": "USD", "debits": "130.00", "credits": "130.00", "balanced": True}]


async def test_direct_sql_cannot_break_the_ledger(ledger: Ledger) -> None:
    """AC-01: the runtime role and even the owner are stopped by the database."""
    a = await ledger.account("10.00")
    attacks = [
        "UPDATE journal_entries SET amount = 1",
        "DELETE FROM journal_entries",
        "TRUNCATE journal_entries, journal_transactions CASCADE",
        "UPDATE journal_transactions SET description = 'x'",
        f"UPDATE balance_projections SET held = 11 WHERE ledger_account_id = '{a}'",
        "INSERT INTO journal_transactions (id, transaction_id, journal_type, currency, correlation_id)"
        f" VALUES ('{new_id()}', '{new_id()}', 'TRANSFER', 'USD', '{new_id()}')",
        "INSERT INTO journal_entries (journal_id, line_no, ledger_account_id, side, amount, currency)"
        f" SELECT id, 3, '{a}', 'CREDIT', 5, 'USD' FROM journal_transactions",
    ]
    for role in ("app", "owner"):
        for attack in attacks:
            with pytest.raises(psycopg.Error), psycopg.connect(plain_url(ledger.app, role)) as connection:
                connection.execute(attack)
