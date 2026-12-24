"""The five models that are compared. Each one is a function from raw features to a score, higher for fraud."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import lightgbm as lgb
import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score
from sklearn.preprocessing import StandardScaler
from sklearn.tree import DecisionTreeClassifier

from risk_model.data import TRAIN, VALIDATION, Array, Data
from risk_model.network import History, Network, train

Score = Callable[[Array], Array]


@dataclass
class Trained:
    name: str
    score: Score  # before calibration, as log-odds where the model has them
    inner: Any
    parameters: dict[str, Any]
    history: History | None = None
    scaler: StandardScaler | None = None


def log_odds(p: Array) -> Array:
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return np.asarray(np.log(p / (1 - p)))


def squeeze(x: Array) -> Array:
    """Money and counts have a few huge values. Their logarithm keeps the order and suits linear models better."""
    return np.asarray(np.sign(x) * np.log1p(np.abs(x)))


def everything(data: Data, seed: int) -> list[Trained]:
    rows, check = data.rows(TRAIN), data.rows(VALIDATION)
    x, y, vx, vy = data.x[rows], data.y[rows], data.x[check], data.y[check]
    weight = float(np.sqrt((y == 0).sum() / max((y == 1).sum(), 1)))  # full weight would only help recall
    classes = {0: 1.0, 1: weight}
    scaler = StandardScaler().fit(squeeze(x))  # fitted on training rows only
    sx, svx = scaler.transform(squeeze(x)), scaler.transform(squeeze(vx))
    found = []

    line = LogisticRegression(class_weight=classes, max_iter=500).fit(sx, y)
    found.append(
        Trained(
            "logistic regression",
            lambda q: np.asarray(line.decision_function(scaler.transform(squeeze(q)))),
            line,
            {"C": 1.0},
            scaler=scaler,
        )
    )
    settings: dict[str, Any] = {"max_depth": 8, "min_samples_leaf": 100}
    tree = DecisionTreeClassifier(**settings, class_weight=classes, random_state=seed).fit(x, y)
    found.append(Trained("decision tree", lambda q: log_odds(tree.predict_proba(q)[:, 1]), tree, settings))
    settings = {"n_estimators": 150, "max_depth": 16, "min_samples_leaf": 20, "max_samples": 0.3}
    forest = RandomForestClassifier(**settings, class_weight=classes, random_state=seed, n_jobs=-1).fit(x, y)
    forest.n_jobs = 1  # threads would add up the trees in any order, and the last digits would differ
    found.append(Trained("random forest", lambda q: log_odds(forest.predict_proba(q)[:, 1]), forest, settings))
    settings = {
        "objective": "binary",
        "learning_rate": 0.05,
        "num_leaves": 31,
        "min_data_in_leaf": 100,
        "feature_fraction": 0.8,
        "bagging_fraction": 0.8,
        "bagging_freq": 1,
        "lambda_l2": 1.0,
        "scale_pos_weight": weight,
        "seed": seed,
        "deterministic": True,
        "force_row_wise": True,
        "metric": "average_precision",
        "verbosity": -1,
    }
    training = lgb.Dataset(x, y)
    booster = lgb.train(
        settings, training, 600, valid_sets=[lgb.Dataset(vx, vy, reference=training)],
        callbacks=[lgb.early_stopping(50, verbose=False)],
    )  # fmt: skip
    found.append(
        Trained(
            "gradient boosting",
            lambda q: np.asarray(booster.predict(q, raw_score=True)),
            booster,
            settings | {"trees": booster.best_iteration},
        )
    )
    network = Network(x.shape[1], seed)
    history = train(
        network, sx, y, lambda n: float(average_precision_score(vy, n.score(svx))), weight=weight, seed=seed
    )
    found.append(
        Trained(
            "neural network",
            lambda q: network.score(scaler.transform(squeeze(q))),
            network,
            {"hidden": [32, 16], "optimiser": "Adam", "rate": 1e-3, "batch": 1024, "epochs": len(history.loss)},
            history,
            scaler,
        )
    )
    return found
