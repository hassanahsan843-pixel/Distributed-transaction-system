"""Projections, audit chain, dead letters and rebuild (FR-07, FR-13, AC-08)."""

import csv
import io
import json
import random
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from bank import CHECKER, Bank, opened
from dtps_kit.ids import encode, new_id
from reporting_service import audit_log, dead_letters, rebuild
from reporting_service.audit_log import Broken, record_of, store, verify
from reporting_service.main import service
from reporting_service.projections import TABLES
from support import Running, plain_url, running, signed_in

SCHEMAS = Path(__file__).resolve().parents[3] / "shared/event-schemas"
STORAGE: dict[str, Any] = {"s3_access_key": "none", "s3_secret_key": "none"}
AUDITOR, OPERATOR = signed_in("AUDITOR"), signed_in("OPERATOR")


@pytest.fixture
async def app() -> AsyncIterator[Running]:
    async with running(service, **STORAGE) as started:
        yield started


def example(name: str, version: int = 1, **data: Any) -> dict[str, Any]:
    found: dict[str, Any] = json.loads((SCHEMAS / name / "v1.json").read_text("utf-8"))["examples"][0]
    changed = {"event_id": encode("evt", new_id()), "aggregate_version": version, "data": found["data"] | data}
    return found | changed


async def audit(app: Running, *events: dict[str, Any], chain: int = 0) -> list[str]:
    return [await store(app.resources.db, audit_log.NAME, json.dumps(e).encode(), chain) for e in events]


async def tables(app: Running) -> dict[str, list[Any]]:
    return {
        t: [tuple(r) for r in await app.rows(f"SELECT * FROM {t} ORDER BY {', '.join(k)}")] for t, k in TABLES.items()
    }


async def history(bank: Bank) -> list[dict[str, Any]]:
    """Real events of a small bank: transfers, refusals, a deposit, a cancellation and a reversal."""
    a, b = await bank.account("500.00"), await bank.account("50.00")
    done = await bank.transfer(a, b, "20.00")
    await bank.transfer(b, a, "900.00")
    gone = await bank.transfer(a, b, "1.00")
    await bank.http.post(f"/api/v1/transactions/{gone}/cancel", json={"reason": "No"}, headers=bank.owner(a))
    for amount in ("3.00", "4.00", "5.00"):
        await bank.transfer(b, a, amount)
    await bank.settle()
    request = await bank.finance(f"transactions/{done}/reverse", {"reason": "Wrong person"})
    await bank.finance(f"transaction-approvals/{request.json()['id']}/approve", {"reason": "Yes"}, CHECKER)
    await bank.settle()
    return [*await bank.transactions.events(), *await bank.ledger.events()]


@pytest.mark.docker
async def test_duplicates_in_any_order_give_the_same_projections() -> None:
    """Gate G3, FS-06"""
    async with opened() as bank:
        events = await history(bank)
        async with running(service, **STORAGE) as once, running(service, **STORAGE) as mixed:
            await once.receive(*events)
            expected = await tables(once)
            assert len(expected["fact_transactions"]) == 7
            for seed in range(3):
                shuffled = events * 2
                random.Random(seed).shuffle(shuffled)  # noqa: S311
                if seed == 2:  # also without the help of the inbox
                    with psycopg.connect(plain_url(mixed, "owner")) as owner:
                        owner.execute("DELETE FROM inbox_events")
                await mixed.receive(*shuffled)
                assert await tables(mixed) == expected
            states = await bank.transactions.rows("SELECT id, status, version, amount FROM transactions")
            facts = {r[0]: (r[3], r[-1], r[5]) for r in expected["fact_transactions"]}
            seeded = {r.id for r in states} - set(facts)  # deposits that the test put in without events
            assert len(seeded) == 2
            assert facts == {r.id: (r.status, r.version, r.amount) for r in states if r.id not in seeded}


@pytest.mark.docker
async def test_rebuild_corrects_wrong_and_missing_rows(app: Running) -> None:
    """FR-07.7"""
    async with opened() as bank:
        events = await history(bank)
    created = example("account.created")
    await app.receive(*events, created)
    expected = await tables(app)
    old = example("transaction.completed", 6)  # older than the event log
    await app.receive(old)
    await app.change("UPDATE fact_transactions SET amount = amount + 1 WHERE status = 'REVERSED'")
    await app.change("DELETE FROM balance_history WHERE version = 2")
    newer = example("transaction.created")
    newer["data"] |= {"transaction_id": encode("txn", new_id())}

    db = app.resources.db
    await rebuild.start(db)
    for batch in (events[:20], events[20:], [created, newer]):
        await rebuild.apply(db, batch)
    # The live consumer goes on meanwhile and already knows more about one transaction
    later = example("transaction.rejected", 5, transaction_id=newer["data"]["transaction_id"])
    await app.receive(newer, later)
    different = await rebuild.switch(db)
    assert different["fact_transactions"] == 1
    assert different["balance_history"] == sum(row[1] == 2 for row in expected["balance_history"]) > 0
    found = await tables(app)
    assert found["balance_history"] == expected["balance_history"]
    assert found["dim_accounts"] == expected["dim_accounts"]
    extra = [row for row in found["fact_transactions"] if row not in expected["fact_transactions"]]
    assert sorted(row[3] for row in extra) == ["COMPLETED", "REJECTED"]
    assert await rebuild.switch(db) == dict.fromkeys(TABLES, 0)


@pytest.mark.docker
async def test_balance_history_belongs_to_the_owner(app: Running) -> None:
    owner = new_id()
    account = encode("acc", new_id())
    points = [
        example(
            "ledger.balance_changed",
            v,
            account_id=account,
            posted=f"{v}0.00",
            held="1.00",
            available=f"{v * 10 - 1}.00",
        )
        for v in (1, 2, 3)
    ]
    path = f"/api/v1/accounts/{account}/balance-history"
    await app.receive(*points)
    mine = signed_in("CUSTOMER", user=owner)
    assert (await app.http.get(path, headers=mine)).status_code == 404, "nobody knows the owner yet"
    await app.receive(example("account.created", account_id=account, owner_id=encode("usr", owner)))
    first = (await app.http.get(path, params={"limit": 2}, headers=mine)).json()
    assert [(p["version"], p["posted"], p["available"]) for p in first["items"]] == [
        (3, "30.00", "29.00"),
        (2, "20.00", "19.00"),
    ]
    assert first["data_as_of"] == first["items"][0]["occurred_at"]
    second = (await app.http.get(path, params={"cursor": first["next_cursor"]}, headers=mine)).json()
    assert [p["version"] for p in second["items"]] == [1]
    assert (await app.http.get(path, headers=signed_in("CUSTOMER"))).status_code == 404
    assert (await app.http.get(path, headers=AUDITOR)).status_code == 200


# Audit


@pytest.mark.docker
async def test_correlation_id_returns_the_full_history(app: Running) -> None:
    """Gate G3"""
    async with opened() as bank:
        events = await history(bank)
    for number, event in enumerate(events * 2):
        await audit(app, event, chain=number % 3)
    done = next(e for e in events if e["event_type"] == "transaction.completed" and e["data"]["type"] == "TRANSFER")
    params = {"correlation_id": done["correlation_id"], "limit": 100}
    items = (await app.http.get("/api/v1/audit", params=params, headers=AUDITOR)).json()["items"]
    actions = [i["action"] for i in reversed(items)]
    assert actions[0] in {"transaction.created", "transaction.create"}
    assert {"transaction.created", "transaction.posted", "ledger.journal_posted", "transaction.completed"} <= set(
        actions
    )
    ended = next(i for i in items if i["action"] == "transaction.completed")
    assert [h["status"] for h in ended["details"]["history"]] == [
        "PENDING", "VALIDATING", "RISK_CHECK", "PROCESSING", "POSTED", "COMPLETED",
    ]  # fmt: skip
    trail = await app.http.get(f"/api/v1/audit/transactions/{done['data']['transaction_id']}", headers=AUDITOR)
    assert set(actions) <= {i["action"] for i in trail.json()["items"]}
    missing = await app.http.get(f"/api/v1/audit/transactions/{encode('txn', new_id())}", headers=AUDITOR)
    assert missing.status_code == 404
    count, broken = await verify(app.resources.db, batch=7)
    assert (count, broken) == (len([e for e in events if record_of(e)]), [])


ATTACKS = {
    "UPDATE audit.audit_logs SET reason = 'nothing' WHERE seq = 3 AND chain_id = 0": "the content was changed",
    "UPDATE audit.audit_logs SET details = '{\"a\": 1}' WHERE seq = 3 AND chain_id = 0": "the content was changed",
    "UPDATE audit.audit_logs SET occurred_at = now() WHERE seq = 3 AND chain_id = 0": "the content was changed",
    "UPDATE audit.audit_logs SET prev_hash = hash WHERE seq = 3 AND chain_id = 0": (
        "the link to the record before is wrong"
    ),
    "DELETE FROM audit.audit_logs WHERE seq = 3 AND chain_id = 0": "a record is missing",
}


@pytest.mark.docker
async def test_altered_audit_record_is_found(app: Running) -> None:
    """Gate G3, AC-10. The service itself cannot change records, so the attacker is the owner of the database."""
    records = [example("audit.recorded", reason=f"r{n}", source_ip="2001:DB8::1", details={"ü": n}) for n in range(5)]
    assert await audit(app, *records, records[0]) == ["processed"] * 5 + ["duplicate"]
    assert await audit(app, example("account.created")) == ["ignored"]
    with psycopg.connect(plain_url(app, "app"), autocommit=True) as service_role:
        for attack in (*ATTACKS, "TRUNCATE audit.audit_logs", "DELETE FROM audit.chain_heads"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                service_role.execute(attack.encode())
    db = app.resources.db
    with psycopg.connect(plain_url(app, "owner"), autocommit=True) as owner:
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="append-only"):
            owner.execute("DELETE FROM audit.audit_logs")
        for attack, problem in ATTACKS.items():
            assert await verify(db) == (5, [])
            owner.execute("CREATE TEMP TABLE IF NOT EXISTS copy AS SELECT * FROM audit.audit_logs")
            owner.execute("ALTER TABLE audit.audit_logs DISABLE TRIGGER ALL")
            owner.execute(attack.encode())
            assert await verify(db) == (2, [Broken(0, 3, problem)]), attack
            owner.execute("DELETE FROM audit.audit_logs")
            owner.execute("INSERT INTO audit.audit_logs SELECT * FROM copy")
        owner.execute("DELETE FROM audit.audit_logs WHERE seq = 5")
        owner.execute("UPDATE audit.chain_heads SET last_seq = 4")
        assert await verify(db) == (4, [Broken(0, 4, "the head of the chain is wrong")])
        owner.execute("DELETE FROM audit.chain_heads")
        assert (await verify(db))[1] == [Broken(0, 0, "the head of the chain is missing")]


@pytest.mark.docker
async def test_audit_search_and_export(app: Running) -> None:
    actor = encode("usr", new_id())
    await audit(app, *(example("audit.recorded", actor_id=actor, reason=r) for r in ("=1+1", "b", "c")))
    await audit(app, example("audit.recorded", outcome="DENIED"))

    async def found(**params: Any) -> int:
        response = await app.http.get("/api/v1/audit", params=params, headers=AUDITOR)
        assert response.status_code == 200, response.text
        return len(response.json()["items"])

    assert [await found(actor_id=actor), await found(outcome="DENIED"), await found(action="x.y")] == [3, 1, 0]
    first = (await app.http.get("/api/v1/audit", params={"limit": 3}, headers=AUDITOR)).json()
    assert await found(limit=3, cursor=first["next_cursor"]) == 1
    export = await app.http.get("/api/v1/audit", params={"format": "csv", "actor_id": actor}, headers=AUDITOR)
    assert export.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(export.text)))
    assert [r["reason"] for r in rows] == ["c", "b", "'=1+1"], "a spreadsheet must not run a cell"


# Dead letters


class Letter:
    """The parts of a Kafka message that are used here."""

    def __init__(self, value: bytes, offset: int, **headers: str) -> None:
        self._value, self._offset = value, offset
        self._headers = [(k.replace("_", "-"), v.encode()) for k, v in headers.items()]

    def value(self) -> bytes:
        return self._value

    def key(self) -> bytes:
        return b"key"

    def offset(self) -> int:
        return self._offset

    def partition(self) -> int:
        return 0

    def topic(self) -> str:
        return "ledger-service.dlq.v1"

    def headers(self) -> list[tuple[str, bytes]]:
        return self._headers


@pytest.mark.docker
async def test_dead_letters_are_shown_and_replayed_once(app: Running) -> None:
    """FR-07.6"""
    event = example("account.created")
    letters = [
        Letter(json.dumps(event).encode(), 0, original_topic="dtps.account.events.v1", error="X: y", attempts="4"),
        Letter(b"\xff\x00 not json", 1),
        Letter(b'"\\u0000"', 2),
    ]
    for letter in [*letters, letters[0]]:
        await dead_letters.receive(app.resources.db, "", letter)  # type: ignore[arg-type]
    listed = (await app.http.get("/api/v1/ops/dlq", headers=OPERATOR)).json()["items"]
    assert [(i["event_id"], i["replayable"]) for i in listed] == [
        (None, False),
        (None, False),
        (event["event_id"], True),
    ]
    assert "data" not in json.dumps(listed), "the content of events is not shown"

    async def replay(letter: str) -> tuple[int, str | None]:
        path = f"/api/v1/ops/dlq/{letter}/replay"
        response = await app.http.post(path, json={"reason": "Fixed the bug"}, headers=OPERATOR)
        return response.status_code, response.json().get("code")

    good = listed[2]["id"]
    assert await replay(good) == (202, None)
    assert await replay(good) == (409, "ALREADY_REPLAYED")
    assert await replay(listed[0]["id"]) == (409, "NOT_REPLAYABLE")
    assert await replay(str(uuid.uuid4())) == (404, "NOT_FOUND")
    sent = await app.rows("SELECT topic, payload FROM outbox_events ORDER BY id")
    assert (sent[0].topic, sent[0].payload) == ("ledger-service.retry.v1", event)
    assert (sent[1].payload["data"]["action"], sent[1].payload["data"]["reason"]) == ("dlq.replay", "Fixed the bug")
    assert len(sent) == 2
