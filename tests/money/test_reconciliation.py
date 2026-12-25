"""Every kind of discrepancy is injected and found, and live traffic is never reported (AC-11, gate G4).

The constraints of the databases prevent these errors, so tests switch them off as the owner of a throwaway database.
"""

import asyncio
import random
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from bank import Bank, opened
from dtps_kit.ids import decode, new_id
from reconciliation_service import application
from reconciliation_service.main import service
from support import Running, plain_url, running, signed_in

pytestmark = pytest.mark.docker
FINANCE, AUDITOR = signed_in("FINANCE"), signed_in("AUDITOR")
PATH = "/api/v1/admin/reconciliation"


@asynccontextmanager
async def comparing(bank: Bank, **settings: Any) -> AsyncIterator[Running]:
    def reader(source: Running) -> str:
        address = plain_url(source, "app").split("@")[1]
        return f"postgresql+psycopg://reconciliation_app:app-test@{address}"

    urls: dict[str, Any] = {
        "ledger_database_url": reader(bank.ledger),
        "transaction_database_url": reader(bank.transactions),
    }
    async with running(service, **urls | settings) as app:
        yield app


@pytest.fixture
async def bank() -> AsyncIterator[Bank]:
    async with opened(check=False) as started:
        yield started


async def compare(app: Running, trigger: Any = "MANUAL") -> Any:
    cases = app.resources.extra["reconciliation"]
    run = await cases.request(trigger)
    assert await cases.work() == 1
    return await cases.show(run.id)


def as_owner(app: Running, *statements: str, **values: Any) -> None:
    with psycopg.connect(plain_url(app, "owner")) as connection:
        for statement in statements:
            connection.execute(statement, values)


def make_older(bank: Bank, by: str = "1 hour") -> None:
    """The comparison of two databases leaves out the last five minutes."""
    as_owner(
        bank.transactions,
        "ALTER TABLE transactions DISABLE TRIGGER USER",
        f"UPDATE transactions SET updated_at = updated_at - interval '{by}', created_at = created_at - interval '{by}'",
    )
    as_owner(
        bank.ledger,
        "ALTER TABLE journal_transactions DISABLE TRIGGER USER",
        "ALTER TABLE journal_entries DISABLE TRIGGER USER",
        f"UPDATE journal_transactions SET posted_at = posted_at - interval '{by}'",
        f"UPDATE holds SET updated_at = updated_at - interval '{by}'",
    )


BALANCES = "UPDATE balance_projections SET {} WHERE ledger_account_id = %({})s"
# Database, statements, and what must be found: type and entity
INJECTIONS: dict[str, tuple[str, list[str], set[tuple[str, str | None]]]] = {
    "balance": ("ledger", [BALANCES.format("posted = posted + 1", "a")], {("BALANCE_MISMATCH", "a")}),
    "hold": ("ledger", [BALANCES.format("held = held + 1", "a")], {("HOLD_MISMATCH", "a")}),
    "unbalanced journal": (
        "ledger",
        [
            """UPDATE journal_entries SET amount = amount + 1 WHERE journal_id = %(deposit_journal)s
                  AND side = 'DEBIT'"""
        ],
        {("UNBALANCED_JOURNAL", "deposit_journal"), ("TRIAL_BALANCE", None), ("AMOUNT_MISMATCH", "deposit")},
    ),
    "missing journal": (
        "ledger",
        [
            "DELETE FROM journal_entries WHERE journal_id = %(journal)s",
            "DELETE FROM journal_transactions WHERE id = %(journal)s",
            BALANCES.format("posted = posted + 30", "a"),
            BALANCES.format("posted = posted - 30", "b"),
        ],
        {("MISSING_JOURNAL", "transfer")},
    ),
    "refused transaction with a journal": (
        "transactions",
        ["UPDATE transactions SET status = 'FAILED', reason_code = 'X', journal_id = NULL WHERE id = %(transfer)s"],
        {("UNEXPECTED_JOURNAL", "transfer")},
    ),
    "amount": (
        "transactions",
        ["UPDATE transactions SET amount = amount + 1 WHERE id = %(transfer)s"],
        {("AMOUNT_MISMATCH", "transfer")},
    ),
    "wrong account": (
        "transactions",
        ["UPDATE transactions SET destination_account_id = initiated_by WHERE id = %(transfer)s"],
        {("AMOUNT_MISMATCH", "transfer")},
    ),
    "posted twice": (
        "ledger",
        [
            "ALTER TABLE journal_transactions DROP CONSTRAINT journal_transactions_transaction_id_key",
            """INSERT INTO journal_transactions (id, transaction_id, journal_type, currency, correlation_id)
               VALUES (%(new)s, %(transfer)s, 'TRANSFER', 'USD', %(new)s)""",
            """INSERT INTO journal_entries (journal_id, line_no, ledger_account_id, side, amount, currency)
               VALUES (%(new)s, 1, '00000000-0000-7000-8000-000000000001', 'DEBIT', 30, 'USD'),
                      (%(new)s, 2, '00000000-0000-7000-8000-000000000002', 'CREDIT', 30, 'USD')""",
        ],
        {("DUPLICATE_POSTING", "transfer")},
    ),
    "stuck": (
        "transactions",
        ["UPDATE transactions SET status = 'POSTED' WHERE id = %(transfer)s"],
        {("STUCK_TRANSACTION", "transfer")},
    ),
    "forgotten hold": (
        "ledger",
        [
            "UPDATE holds SET status = 'ACTIVE' WHERE transaction_id = %(transfer)s",
            BALANCES.format("held = 30", "a"),
        ],
        {("ORPHAN_HOLD", "transfer")},
    ),
    "changed entry": (
        "ledger",
        [
            """UPDATE journal_entries SET balance_after = balance_after + 1
                WHERE journal_id = %(journal)s AND ledger_account_id = %(a)s"""
        ],
        {("VERSION_GAP", "a")},
    ),
}


@pytest.mark.parametrize("name", INJECTIONS)
@pytest.mark.parametrize("trigger", ["MANUAL", "SCHEDULED"])
async def test_injected_discrepancy_is_found(bank: Bank, name: str, trigger: str) -> None:
    a, b = await bank.account("100.00"), await bank.account()
    transfer = await bank.transfer(a, b, "30.00")
    await bank.settle()
    make_older(bank)
    known: dict[str, UUID] = {"a": decode("acc", a), "b": decode("acc", b), "transfer": decode("txn", transfer)}
    for row in await bank.ledger.rows("SELECT id, transaction_id, journal_type FROM journal_transactions"):
        if row.journal_type == "DEPOSIT":
            known |= {"deposit": row.transaction_id, "deposit_journal": row.id}
        else:
            known["journal"] = row.id
    where, statements, expected = INJECTIONS[name]
    async with comparing(bank) as app:
        assert (await compare(app)).status == "PASSED"

        as_owner(getattr(bank, where), *statements, **known, new=new_id())
        run = await compare(app, trigger)
        rows = await app.rows("SELECT * FROM reconciliation_discrepancies")
        found = {(r.type, r.entity_id) for r in rows}
        wanted = {(kind, known[entity] if entity else None) for kind, entity in expected}
        if trigger == "SCHEDULED":  # the total of the whole ledger is compared once a day
            wanted.discard(("TRIAL_BALANCE", None))
        assert (run.status, run.checks["scope"]) == ("DISCREPANCIES", "FULL" if trigger == "MANUAL" else "CHANGES")
        assert found == wanted

        # The next run adds nothing and announces nothing again
        assert (await compare(app)).status == "DISCREPANCIES"
        again = await app.rows("SELECT id FROM reconciliation_discrepancies WHERE type <> 'TRIAL_BALANCE'")
        assert {r.id for r in rows if r.type != "TRIAL_BALANCE"} == {r.id for r in again}
        assert len(await app.events("reconciliation.discrepancy_detected")) == len(expected)


async def test_live_traffic_is_not_reported(bank: Bank, monkeypatch: pytest.MonkeyPatch) -> None:
    """Gate G4. Only three seconds are left out here instead of five minutes, which is much stricter."""
    monkeypatch.setattr(application, "GRACE", timedelta(seconds=3))
    accounts = [await bank.account("500.00") for _ in range(8)]
    async with comparing(bank) as app, bank.working(2):
        done = asyncio.Event()

        async def traffic() -> None:
            for _ in range(40):
                source, target = random.sample(accounts, 2)
                await bank.transfer(source, target, f"{random.randint(1, 90)}.00")

        async def runs() -> list[Any]:
            seen = []
            while not done.is_set():
                seen.append(await compare(app, random.choice(["MANUAL", "SCHEDULED"])))
                await asyncio.sleep(0.2)
            return seen

        watching = asyncio.create_task(runs())
        await asyncio.gather(*(traffic() for _ in range(4)))
        await asyncio.sleep(4)  # so that the last transfers are compared too
        done.set()
        seen = await watching
        assert len(seen) > 5
        assert Counter(r.status for r in seen) == {"PASSED": len(seen)}, [r.checks for r in seen]


async def test_unreadable_source_is_never_a_pass(bank: Bank) -> None:
    async with comparing(bank, transaction_database_url="postgresql+psycopg://x:y@127.0.0.1:1/none") as app:
        run = await compare(app)
        assert (run.status, run.error) == ("FAILED", "OperationalError")
        (event,) = await app.events("reconciliation.run_completed")
        assert event["data"]["status"] == "FAILED"


async def test_the_role_reads_the_views_and_nothing_else(bank: Bank) -> None:
    async with comparing(bank) as app:
        for name, statement in (
            ("ledger", "SELECT * FROM journal_entries"),
            ("ledger", "UPDATE recon_v1.balances SET posted = 0"),
            ("transaction", "SELECT * FROM saga_instances"),
            ("transaction", "DELETE FROM recon_v1.transactions"),
        ):
            url = getattr(app.resources.settings, f"{name}_database_url").get_secret_value().replace("+psycopg", "")
            with psycopg.connect(url) as connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(statement)


async def test_recovery_uses_the_restored_time(bank: Bank) -> None:
    """After a restore, unfinished work is as old as the backup and is not an error."""
    a, b = await bank.account("100.00"), await bank.account()
    await bank.transfer(a, b, "30.00")
    make_older(bank, "2 days")
    async with comparing(bank) as app:
        await app.change(
            """INSERT INTO reconciliation_runs (id, trigger, status, cutoff_at)
               VALUES (gen_random_uuid(), 'SCHEDULED', 'RUNNING', now())"""
        )
        assert (await compare(app, "RECOVERY")).status == "PASSED"
        assert (await compare(app)).checks["R8"] == 1, "by the clock, the transfer is stuck"


async def test_following_up(bank: Bank) -> None:
    a = await bank.account("100.00")
    async with comparing(bank) as app:
        started = await app.http.post(f"{PATH}/run", headers=FINANCE)
        assert (started.status_code, started.json()["status"]) == (202, "RUNNING")
        assert (await app.http.post(f"{PATH}/run", headers=FINANCE)).json()["code"] == "RUN_IN_PROGRESS"
        as_owner(bank.ledger, BALANCES.format("posted = posted + 1", "a"), a=decode("acc", a))
        await app.resources.extra["reconciliation"].work()
        shown = (await app.http.get(f"{PATH}/{started.json()['id']}", headers=AUDITOR)).json()
        assert (shown["status"], shown["checks"]["R1"]) == ("DISCREPANCIES", 1)

        async def only(**filters: str) -> dict[str, Any]:
            response = await app.http.get(f"{PATH}/discrepancies", params=filters, headers=AUDITOR)
            (item,) = response.json()["items"]
            return dict(item)

        async def change(item: dict[str, Any], status: str, version: int | None = None) -> tuple[int, dict[str, Any]]:
            headers = FINANCE | {"If-Match": f'"{version or item["version"]}"'}
            response = await app.http.patch(
                f"{PATH}/discrepancies/{item['id']}", json={"status": status, "note": "Looking"}, headers=headers
            )
            return response.status_code, response.json()

        case = await only(status="OPEN", severity="CRITICAL")
        assert (case["expected"], case["actual"]) == ({"posted": "100.0000"}, {"posted": "101.0000"})
        assert (await change(case, "INVESTIGATING"))[1]["version"] == 2
        assert (await change(case, "RESOLVED"))[1]["code"] == "STALE_VERSION"
        code, accepted = await change(case, "ACCEPTED", 2)
        assert (code, accepted["status"], len(accepted["notes"])) == (200, "ACCEPTED", 2)
        assert (await change(accepted, "RESOLVED"))[1]["code"] == "INVALID_STATUS"

        # An accepted case stays quiet until its figures change
        run = await compare(app, "RECOVERY")
        assert (run.status, run.checks["R1"]) == ("PASSED", 1), "counted, but it cannot block a restore for ever"
        assert (await only())["id"] == case["id"]
        as_owner(bank.ledger, BALANCES.format("posted = posted + 1", "a"), a=decode("acc", a))
        assert (await compare(app)).status == "DISCREPANCIES"
        assert (await only(status="OPEN"))["actual"] == {"posted": "102.0000"}
        assert [e["data"]["action"] for e in await app.events("audit.recorded")] == [
            "reconciliation.run", "reconciliation.follow_up", "reconciliation.follow_up",
        ]  # fmt: skip
