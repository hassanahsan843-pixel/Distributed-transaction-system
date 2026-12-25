"""The Risk Service and the training calculate the same numbers (FR-17.2, train/serve skew)."""

import random
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal

import pytest
from dtps_kit.db import fetch_all
from dtps_kit.ids import new_id
from risk_features import FEATURES, Stream, vector
from risk_features import Transfer as Known
from risk_service.application import Transfer, load_past
from risk_service.domain import EPOCH, microseconds
from risk_service.main import service
from support import Running, running

HOUR = 3600 * 10**6
PAUSES = [0, 1, 7 * 10**6, HOUR // 7, HOUR - 1, HOUR, HOUR + 1, 24 * HOUR, 30 * 24 * HOUR, 200 * 24 * HOUR]


@pytest.fixture
async def app() -> AsyncIterator[Running]:
    async with running(service) as started:
        yield started


@pytest.mark.docker
@pytest.mark.parametrize("seed", range(3))
async def test_database_and_stream_agree(app: Running, seed: int) -> None:
    """Pauses are often exactly as long as a window, so its edges are tested, too."""
    rng = random.Random(seed)  # noqa: S311  the same cases in each run
    accounts = [new_id() for _ in range(4)]
    at = 1_700_000_000 * 10**6
    stream = Stream()
    for account in accounts[:-1]:  # the opening of the last one is not known
        stream.open(account, at)
        await app.change(
            "INSERT INTO risk_accounts VALUES (:id, :at)", id=account, at=EPOCH + timedelta(microseconds=at)
        )
    compared = 0
    for _ in range(150):
        at += rng.choice(PAUSES[:8] if rng.random() < 0.95 else PAUSES)
        source, destination = rng.sample(accounts, 2)
        cents, paid = rng.choice([1, 999, 100_000, rng.randrange(1, 10**7)]), rng.random() < 0.8
        transfer = Transfer(new_id(), source, destination, Decimal(cents) / 100, EPOCH + timedelta(microseconds=at))
        assert microseconds(transfer.created_at) == at
        async with app.resources.db.transaction() as connection:
            served = await load_past(connection, transfer)
        trained = stream.past(at, source, destination)
        assert served == trained
        numbers = vector(cents, at, served)
        assert numbers == vector(cents, at, trained)
        assert len(numbers) == len(FEATURES)
        compared += served.last_activity is not None
        stream.add(Known(at, source, destination, cents, paid))
        await app.change(
            """INSERT INTO risk_transactions
               VALUES (:id, 'TRANSFER', :source, :destination, :amount, 'PENDING', 1, :at)""",
            id=transfer.id, source=source, destination=destination, amount=transfer.amount, at=transfer.created_at,
        )  # fmt: skip
        for status in ("POSTED", "COMPLETED") if paid else ("REJECTED",):
            await app.change(
                "UPDATE risk_transactions SET status = :s WHERE transaction_id = :id", s=status, id=transfer.id
            )
    assert compared > 100
    # The sums equal what the migration would calculate from the single transfers, also after some are removed
    await app.change("DELETE FROM risk_transactions WHERE amount < 5")
    async with app.resources.db.transaction() as connection:
        assert await fetch_all(connection, "SELECT 1 FROM risk_sent_hours WHERE sent > 0")
        assert not await fetch_all(
            connection,
            """SELECT * FROM risk_sent_hours h FULL JOIN (
                   SELECT source_account_id AS account_id, date_trunc('hour', created_at, 'UTC') AS hour,
                          count(*) AS sent,
                          sum(round(amount * 100)) FILTER (WHERE status = 'COMPLETED') AS value,
                          sum(round(amount * 100) ^ 2) FILTER (WHERE status = 'COMPLETED') AS squares
                     FROM risk_transactions GROUP BY 1, 2) t USING (account_id, hour)
                WHERE (h.sent, h.value, h.paid_value, h.paid_squares) IS DISTINCT FROM
                      (coalesce(t.sent, 0), coalesce(t.value, 0), coalesce(t.value, 0), coalesce(t.squares, 0))""",
        )
