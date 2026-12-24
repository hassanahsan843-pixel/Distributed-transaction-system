"""The analytics of the running system agree with the source, and every dashboard can be drawn (FR-16)."""

import asyncio
import json
import os
import uuid
from pathlib import Path

import httpx
import pytest
from e2e.client import (
    GATEWAY,
    administrator,
    analytics_agree,
    customer,
    employee,
    finished,
    funded_account,
    reset_limits,
    transfer,
    until,
)

pytestmark = pytest.mark.e2e
BOARDS = Path(__file__).resolve().parents[2] / "infrastructure/monitoring/dashboards"


async def test_analytics_agree_with_the_source() -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        admin = await administrator(http)
        finance, operator = await employee(http, admin, "FINANCE"), await employee(http, admin, "OPERATOR")
        ana, ben = await customer(http, admin), await customer(http, admin)
        a, b = await funded_account(ana, finance, "50.00"), await funded_account(ben, finance, "0.00")
        for amount in ("10.00", "15.00", "900.00"):
            key = {"Idempotency-Key": uuid.uuid4().hex}
            sent = await ana.post("/api/v1/transactions", transfer(a, b, amount), **key)
            await finished(ana, sent.json()["id"])
        await until(analytics_agree, 60)

        found = await operator.get("/api/v1/analytics/summary")
        assert found.status_code == 200, found.text
        summary = found.json()
        assert summary["quality"]["status"] in {"OK", "UNKNOWN"}, summary["quality"]
        assert summary["volumes"][0]["completed"] >= 3
        assert summary["volumes"][0]["rejected"] >= 1
        assert summary["active_accounts"] >= 2
        assert sum(summary["risk_decisions"].values()) >= 3
        series = (await finance.get("/api/v1/analytics/timeseries", step="hour")).json()
        assert sum(p["created"] for p in series["points"]) >= summary["volumes"][0]["created"]
        assert (await ana.get("/api/v1/analytics/summary")).status_code == 403


@pytest.mark.skipif("DTPS_TEMPO" not in os.environ, reason="needs the profile obs")
async def test_dashboards_are_there_and_every_question_is_valid() -> None:
    boards = [json.loads(p.read_text("utf-8")) for p in BOARDS.glob("*.json")]
    async with httpx.AsyncClient(timeout=20) as http:

        async def loaded() -> bool | None:
            answer = await http.get("http://grafana:3000/api/search", params={"tag": "dtps"})
            return True if {b["uid"] for b in answer.json()} == {b["uid"] for b in boards} else None

        await until(loaded, 30)
        questions = [
            t["expr"].replace("$__rate_interval", "1m") for b in boards for p in b["panels"] for t in p["targets"]
        ]
        answers = await asyncio.gather(
            *(http.get("http://prometheus:9090/api/v1/query", params={"query": q}) for q in questions)
        )
        assert [q for q, a in zip(questions, answers, strict=True) if a.json()["status"] != "success"] == []
