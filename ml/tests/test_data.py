"""The data is split honestly, and the exported file is the trained model (Blueprint 10.2, FR-17)."""

import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from risk_features import FEATURES
from risk_model.data import TEST, TRAIN, VALIDATION, Data, load, shipped_rules
from risk_model.evaluate import at_limit, limits
from risk_model.models import everything
from sklearn.metrics import average_precision_score
from train import RULES, study

GENERATOR = Path("tools/simulator/generate.py")


@pytest.fixture(scope="module")
def data(tmp_path_factory: pytest.TempPathFactory) -> Data:
    folder = tmp_path_factory.mktemp("small")
    arguments = ["--out", str(folder), "--users", "600", "--accounts", "1200", "--days", "120", "--seed", "7"]
    subprocess.run([sys.executable, str(GENERATOR), *arguments], check=True, capture_output=True)  # noqa: S603
    return load(folder, shipped_rules(RULES))


def test_no_fraud_case_is_divided(data: Data) -> None:
    for case in np.unique(data.case[data.case >= 0]):
        mine = data.case == case
        assert len(np.unique(data.part[mine])) == len(np.unique(data.unseen[mine])) == 1


def test_training_does_not_know_the_held_back_accounts(data: Data) -> None:
    train = data.rows(TRAIN)
    assert not data.unseen[train].any()
    assert 0.1 < data.unseen.mean() < 0.35
    assert {int(p) for p in np.unique(data.part)} == {TRAIN, VALIDATION, TEST}
    assert all(data.y[data.rows(part)].sum() > 10 for part in (TRAIN, VALIDATION, TEST))
    assert data.x.shape[1] == len(FEATURES)
    assert np.isfinite(data.x).all()


def test_random_labels_teach_nothing(data: Data) -> None:
    """If a feature gave the answer away by its position or its time, this would be better than chance."""
    mixed = data.y.copy()
    rng = np.random.default_rng(2)
    for part in (TRAIN, VALIDATION, TEST):
        rows = np.flatnonzero(data.part == part)
        mixed[rows] = rng.permutation(mixed[rows])
    test = data.rows(TEST)
    share = mixed[test].mean()
    for model in everything(replace(data, y=mixed), seed=1):
        found = average_precision_score(mixed[test], model.score(data.x[test]))
        assert found < 3 * share + 0.01, model.name


def test_limits() -> None:
    rng = np.random.default_rng(3)
    y = (rng.random(20_000) < 0.02).astype(np.int64)
    score = np.clip(rng.normal(0.2 + 0.5 * y, 0.1), 0, 1)
    found = limits(score, y)
    assert at_limit(score, y, found["review"])["false_positive_rate"] <= 0.0176
    assert at_limit(score, y, found["reject"])["precision"] >= 0.95
    assert found["review"] <= found["reject"]
    useless = limits(np.full(100, 0.5), np.arange(100) % 2)
    assert at_limit(np.full(100, 0.5), np.arange(100) % 2, useless["review"])["confusion"]["fp"] == 0


def test_two_trainings_give_the_same_file_and_report(data: Data) -> None:
    (first, content, facts), (second, again, _) = study(data, 1), study(data, 1)
    assert content == again
    for report in (first, second):  # times differ
        report["served"].pop("latency")
        report["gate"].pop("fast")
        report["gate"].pop("passed")
    for name, found in first["models"].items():
        assert found == second["models"][name], name
    assert first == second
    assert first["served"]["largest_difference_to_training"] < 1e-3
    assert facts["trained_from"]["data"] == data.source
