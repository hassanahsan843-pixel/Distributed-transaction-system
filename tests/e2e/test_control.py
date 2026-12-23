"""Review, statements and reconciliation through the gateway: UC-06, UC-09, FR-12."""

import asyncio
import csv
import io
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from e2e.client import (
    GATEWAY,
    Person,
    administrator,
    customer,
    employee,
    finished,
    funded_account,
    reset_limits,
    transfer,
    until,
)

pytestmark = pytest.mark.e2e


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as client:
        yield client


def key() -> dict[str, str]:
    return {"Idempotency-Key": uuid.uuid4().hex}


async def test_review_of_a_large_transfer(http: httpx.AsyncClient) -> None:
    admin = await administrator(http)
    ana, ben = await customer(http, admin), await customer(http, admin)
    finance, analyst = await employee(http, admin, "FINANCE"), await employee(http, admin, "RISK")
    a, b = await funded_account(ana, finance, "9000.00"), await funded_account(ben, finance, "0.00")

    async def under_review(transaction: str) -> dict[str, Any]:
        async def check() -> dict[str, Any] | None:
            items = (await analyst.get("/api/v1/risk/reviews", status="OPEN")).json()["items"]
            return next((i for i in items if i["transaction_id"] == transaction), None)

        return await until(check, 40)

    async def send() -> tuple[str, dict[str, Any]]:
        sent = await ana.post("/api/v1/transactions", transfer(a, b, "3000.00"), **key())
        return sent.json()["id"], await under_review(sent.json()["id"])

    approved, first = await send()
    rejected, second = await send()
    cancelled, third = await send()
    balance = (await ana.get(f"/api/v1/accounts/{a}/balance")).json()
    assert (balance["posted"], balance["available"]) == ("9000.00", "0.00")
    assert (await ana.get("/api/v1/risk/reviews")).status_code == 403

    path = "/api/v1/risk/reviews/{}/decision"
    for case, decision in ((first, "APPROVE"), (second, "REJECT")):
        answer = await analyst.post(path.format(case["id"]), {"decision": decision, "comment": "Called the customer"})
        assert answer.status_code == 200, answer.text
    assert (await ana.post(f"/api/v1/transactions/{cancelled}/cancel", {"reason": "Not needed"})).status_code == 200

    ends = [(await finished(ana, t))["status"] for t in (approved, rejected, cancelled)]
    assert ends == ["COMPLETED", "REJECTED", "CANCELLED"]

    async def released() -> bool | None:
        found = (await ana.get(f"/api/v1/accounts/{a}/balance")).json()
        return True if (found["posted"], found["available"]) == ("6000.00", "6000.00") else None

    async def closed() -> bool | None:
        case = (await analyst.get(f"/api/v1/risk/reviews/{third['id']}")).json()
        return True if case["status"] == "CLOSED" else None

    assert await until(released, 40)
    assert await until(closed, 40)


async def test_statement_as_a_file(http: httpx.AsyncClient) -> None:
    admin = await administrator(http)
    ana, ben = await customer(http, admin), await customer(http, admin)
    finance = await employee(http, admin, "FINANCE")
    a, b = await funded_account(ana, finance, "80.00"), await funded_account(ben, finance, "0.00")
    sent = await ana.post("/api/v1/transactions", transfer(a, b, "12.34"), **key())
    assert (await finished(ana, sent.json()["id"]))["status"] == "COMPLETED"
    today = datetime.now(UTC).date().isoformat()

    async def order(kind: str) -> dict[str, Any]:
        body = {"period_from": today, "period_to": today, "format": kind}
        ordered = await ana.post(f"/api/v1/accounts/{a}/statements", body)
        assert ordered.status_code == 202, ordered.text

        async def check() -> dict[str, Any] | None:
            report = (await ana.get(f"/api/v1/reports/{ordered.json()['id']}")).json()
            return report if report["status"] in {"READY", "FAILED"} else None

        return await until(check, 40)

    async def load(url: str) -> httpx.Response:
        """The link names the address that people use. Its signature covers that name."""
        parts = urlsplit(url)
        return await http.get(f"{parts.path}?{parts.query}", headers={"Host": parts.netloc})

    await asyncio.sleep(17)  # the newest 15 seconds are not in a statement
    file = await load((await order("CSV"))["download_url"])
    assert file.status_code == 200, file.text
    assert "attachment" in file.headers["content-disposition"]
    (_, deposit, payment, closing) = csv.DictReader(io.StringIO(file.text))
    assert (deposit["paid_in"], payment["paid_out"], closing["balance"]) == ("80.00", "12.34", "67.66")

    report = await order("PDF")
    url = report["download_url"]
    assert (await load(url)).content.startswith(b"%PDF-1.4")
    # Without the right signature, the storage gives nothing away
    assert (await load(url.split("?")[0] + "?x=1")).status_code == 403
    assert (await load(url.replace("X-Amz-Expires=300", "X-Amz-Expires=9000"))).status_code == 403
    assert (await http.get("/dtps-reports/")).status_code == 403
    assert (await http.put(urlsplit(url).path, content=b"x")).status_code == 404
    assert (await ben.get(f"/api/v1/reports/{report['id']}")).status_code == 404


async def test_reconciliation_by_a_person(http: httpx.AsyncClient) -> None:
    admin = await administrator(http)
    finance, auditor = await employee(http, admin, "FINANCE"), await employee(http, admin, "AUDITOR")

    async def start(person: Person) -> str | None:
        answer = await person.post("/api/v1/admin/reconciliation/run")
        if answer.status_code == 409:  # the scheduled run is under way
            return None
        assert answer.status_code == 202, answer.text
        return str(answer.json()["id"])

    run = await until(lambda: start(finance), 60)

    async def ended() -> dict[str, Any] | None:
        found = (await auditor.get(f"/api/v1/admin/reconciliation/{run}")).json()
        return found if found["status"] != "RUNNING" else None

    result = await until(ended, 100)
    assert (result["status"], result["checks"]["scope"]) == ("PASSED", "FULL"), result
    assert (await auditor.post("/api/v1/admin/reconciliation/run")).status_code == 403
