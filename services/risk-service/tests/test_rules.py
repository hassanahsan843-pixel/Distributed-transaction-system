"""Each rule has a transfer that triggers it and one that does not (FR-08, acceptance 1 and 3)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from dtps_kit.ids import encode, new_id
from risk_service.application import Risk, Transfer
from risk_service.domain import RULES, Features, Rule, evaluate, rules_version
from risk_service.main import service
from support import Running, as_service, running

QUIET = Features(
    amount=Decimal(50),
    outgoing_1h=1,
    rejected_1h=0,
    average_30d=Decimal(40),
    known_recipient=True,
    received_1h=Decimal(0),
    sent_1h=Decimal(50),
    idle_days=2,
    account_age_days=300,
    history=200,
    same_hour=20,
)
A, B, C = new_id(), new_id(), new_id()
NOW = datetime.now(UTC).replace(minute=30)


@pytest.fixture
async def app() -> AsyncIterator[Running]:
    async with running(service) as started:
        yield started


async def rules(app: Running) -> list[Rule]:
    rows = await app.rows("SELECT * FROM risk_rules")
    return [Rule(r.code, r.version, r.parameters, r.action) for r in rows]


def d(value: str) -> Decimal:
    return Decimal(value)


TRIGGERS: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "LARGE_AMOUNT": (
        {"amount": d("5000.01"), "average_30d": d("1000")},
        {"amount": d("5000.01"), "average_30d": d("1000.01")},
    ),
    "HIGH_FREQUENCY": ({"outgoing_1h": 11}, {"outgoing_1h": 10}),
    "EXTREME_FREQUENCY": ({"outgoing_1h": 51}, {"outgoing_1h": 50}),
    "DORMANT_ACTIVITY": ({"amount": d("1000.01"), "idle_days": 90}, {"amount": d("1000.01"), "idle_days": 89}),
    "UNUSUAL_TIME": ({"amount": d("1000.01"), "same_hour": 1}, {"amount": d("1000.01"), "same_hour": 2}),
    "REPEATED_FAILURES": ({"rejected_1h": 5}, {"rejected_1h": 4}),
    "NEW_RECIPIENT_LARGE": (
        {"amount": d("2000.01"), "known_recipient": False},
        {"amount": d("2000"), "known_recipient": False},
    ),
    "RAPID_PASS_THROUGH": (
        {"sent_1h": d("1600.01"), "received_1h": d("2000")},
        {"sent_1h": d("1600"), "received_1h": d("2000")},
    ),
    "NEW_ACCOUNT_LARGE": (
        {"amount": d("1000.01"), "account_age_days": None},
        {"amount": d("1000.01"), "account_age_days": 7},
    ),
}


@pytest.mark.docker
async def test_every_rule_has_its_trigger(app: Running) -> None:
    active = await rules(app)
    assert set(TRIGGERS) == set(RULES) == {r.code for r in active}
    assert evaluate(QUIET, active) == ("APPROVE", [])
    for code, (hit, miss) in TRIGGERS.items():
        decision, fired = evaluate(replace(QUIET, **hit), active)
        assert code in fired, code
        assert decision == ("REJECT" if code == "EXTREME_FREQUENCY" else "REVIEW")
        assert code not in evaluate(replace(QUIET, **miss), active)[1], code
    changed = [replace(active[0], version=2), *active[1:]]
    assert rules_version(active) == rules_version(active[::-1]) != rules_version(changed)


async def happened(app: Running, *transfers: tuple[uuid.UUID, uuid.UUID, str, str, timedelta]) -> None:
    for source, destination, amount, status, ago in transfers:
        await app.change(
            """INSERT INTO risk_transactions VALUES (:id, 'TRANSFER', :source, :destination, CAST(:amount AS numeric),
                                                     :status, 1, :at)""",
            id=new_id(), source=source, destination=destination, amount=amount, status=status, at=NOW - ago,
        )  # fmt: skip


@pytest.mark.docker
async def test_features_come_from_the_past_of_the_account(app: Running) -> None:
    minutes, days = timedelta(minutes=1), timedelta(days=1)
    await app.change("INSERT INTO risk_accounts VALUES (:id, :at)", id=A, at=NOW - 100 * days)
    await happened(
        app,
        (A, B, "10", "COMPLETED", 10 * minutes),
        (A, C, "20", "REJECTED", 20 * minutes),
        (A, B, "30", "COMPLETED", 5 * days),
        (A, B, "500", "COMPLETED", 31 * days),
        (B, A, "70", "COMPLETED", 30 * minutes),
        (B, A, "7", "PROCESSING", 30 * minutes),
        (B, C, "999", "COMPLETED", 1 * minutes),
        (A, B, "999", "COMPLETED", -5 * minutes),  # later than the transfer
        (A, B, "999", "COMPLETED", 366 * days),
    )
    risk: Risk = app.resources.extra["risk"]
    transfer = Transfer(new_id(), A, C, Decimal("5.00"), NOW)
    first = await risk.assess(transfer)
    assert first.features == {
        "amount": "5.00", "outgoing_1h": 3, "rejected_1h": 1, "average_30d": "20.0000", "known_recipient": False,
        "received_1h": "70.0000", "sent_1h": "15.0000", "idle_days": 0, "account_age_days": 100, "history": 3,
        "same_hour": 3,
    }  # fmt: skip
    await happened(app, (A, B, "10", "COMPLETED", 2 * minutes))
    assert (await risk.assess(transfer)).id == first.id, "a repeat gets the stored assessment"
    assert len(await app.events("risk.assessment_completed")) == 1


@pytest.mark.docker
async def test_assessment_over_http_and_changed_rule(app: Running) -> None:
    headers = as_service("risk-service", "risk:assess")

    async def ask(amount: str) -> dict[str, Any]:
        body = {
            "transaction_id": encode("txn", new_id()),
            "source_account_id": encode("acc", A),
            "destination_account_id": encode("acc", B),
            "amount": amount,
            "currency": "USD",
            "created_at": NOW.isoformat(),
        }
        response = await app.http.post("/internal/v1/assessments", json=body, headers=headers)
        assert response.status_code == 200, response.text
        return dict(response.json())

    first = await ask("1500.00")
    assert (first["result"], first["mode"], first["score"]) == ("REVIEW", "RULES_ONLY", None)
    assert first["reasons"] == ["NEW_ACCOUNT_LARGE"]
    await app.change(
        """INSERT INTO risk_rules (code, version, parameters, action, enabled, created_by)
           SELECT code, 2, parameters, action, false, created_by FROM risk_rules WHERE code = 'NEW_ACCOUNT_LARGE'"""
    )
    second = await ask("1500.00")
    assert second["result"] == "APPROVE"
    assert second["rules_version"] != first["rules_version"]
