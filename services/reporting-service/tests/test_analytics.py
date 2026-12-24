"""Aggregates equal a direct count, whatever the order, repetition or age of the events (FR-16, gate G6)."""

import asyncio
import random
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from bank import opened
from dtps_kit.consumer import Envelope
from dtps_kit.ids import encode, new_id
from invariants import check_reporting
from reporting_service import rebuild
from reporting_service.analytics import Analytics
from reporting_service.documents import Documents
from reporting_service.main import service
from reporting_service.projections import HANDLERS
from support import STORAGE, Running, example, plain_url, running, signed_in

OPERATOR = signed_in("OPERATOR")


@pytest.fixture
async def app() -> AsyncIterator[Running]:
    async with running(service, **STORAGE) as started:
        yield started


def cases(app: Running) -> Analytics:
    found: Analytics = app.resources.extra["analytics"]
    return found


def stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def story(created: datetime, end: str, amount: str = "10.00", seconds: float = 1) -> list[dict[str, Any]]:
    """The events of one transaction."""
    data = {
        "transaction_id": encode("txn", new_id()),
        "created_at": stamp(created),
        "amount": amount,
        "source_account_id": encode("acc", new_id()),
        "destination_account_id": encode("acc", new_id()),
    }
    first = example("transaction.created", 1, **data) | {"occurred_at": stamp(created)}
    names = {"open": [], "reversed": ["completed", "reversed"]}.get(end, [end])
    later = stamp(created + timedelta(seconds=seconds))
    return [
        first,
        *(example(f"transaction.{n}", 5 + i, **data) | {"occurred_at": later} for i, n in enumerate(names)),
    ]


def many(start: datetime, count: int, seed: int = 1) -> list[dict[str, Any]]:
    pick = random.Random(seed)  # noqa: S311
    events = []
    for _ in range(count):
        end = pick.choice(["completed", "completed", "completed", "rejected", "failed", "reversed", "open"])
        at = start + timedelta(seconds=pick.uniform(0, 600))
        events += story(at, end, f"{pick.randint(1, 99999) / 100:.2f}", pick.uniform(0.01, 5))
    return events


async def rollups(app: Running) -> list[tuple[Any, ...]]:
    rows = await app.rows("SELECT * FROM rollup_minute ORDER BY bucket, currency")
    return [tuple(row)[:-1] for row in rows]


def counted(events: list[dict[str, Any]]) -> dict[datetime, list[Any]]:
    """The same totals in plain Python, from the events and not from the database."""
    last: dict[str, dict[str, Any]] = {}
    for event in events:
        key = event["data"]["transaction_id"]
        if key not in last or last[key]["aggregate_version"] < event["aggregate_version"]:
            last[key] = event
    found: dict[datetime, list[Any]] = {}
    for event in last.values():
        minute = datetime.fromisoformat(event["data"]["created_at"]).replace(second=0, microsecond=0)
        row = found.setdefault(minute, [0, 0, 0, 0, Decimal(0)])
        name = event["event_type"].removeprefix("transaction.")
        row[0] += 1
        row[1] += name in {"completed", "reversed"}
        row[2] += name == "rejected"
        row[3] += name == "failed"
        row[4] += Decimal(event["data"]["amount"]) if name in {"completed", "reversed"} else 0
    return found


def morning() -> datetime:
    return datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=3)


@pytest.mark.docker
async def test_aggregates_equal_a_direct_count_in_any_order(app: Running) -> None:
    events = many(morning(), 60)
    mixed = events * 2
    random.Random(3).shuffle(mixed)  # noqa: S311
    third = len(mixed) // 3
    for part in (mixed[:third], mixed[third : 2 * third], mixed[2 * third :]):
        await app.receive(*part)
        await cases(app).refresh()
    expected = counted(events)
    stored = await rollups(app)
    assert {row[0]: list(row[2:7]) for row in stored} == expected
    assert await cases(app).check() == dict.fromkeys(await cases(app).check(), 0)
    assert await cases(app).refresh() == 0, "nothing changed, so nothing is calculated"

    # A very late event changes only its own old minute
    late = story(morning() - timedelta(days=40), "completed", "7.00")
    await app.receive(*late)
    assert await cases(app).refresh() == 1
    assert len(await rollups(app)) == len(stored) + 1
    assert sum((await cases(app).check(None)).values()) == 0


@pytest.mark.docker
async def test_rebuild_and_backfill_give_the_same_aggregates(app: Running) -> None:
    events = many(morning(), 40)
    await app.receive(*events)
    await cases(app).refresh()
    expected = await rollups(app)

    await app.change("UPDATE rollup_minute SET completed_value = completed_value + 1")
    bad = morning() - timedelta(days=1)
    await app.change(
        f"INSERT INTO rollup_minute VALUES ('{bad.isoformat()}', 'USD', 1, 1, 0, 0, 5, 9)",
    )
    found = await cases(app).check()
    assert found["rollup_differs"] == len(expected) + 1
    await cases(app).backfill()
    assert await rollups(app) == expected

    await app.change("UPDATE fact_transactions SET amount = amount + 1")
    await app.change("DELETE FROM rollup_minute")
    await rebuild.start(app.resources.db)
    await rebuild.apply(app.resources.db, events)
    await rebuild.switch(app.resources.db)
    await cases(app).refresh()
    assert await rollups(app) == expected


@pytest.mark.docker
async def test_an_event_that_is_committed_during_the_calculation_is_not_lost(app: Running) -> None:
    """The mark of an unfinished change is not visible, so it must be there afterwards."""
    minute = morning()
    await app.receive(*story(minute, "completed"))
    event: Envelope = story(minute, "completed", "5.00")[1]
    async with app.resources.db.engine.connect() as slow:
        await HANDLERS["transaction.completed"](slow, event)
        assert await asyncio.wait_for(cases(app).refresh(), 5) == 1, "and nobody waits for the other"
        assert [row[2] for row in await rollups(app)] == [1]
        await slow.commit()
    assert await cases(app).refresh() == 1
    assert [row[2] for row in await rollups(app)] == [2]


@pytest.mark.docker
async def test_summary_and_time_series(app: Running) -> None:
    start = morning()
    a, b = encode("acc", new_id()), encode("acc", new_id())
    first = story(start, "completed", "10.00", 2)
    second = story(start + timedelta(minutes=90), "rejected", "30.00")
    third = story(start + timedelta(minutes=91), "failed", "30.00")
    for event in first:
        event["data"] |= {"source_account_id": a, "destination_account_id": b}
    known = [example("account.created", account_id=x) for x in (a, b)]
    risk = [
        example(
            "risk.assessment_completed", transaction_id=first[0]["data"]["transaction_id"], decision=d, score=s, kind=k
        )
        | {"occurred_at": stamp(start + timedelta(minutes=1))}
        for d, s, k in (("APPROVE", 1.0, "INLINE"), ("REVIEW", None, "RESCORE"))
    ]
    difference = example("reconciliation.discrepancy_detected", discrepancy_id=str(new_id())) | {
        "occurred_at": stamp(start)
    }
    await app.receive(*first, *second, *third, *known, *risk, *risk, difference, difference)
    await cases(app).refresh()

    async def ask(path: str, **query: str) -> Any:
        return await app.http.get(f"/api/v1/analytics/{path}", params=query, headers=OPERATOR)

    period = {"start": start.isoformat(), "end": (start + timedelta(hours=2)).isoformat()}
    found = (await ask("summary", **period)).json()
    assert found["quality"] == {"status": "UNKNOWN", "checked_at": None, "problems": {}}
    assert found["volumes"] == [
        {"currency": "USD", "created": 3, "completed": 1, "rejected": 1, "failed": 1, "completed_value": "10.00",
         "average_value": "10.00"}
    ]  # fmt: skip
    assert (found["transactions_per_minute"], found["failure_ratio"]) == (0.025, 0.333333)
    assert (found["latency_p95_ms"], found["active_accounts"], found["discrepancies"]) == (2000, 2, 1)
    assert found["risk_decisions"] == {"approve": 1, "review": 1, "reject": 0}
    assert (found["risk_scores"][9]["count"], found["risk_without_score"]) == (1, 1)

    points = (await ask("timeseries", step="hour", **period)).json()["points"]
    assert [(p["created"], p["completed_value"], p["latency_p95_ms"]) for p in points] == [
        (1, "10.00", 2000),
        (2, "0.00", None),
    ]
    assert len((await ask("timeseries", **period)).json()["points"]) == 120
    empty = (await ask("summary", start="2020-01-01T00:00:00Z", end="2020-01-02T00:00:00Z")).json()
    assert (empty["volumes"], empty["failure_ratio"], empty["latency_p95_ms"]) == ([], None, None)

    # Wrong data is never shown as good
    await app.change("UPDATE rollup_minute SET created_count = 9")
    await cases(app).check()
    quality = (await ask("timeseries", **period)).json()["quality"]
    assert (quality["status"], quality["problems"]) == ("SUSPECT", {"rollup_differs": 3})

    for query in (
        {"start": period["end"], "end": period["start"]},
        {"start": "2020-01-01T00:00:00Z"},
        {"start": "2020-01-01T00:00:00"},
        {"currency": "EUR"},
    ):
        assert (await ask("timeseries", **query)).status_code in {400, 422}, query


@pytest.mark.docker
async def test_risk_report(app: Running) -> None:
    at = morning()
    for reasons, decision in (
        (["LARGE_AMOUNT", "UNUSUAL_TIME"], "REVIEW"),
        (["LARGE_AMOUNT"], "REVIEW"),
        ([], "APPROVE"),
    ):
        event = example(
            "risk.assessment_completed", transaction_id=encode("txn", new_id()), reasons=reasons, decision=decision
        )
        await app.receive(event | {"occurred_at": stamp(at)})
    documents: Documents = app.resources.extra["documents"]
    file = await documents._risk(at - timedelta(days=1), at + timedelta(days=1))
    lines = [line.split(",")[1:5] for line in file.content.decode().splitlines()]
    assert lines == [
        ["kind", "measure", "value", "assessments"],
        ["INLINE", "decision", "APPROVE", "1"],
        ["INLINE", "decision", "REVIEW", "2"],
        ["INLINE", "reason", "LARGE_AMOUNT", "2"],
        ["INLINE", "reason", "UNUSUAL_TIME", "1"],
    ]
    assert file.data_as_of == at


@pytest.mark.docker
async def test_the_comparison_with_the_source_finds_what_is_missing_and_wrong(app: Running) -> None:
    async with opened() as bank:
        a, b = await bank.account(), await bank.account()
        deposit = {"account_id": a, "amount": "50.00", "currency": "USD", "external_reference": "R-1"}
        assert (await bank.finance("deposits", deposit | {"reason": "Opening deposit"})).status_code == 202
        await bank.settle()
        await bank.transfer(a, b, "20.00")
        await bank.transfer(b, a, "900.00")
        await bank.settle()
        await app.receive(*await bank.transactions.events())
        await cases(app).refresh()
        urls = plain_url(bank.transactions, "owner"), plain_url(app, "owner")
        assert await asyncio.to_thread(check_reporting, *urls) == []
        await app.change("DELETE FROM fact_transactions WHERE status = 'REJECTED'")
        await app.change("UPDATE rollup_minute SET completed_value = 0")
        found = {v.invariant for v in await asyncio.to_thread(check_reporting, *urls)}
        assert found == {"FR-16 the read model has every transaction", "FR-16 aggregates equal a direct count"}
