"""A model on trial changes nothing, an active one makes decisions stricter, and a broken one stops nobody (FR-17)."""

import json
import math
import shutil
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from dtps_kit.ids import new_id
from risk_features import FEATURES
from risk_service.application import MODEL, Risk, Transfer
from risk_service.domain import combine
from risk_service.main import service
from risk_service.model import FOLDER, UnusableModel, cards, load, shares, stability
from risk_service.registry import Registry
from support import Running, running, signed_in

CARD = next(iter(cards().values()))
VERSION = CARD["version"]


@pytest.fixture
async def app() -> AsyncIterator[Running]:
    async with running(service) as started:
        yield started


def folder_with(tmp_path: Path, **changes: Any) -> Path:
    """A copy of the shipped model with another card."""
    shutil.copytree(FOLDER / VERSION, tmp_path / VERSION)
    (tmp_path / VERSION / "card.json").write_text(json.dumps(CARD | changes), "utf-8")
    return tmp_path


def use(app: Running, folder: Path) -> tuple[Registry, Risk]:
    registry = Registry(app.resources.db, folder)
    risk = Risk(app.resources.db, registry)
    app.resources.extra.update(registry=registry, risk=risk)
    return registry, risk


def small() -> Transfer:
    return Transfer(new_id(), new_id(), new_id(), Decimal("5.00"), datetime.now(UTC))


async def change(app: Running, what: str, role: str = "RISK") -> Any:
    return await app.http.post(
        f"/api/v1/risk/models/{VERSION}/{what}", json={"reason": "a test"}, headers=signed_in(role)
    )


def test_the_shipped_model_passed_its_gate_and_gives_reasons() -> None:
    assert CARD["gate"]["passed"]
    model = load(VERSION, CARD["sha256"])
    assert 0 < model.review < model.reject <= 1
    typical = dict(zip(FEATURES, CARD["typical"], strict=True))
    score, _ = model.explain(list(typical.values()))
    assert score < model.review, "a typical transfer passes"
    strange = typical | {"amount_log": math.log1p(9000), "new_recipient": 1.0, "amount_deviation": 60.0,
                         "account_age_days": 1.0, "pass_through_ratio": 0.98, "tx_count_1h": 12.0}  # fmt: skip
    higher, reasons = model.explain(list(strange.values()))
    assert higher > score
    assert 1 <= len(reasons) <= 3
    assert {r.feature for r in reasons} <= {k for k in FEATURES if strange[k] != typical[k]}
    assert model.explain(list(strange.values())) == (higher, reasons), "the same input gives the same answer"


@pytest.mark.parametrize("change", [{"sha256": "0" * 64}, {"feature_version": "1"}, {"features": ["amount_log"]}])
def test_a_changed_model_is_refused(tmp_path: Path, change: dict[str, Any]) -> None:
    with pytest.raises(UnusableModel):
        load(VERSION, change.get("sha256", CARD["sha256"]), folder_with(tmp_path, **change))


def test_a_changed_file_is_refused(tmp_path: Path) -> None:
    file = folder_with(tmp_path) / VERSION / "model.onnx"
    file.write_bytes(file.read_bytes() + b"\0")
    with pytest.raises(UnusableModel, match="has been changed"):
        load(VERSION, CARD["sha256"], tmp_path)


@pytest.mark.parametrize(
    ("rules", "score", "expected"),
    [("APPROVE", 0.1, "APPROVE"), ("APPROVE", 0.5, "REVIEW"), ("APPROVE", 0.9, "REJECT"),
     ("REVIEW", 0.0, "REVIEW"), ("REVIEW", 0.9, "REJECT"), ("REJECT", 0.0, "REJECT")],
)  # fmt: skip
def test_a_model_is_never_milder_than_the_rules(rules: Any, score: float, expected: str) -> None:
    assert combine(rules, score, 0.5, 0.9) == expected


def test_stability_index() -> None:
    values = np.random.default_rng(1).normal(size=5000)
    edges = [float(v) for v in np.quantile(values, np.linspace(0.1, 0.9, 9))]
    before = shares(values, edges)
    assert stability(before, before) == 0
    assert stability(before, shares(values[:2000], edges)) < 0.1
    assert stability(before, shares(values + 1, edges)) > 0.25


@pytest.mark.docker
async def test_trial_activation_and_rollback(app: Running, tmp_path: Path) -> None:
    # With these limits, every transfer looks suspicious to the model
    registry, risk = use(app, folder_with(tmp_path, thresholds={"review": 0.0, "reject": 1.0}))
    assert await registry.register() == 1
    assert await registry.register() == 0, "a model is registered once"

    on_trial = await risk.assess(small())
    assert (on_trial.decision, on_trial.score, on_trial.model_version) == ("APPROVE", None, None)
    (shadow,) = await app.rows("SELECT * FROM risk_shadow_scores")
    assert (shadow.transaction_id, shadow.decision) == (on_trial.transaction_id, "REVIEW")

    assert (await change(app, "activate", "AUDITOR")).status_code == 403
    answer = await change(app, "activate")
    assert answer.status_code == 200, answer.text
    (shown,) = answer.json()["items"]
    assert (shown["status"], shown["trial_scores_7d"], shown["trial_flagged_7d"]) == ("ACTIVE", 1, 1)
    assert (await change(app, "activate")).status_code == 409

    active = await risk.assess(small())
    assert (active.decision, active.reasons, active.model_version) == ("REVIEW", [MODEL], VERSION)
    assert 0 <= active.score <= 1
    assert len(active.vector) == len(FEATURES)
    events = await app.events("risk.assessment_completed")
    assert events[-1]["data"]["model_version"] == VERSION
    assert len(await app.rows("SELECT * FROM risk_shadow_scores")) == 1

    assert (await change(app, "retire")).status_code == 200
    assert (await risk.assess(small())).model_version is None, "the rules decide alone again"
    assert (await change(app, "activate")).status_code == 200, "an earlier model comes back"
    assert (await risk.assess(small())).model_version == VERSION
    actions = [e["data"]["action"] for e in await app.events("audit.recorded")]
    assert actions == ["risk.activate_model", "risk.retire_model", "risk.activate_model"]


@pytest.mark.docker
async def test_a_model_that_did_not_pass_or_is_not_there_cannot_decide(app: Running, tmp_path: Path) -> None:
    registry, _ = use(app, folder_with(tmp_path, gate={"passed": False}))
    await registry.register()
    assert (await change(app, "activate")).status_code == 409
    await app.change("""UPDATE model_deployments SET metrics = metrics || '{"gate_passed": true}'""")
    use(app, tmp_path / "empty")
    assert (await change(app, "activate")).status_code == 409


@pytest.mark.docker
async def test_a_broken_model_stops_no_transfer(app: Running, tmp_path: Path, monkeypatch: Any) -> None:
    registry, risk = use(app, folder_with(tmp_path))
    await registry.register()
    assert (await change(app, "activate")).status_code == 200
    monkeypatch.setattr("risk_service.model.Model.explain", lambda *_: 1 / 0)
    row = await risk.assess(small())
    assert (row.decision, row.score, row.model_version) == ("APPROVE", None, None)
    # The file is exchanged after the activation: a new process does not use it
    (tmp_path / VERSION / "model.onnx").write_bytes(b"other")
    monkeypatch.undo()
    _, risk = use(app, tmp_path)
    assert (await risk.assess(small())).model_version is None


@pytest.mark.docker
async def test_drift_is_measured_and_shown(app: Running) -> None:
    registry, risk = app.resources.extra["registry"], app.resources.extra["risk"]
    await registry.register()
    assert (await change(app, "activate")).status_code == 200
    first = await risk.assess(small())
    assert await registry.measure_drift() == 0, "one transfer says nothing"
    await app.change(
        """INSERT INTO risk_assessments (id, transaction_id, kind, decision, score, reasons, features, vector,
                                         feature_version, rules_version, model_version, duration_ms)
           SELECT gen_random_uuid(), gen_random_uuid(), kind, decision, score, reasons, features, vector,
                  feature_version, rules_version, model_version, 1
             FROM risk_assessments, generate_series(1, 300) WHERE id = :id""",
        id=first.id,
    )
    assert await registry.measure_drift() == len(FEATURES) + 1
    (shown,) = (await app.http.get("/api/v1/risk/models", headers=signed_in("AUDITOR"))).json()["items"]
    found = {d["name"]: d for d in shown["drift"]}
    assert set(found) == {*FEATURES, "score"}
    assert found["amount_log"]["psi"] > 0.25, "300 equal transfers are far from the training"
    assert found["amount_log"]["samples"] == 301
