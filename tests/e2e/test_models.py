"""A model goes on trial, decides, and is taken out again, while transfers go on (FR-17, gate G7)."""

import uuid
from typing import Any

import httpx
import psycopg
import pytest
from e2e.client import (
    GATEWAY,
    administrator,
    customer,
    database,
    employee,
    finished,
    funded_account,
    reset_limits,
    transfer,
    until,
)

pytestmark = pytest.mark.e2e


async def test_trial_activation_and_retirement() -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        admin = await administrator(http)
        ana, ben = await customer(http, admin), await customer(http, admin)
        finance, analyst = await employee(http, admin, "FINANCE"), await employee(http, admin, "RISK")
        a, b = await funded_account(ana, finance, "500.00"), await funded_account(ben, finance, "0.00")

        async def models() -> dict[str, Any] | None:
            items = (await analyst.get("/api/v1/risk/models")).json()["items"]
            return items[0] if items else None

        model = await until(models, 90)  # registered within a minute after the start
        assert model["gate_passed"]

        async def change(what: str) -> None:
            answer = await analyst.post(f"/api/v1/risk/models/{model['version']}/{what}", {"reason": "End-to-end test"})
            assert answer.status_code == 200, answer.text

        async def assessed() -> tuple[Any, ...]:
            """Sends one dollar. Whatever the model says, the transfer comes to a clear state."""
            body = transfer(a, b, "1.00")
            answer = await ana.post("/api/v1/transactions", body, **{"Idempotency-Key": uuid.uuid4().hex})
            assert answer.status_code == 202, answer.text
            identifier = str(answer.json()["id"])

            async def decided() -> bool | None:
                shown = (await ana.get(f"/api/v1/transactions/{identifier}")).json()
                return shown["status"] in {"COMPLETED", "UNDER_REVIEW", "REJECTED"} or None

            await until(decided, 60)
            with psycopg.connect(database("risk")) as connection:
                row = connection.execute(
                    """SELECT a.model_version, a.score, s.score FROM risk_assessments a
                         LEFT JOIN risk_shadow_scores s USING (transaction_id) WHERE a.transaction_id = %s""",
                    (uuid.UUID(hex=identifier.removeprefix("txn_")),),
                ).fetchone()
            assert row is not None
            if row[0] is None:
                assert (await finished(ana, identifier))["status"] == "COMPLETED"
            return tuple(row)

        if model["status"] == "SHADOW":  # another run may have retired it already
            version, score, on_trial = await assessed()
            assert (version, score) == (None, None)
            assert on_trial is not None
        await change("activate")
        try:
            version, score, _ = await assessed()
            assert version == model["version"]
            assert 0 <= score <= 1
        finally:
            await change("retire")
        assert (await assessed())[:2] == (None, None), "the rules decide alone, and transfers go on"
