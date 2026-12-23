"""Random sequences of operations against a small model that predicts every balance (Blueprint 12.5, AC-05).

DTPS_SEQUENCES sets the number of sequences. The default is short, for every commit.
"""

import asyncio
import os
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID

import pytest
from dtps_kit.db import execute, fetch_one
from dtps_kit.ids import new_id
from dtps_kit.money import Money
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from invariants import check_ledger
from ledger_service.application import Ledger
from ledger_service.domain import CASH_CLEARING, JournalType, Posting
from ledger_service.main import service
from support import Running, plain_url, running

pytestmark = pytest.mark.docker
SEQUENCES = int(os.environ.get("DTPS_SEQUENCES", "150"))
ACCOUNTS = 3


@dataclass
class Move:
    """A transaction as the model sees it."""

    kind: JournalType
    debit: int | None  # None is the cash account
    credit: int | None
    amount: Decimal
    id: UUID = field(default_factory=new_id)
    state: str = "NEW"  # NEW, HELD, POSTED, CLOSED
    journal: UUID | None = None
    reverses: UUID | None = None
    reversed: bool = False


amounts = st.integers(1, 12_000).map(lambda cents: Decimal(cents) / 100)
account = st.integers(0, ACCOUNTS - 1)
some = st.integers(0, 30)
operation = st.one_of(
    st.tuples(st.just("deposit"), account, amounts),
    st.tuples(st.just("hold"), account, account, amounts),
    st.tuples(st.just("transfer"), account, account, amounts),
    st.tuples(st.sampled_from(["post", "release", "expire", "repeat_hold", "repeat_post", "reverse"]), some),
    st.tuples(st.just("release_first"), account, amounts),
    st.tuples(st.sampled_from(["suspend", "activate"]), account),
)


class Model:
    """Expected balances, and the same operations on the real ledger."""

    def __init__(self, ledger: Ledger, app: Running) -> None:
        self.ledger, self.app = ledger, app
        self.ids: list[UUID] = []
        self.posted, self.held = [Decimal(0)] * ACCOUNTS, [Decimal(0)] * ACCOUNTS
        self.active = [True] * ACCOUNTS
        self.moves: list[Move] = []

    async def open(self) -> None:
        for _ in range(ACCOUNTS):
            identifier = new_id()
            async with self.app.resources.db.transaction() as connection:
                await execute(
                    connection,
                    """INSERT INTO ledger_accounts (id, kind, code, owner_id, normal_side, currency)
                       VALUES (:id, 'CUSTOMER', :code, :id, 'CREDIT', 'USD')""",
                    id=identifier,
                    code=f"CUSTOMER_{identifier.hex}",
                )
                await execute(
                    connection, "INSERT INTO balance_projections (ledger_account_id) VALUES (:id)", id=identifier
                )
            self.ids.append(identifier)

    def id_of(self, index: int | None) -> UUID:
        return CASH_CLEARING if index is None else self.ids[index]

    def usable(self, move: Move, index: int | None) -> bool:
        return index is None or self.active[index] or move.kind == "REVERSAL"

    async def hold(self, move: Move) -> None:
        assert move.debit is not None
        money = Money(move.amount, "USD")
        result, replayed = await self.ledger.place_hold(move.id, move.kind, self.id_of(move.debit), money, 900)
        if move.state != "NEW":
            assert (result, replayed) == ("ACTIVE" if move.state == "HELD" else "HOLD_CLOSED", True)
        elif not self.usable(move, move.debit):
            assert result == "ACCOUNT_NOT_ACTIVE"
        elif self.posted[move.debit] - self.held[move.debit] < move.amount:
            assert result == "INSUFFICIENT_FUNDS"
        else:
            assert (result, replayed) == ("ACTIVE", False)
            self.held[move.debit] += move.amount
            move.state = "HELD"

    async def post(self, move: Move) -> None:
        money = Money(move.amount, "USD")
        answer = await self.ledger.post(
            Posting(
                move.id,
                move.kind,
                self.id_of(move.debit),
                self.id_of(move.credit),
                money,
                move.reverses,
                new_id(),
                None,
            )
        )
        if move.state == "POSTED":
            assert (answer.result, answer.journal_id, answer.replayed) == ("POSTED", move.journal, True)
        elif not self.usable(move, move.debit):
            assert answer.result == "ACCOUNT_NOT_ACTIVE"
        elif not self.usable(move, move.credit):
            assert answer.result == "DESTINATION_UNAVAILABLE"
        elif move.debit is not None and move.state != "HELD":
            assert answer.result == "HOLD_NOT_ACTIVE"
        else:
            assert (answer.result, answer.replayed) == ("POSTED", False)
            move.state, move.journal = "POSTED", answer.journal_id
            if move.debit is not None:
                self.posted[move.debit] -= move.amount
                self.held[move.debit] -= move.amount
            if move.credit is not None:
                self.posted[move.credit] += move.amount

    async def release(self, move: Move) -> None:
        result, journal = await self.ledger.release_hold(move.id, self.id_of(move.debit), Money(move.amount, "USD"))
        if move.state == "POSTED":
            assert (result, journal) == ("ALREADY_CAPTURED", move.journal)
            return
        assert result == "RELEASED"
        if move.state == "HELD" and move.debit is not None:
            self.held[move.debit] -= move.amount
        move.state = "CLOSED"

    async def run(self, step: tuple[object, ...]) -> None:
        match step:
            case ("deposit", int(to), Decimal() as amount):
                move = Move("DEPOSIT", None, to, amount)
                self.moves.append(move)
                await self.post(move)
            case ("hold" | "transfer" as name, int(source), int(target), Decimal() as amount) if source != target:
                move = Move("TRANSFER", source, target, amount)
                self.moves.append(move)
                await self.hold(move)
                if name == "transfer":
                    await self.post(move)
                    if move.state != "POSTED":
                        await self.release(move)
            case ("release_first", int(source), Decimal() as amount):
                move = Move("TRANSFER", source, (source + 1) % ACCOUNTS, amount)
                self.moves.append(move)
                await self.release(move)
                await self.hold(move)
            case ("suspend" | "activate" as name, int(index)):
                self.active[index] = name == "activate"
                await self.app.change(
                    "UPDATE ledger_accounts SET status = :status WHERE id = :id",
                    status="ACTIVE" if self.active[index] else "SUSPENDED",
                    id=self.ids[index],
                )
            case (str(name), int(number)) if self.moves:
                await self.again(name, self.moves[number % len(self.moves)])

    async def again(self, name: str, move: Move) -> None:
        if name in {"post", "repeat_post"}:
            await self.post(move)
        elif name == "release":
            await self.release(move)
        elif name == "repeat_hold" and move.debit is not None:
            await self.hold(move)
        elif name == "expire" and move.state == "HELD" and move.debit is not None:
            await self.app.change("UPDATE holds SET expires_at = now() WHERE transaction_id = :id", id=move.id)
            assert await self.ledger.expire_holds() == 1
            self.held[move.debit] -= move.amount
            move.state = "CLOSED"
        elif name == "reverse" and move.state == "POSTED" and move.kind != "REVERSAL":
            back = Move("REVERSAL", move.credit, move.debit, move.amount, reverses=move.journal)
            if move.reversed:
                await self.refuse_second_reversal(back)
                return
            self.moves.append(back)
            if back.debit is not None:
                await self.hold(back)
            if back.state == "HELD":
                await self.post(back)
                move.reversed = True

    async def refuse_second_reversal(self, back: Move) -> None:
        await self.hold(back)
        answer = await self.ledger.post(
            Posting(
                back.id,
                "REVERSAL",
                self.id_of(back.debit),
                self.id_of(back.credit),
                Money(back.amount, "USD"),
                back.reverses,
                new_id(),
                None,
            )
        )
        assert answer.result == "COMMAND_CONFLICT"
        await self.release(back)

    async def compare(self) -> None:
        for index, identifier in enumerate(self.ids):
            async with self.app.resources.db.transaction() as connection:
                row = await fetch_one(
                    connection,
                    """SELECT b.posted, b.held, (SELECT coalesce(sum(CASE side WHEN 'CREDIT' THEN amount
                              ELSE -amount END), 0) FROM journal_entries WHERE ledger_account_id = :id) AS entries
                         FROM balance_projections b WHERE ledger_account_id = :id""",
                    id=identifier,
                )
            assert row is not None
            assert (row.posted, row.held, row.entries) == (self.posted[index], self.held[index], self.posted[index])


@pytest.fixture(scope="module")
def run() -> Iterator[Callable[[Callable[[Running], Awaitable[None]]], None]]:
    """One ledger for all sequences. Each sequence has its own accounts."""
    with asyncio.Runner() as runner:
        context = running(service, pool_size=2)
        app = runner.run(context.__aenter__())

        async def call(work: Callable[[Running], Awaitable[None]]) -> None:
            await work(app)

        yield lambda work: runner.run(call(work))
        assert check_ledger(plain_url(app, "owner")) == []
        runner.run(context.__aexit__(None, None, None))


@settings(
    max_examples=SEQUENCES,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    derandomize="DTPS_SEQUENCES" not in os.environ,
)
@given(steps=st.lists(operation, min_size=4, max_size=14))
def test_ledger_equals_the_model(
    run: Callable[[Callable[[Running], Awaitable[None]]], None], steps: list[tuple[object, ...]]
) -> None:
    async def sequence(app: Running) -> None:
        model = Model(app.resources.extra["ledger"], app)
        await model.open()
        for step in steps:
            await model.run(step)
        await model.compare()

    run(sequence)
