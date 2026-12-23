"""Statements, reports and the copies of the audit chains (FR-12, AC-10). The storage is a dictionary here."""

import csv
import io
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import psycopg
import pytest
from bank import Bank, opened
from dtps_kit.db import fetch_all
from dtps_kit.storage import StorageError
from reporting_service import audit_heads, audit_log
from reporting_service.documents import Documents, moments
from reporting_service.main import service
from reporting_service.pdf import ROWS, document
from support import Running, plain_url, running, signed_in

pytestmark = pytest.mark.docker
FINANCE = signed_in("FINANCE")
TODAY = datetime.now(UTC).date()
PERIOD = {"period_from": (TODAY - timedelta(days=30)).isoformat(), "period_to": TODAY.isoformat()}


class Files:
    def __init__(self) -> None:
        self.saved: dict[tuple[str, str], bytes] = {}
        self.broken = False

    async def put(self, bucket: str, key: str, content: bytes, media_type: str, name: str | None = None) -> None:
        if self.broken:
            raise StorageError("down")
        self.saved[bucket, key] = content

    async def get(self, bucket: str, key: str) -> bytes:
        return self.saved[bucket, key]

    async def keys(self, bucket: str, prefix: str = "") -> list[str]:
        return sorted(k for b, k in self.saved if b == bucket and k.startswith(prefix))

    async def delete(self, bucket: str, key: str) -> None:
        self.saved.pop((bucket, key), None)

    def link(self, bucket: str, key: str, life: timedelta) -> str:
        return f"https://files.test/{bucket}/{key}"


@asynccontextmanager
async def reporting(bank: Bank) -> AsyncIterator[tuple[Running, Files, Documents]]:
    async with running(service, bank.network, s3_access_key="none", s3_secret_key="none") as app:
        for account in await bank.transactions.rows("SELECT * FROM account_refs"):
            await app.change(
                "INSERT INTO dim_accounts VALUES (:id, :owner, 'USD')", id=account.account_id, owner=account.owner_id
            )
        files = Files()
        documents = Documents(app.resources.db, app.resources.client("ledger-service", "http://ledger:8000"), files)
        app.resources.extra |= {"documents": documents, "files": files}
        yield app, files, documents


@pytest.fixture
async def bank() -> AsyncIterator[Bank]:
    async with opened() as started:
        yield started


async def settled(bank: Bank) -> None:
    """The newest 15 seconds are left out of a statement, so the test moves everything into the past."""
    with psycopg.connect(plain_url(bank.ledger, "owner")) as connection:
        connection.execute("ALTER TABLE journal_transactions DISABLE TRIGGER USER")
        connection.execute("UPDATE journal_transactions SET posted_at = posted_at - interval '1 minute'")


async def order(app: Running, account: str, headers: dict[str, str], **body: Any) -> httpx.Response:
    path = f"/api/v1/accounts/{account}/statements"
    return await app.http.post(path, json={"format": "CSV"} | PERIOD | body, headers=headers)


async def test_statement_agrees_with_the_ledger(bank: Bank) -> None:
    a, b = await bank.account("500.00"), await bank.account("5.00")
    for n in range(120):  # more than one page of the ledger
        await bank.transfer(a, b, f"{n % 7 + 1}.00")
        if n % 40 == 39:
            await bank.settle()
    await settled(bank)
    async with reporting(bank) as (app, files, documents):
        owner = bank.owner(a)
        ordered = await order(app, a, owner)
        assert (ordered.status_code, ordered.json()["status"]) == (202, "QUEUED")
        pdf = (await order(app, a, owner, format="PDF")).json()["id"]
        assert await documents.work() == 2

        found = (await app.http.get(f"/api/v1/reports/{ordered.json()['id']}", headers=owner)).json()
        assert (found["status"], found["error"]) == ("READY", None)
        assert found["download_url"].endswith(".csv")
        assert found["data_as_of"]
        rows = list(csv.DictReader(io.StringIO(files.saved["dtps-reports", f"{found['id']}.csv"].decode())))
        assert len(rows) == 121 + 2
        assert (rows[0]["type"], rows[0]["balance"]) == ("OPENING_BALANCE", "0.00")
        assert (rows[-1]["type"], rows[-1]["balance"]) == ("CLOSING_BALANCE", await bank.balance(a))
        assert (rows[1]["type"], rows[1]["paid_in"], rows[1]["paid_out"]) == ("DEPOSIT", "500.00", "")
        assert all(r["paid_out"] and not r["paid_in"] for r in rows[2:-1])
        content = files.saved["dtps-reports", f"{pdf}.pdf"]
        assert content.startswith(b"%PDF-1.4")
        assert b"Page 3 of 3" in content

        # Only the person who ordered it, only for an own account
        path = f"/api/v1/reports/{found['id']}"
        assert (await app.http.get(path, headers=bank.owner(b))).status_code == 404
        assert (await app.http.get(path, headers=FINANCE)).status_code == 404
        assert (await order(app, a, bank.owner(b))).status_code == 404
        assert (await order(app, a, FINANCE)).status_code == 202
        assert (await order(app, a, signed_in("AUDITOR"))).status_code == 403

        # The file does not stay for ever
        await app.change("UPDATE report_jobs SET finished_at = now() - interval '8 days' WHERE status = 'READY'")
        assert await documents.expire() == 2
        assert files.saved == {}
        assert (await app.http.get(path, headers=owner)).status_code == 404


async def test_periods(bank: Bank) -> None:
    a = await bank.account("5.00")
    async with reporting(bank) as (app, _, _documents):
        tomorrow, long_ago = (TODAY + timedelta(days=1)).isoformat(), (TODAY - timedelta(days=400)).isoformat()
        for wrong in ({"period_to": tomorrow}, {"period_from": long_ago}, {"period_from": tomorrow}):
            response = await order(app, a, bank.owner(a), **wrong)
            assert (response.status_code, response.json()["code"]) == (422, "VALIDATION_ERROR")
    now = datetime(2026, 3, 5, 12, tzinfo=UTC)
    assert moments("2026-03-01", "2026-03-02", now) == (
        datetime(2026, 3, 1, tzinfo=UTC),
        datetime(2026, 3, 3, tzinfo=UTC),
    )
    assert moments("2026-03-05", "2026-03-05", now)[1] == now - timedelta(seconds=15)


async def test_outages_delay_a_report_and_end_after_an_hour(bank: Bank) -> None:
    a = await bank.account("5.00")
    async with reporting(bank) as (app, files, documents):
        job = (await order(app, a, bank.owner(a))).json()["id"]

        async def state() -> tuple[str, str | None]:
            shown = (await app.http.get(f"/api/v1/reports/{job}", headers=bank.owner(a))).json()
            return shown["status"], shown["error"]

        bank.network.fault = lambda request: "lose_request" if request.url.host == "ledger" else None
        await documents.work()
        assert await state() == ("QUEUED", None)
        bank.network.fault = lambda _: None
        files.broken = True
        await documents.work()
        assert await state() == ("QUEUED", None)
        # A process that died left the job as RUNNING
        await app.change("UPDATE report_jobs SET status = 'RUNNING'")
        files.broken = False
        await documents.work()
        assert await state() == ("READY", None)

        files.broken = True
        await app.change("UPDATE report_jobs SET status = 'QUEUED', created_at = now() - interval '2 hours'")
        await documents.work()
        assert await state() == ("FAILED", "DEPENDENCY_UNAVAILABLE")


async def test_summary_and_failures(bank: Bank) -> None:
    async with reporting(bank) as (app, files, documents):
        yesterday = datetime.combine(TODAY - timedelta(days=1), datetime.min.time(), UTC)
        for status, reason, amount in (
            ("COMPLETED", None, 10), ("COMPLETED", None, 20), ("REJECTED", "INSUFFICIENT_FUNDS", 5),
        ):  # fmt: skip
            await app.change(
                """INSERT INTO fact_transactions (transaction_id, created_at, type, status, reason_code, amount,
                                                  currency, source_account_id, destination_account_id, version)
                   VALUES (gen_random_uuid(), :at, 'TRANSFER', :status, :reason, :amount, 'USD',
                           gen_random_uuid(), gen_random_uuid(), 1)""",
                at=yesterday, status=status, reason=reason, amount=amount,
            )  # fmt: skip

        async def report(kind: str) -> list[list[str]]:
            job = (await app.http.post("/api/v1/reports", json=PERIOD | {"kind": kind}, headers=FINANCE)).json()["id"]
            await documents.work()
            return list(csv.reader(io.StringIO(files.saved["dtps-reports", f"{job}.csv"].decode())))[1:]

        day, at = str(date.fromordinal(TODAY.toordinal() - 1)), yesterday.isoformat()
        assert await report("DAILY_SUMMARY") == [
            [day, "TRANSFER", "COMPLETED", "USD", "2", "30.00", "15.00", at],
            [day, "TRANSFER", "REJECTED", "USD", "1", "5.00", "5.00", at],
        ]
        assert await report("FAILURES") == [[day, "TRANSFER", "INSUFFICIENT_FUNDS", "USD", "1", "5.00", "5.00", at]]


async def test_rewritten_audit_chain_differs_from_its_copy(bank: Bank) -> None:
    """The case that the chain alone cannot show: everything was calculated again, including the head."""
    a = await bank.account("50.00")
    await bank.transfer(a, await bank.account(), "1.00")
    await bank.settle()
    async with reporting(bank) as (app, files, _):
        db = app.resources.db
        for event in await bank.transactions.events():
            await audit_log.store(db, audit_log.NAME, json.dumps(event).encode(), 0)
        assert (await audit_heads.export(db, files), await audit_heads.export(db, files)) == (1, 0)
        assert await audit_heads.compare(db, files) == (1, [])

        with psycopg.connect(plain_url(app, "owner")) as connection:
            connection.execute("ALTER TABLE audit.audit_logs DISABLE TRIGGER USER")
            connection.execute("UPDATE audit.audit_logs SET action = 'nothing.happened' WHERE seq = 1")
        async with db.transaction() as connection:
            rows = await fetch_all(connection, "SELECT * FROM audit.audit_logs ORDER BY seq")
        previous = audit_log.START
        with psycopg.connect(plain_url(app, "owner")) as owner:
            for row in rows:
                new = audit_log.digest(previous, 0, row.seq, audit_log.content_of(row))
                owner.execute(
                    "UPDATE audit.audit_logs SET prev_hash = %s, hash = %s WHERE seq = %s", (previous, new, row.seq)
                )
                previous = new
            owner.execute("UPDATE audit.chain_heads SET last_hash = %s", (previous,))
        assert await audit_log.verify(db) == (len(rows), []), "the forged chain looks correct"
        _, broken = await audit_heads.compare(db, files)
        assert [(b.chain, b.seq) for b in broken] == [(0, len(rows))]


def test_pdf_has_correct_positions() -> None:
    content = document("A (test)", ["x\\y"], "header", [f"row {n}" for n in range(ROWS * 2)], "end é")
    table = content[int(content.split(b"startxref\n")[1].split(b"\n")[0]) :].split(b"\n")
    count = int(table[1].split()[1])
    for number in range(1, count):
        position = int(table[2 + number].split()[0])
        assert content[position:].startswith(b"%d 0 obj" % number)
    assert b"(A \\(test\\))" in content
    assert b"(x\\\\y)" in content
