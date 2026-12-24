"""Numbers that describe a model honestly (FR-17.3), and the choice of its limits (Blueprint 10.5)."""

from collections.abc import Callable
from typing import Any, Final

import numpy as np
from scipy.optimize import minimize
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from risk_model.data import Array

REVIEW_AIM: Final = 0.0175  # share of honest transfers that stop for a person. The gate allows 2%, so there is a margin
REJECT_PRECISION: Final = 0.95


def limits(score: Array, y: Array) -> dict[str, float]:
    """Chosen on the validation data. `review` stops 1.75% of honest transfers. From `reject` on,
    at least 95% of what is refused is fraud. Without such a limit, nothing is refused by the model alone."""
    review = float(np.quantile(score[y == 0], 1 - REVIEW_AIM))
    order = np.argsort(-score, kind="stable")
    precision = np.cumsum(y[order]) / np.arange(1, len(y) + 1)
    # Only where the score really changes. Equal scores get equal treatment
    last = np.append(np.diff(score[order]) != 0, True)
    good = np.flatnonzero((precision >= REJECT_PRECISION) & last)
    reject = float(score[order][good[-1]]) if len(good) else 1.0
    return {"review": float(np.nextafter(review, 1)), "reject": max(reject, float(np.nextafter(review, 1)))}


def calibration(score: Array, y: Array) -> tuple[float, float]:
    """Platt scaling: a and b, so that 1 / (1 + exp(-(a s + b))) is a probability. It keeps the order of scores."""

    def loss(p: Array) -> tuple[float, Array]:
        z = p[0] * score + p[1]
        error = 1 / (1 + np.exp(-np.clip(z, -500, 500))) - y
        return float(np.mean(np.logaddexp(0, z) - y * z)), np.array([np.mean(error * score), np.mean(error)])

    found = minimize(loss, np.array([1.0, 0.0]), jac=True, method="L-BFGS-B")
    return float(found.x[0]), float(found.x[1])


def at_limit(score: Array, y: Array, limit: float) -> dict[str, Any]:
    flagged = score >= limit
    tp, fp = int(np.sum(flagged & (y == 1))), int(np.sum(flagged & (y == 0)))
    fn, tn = int(np.sum(~flagged & (y == 1))), int(np.sum(~flagged & (y == 0)))
    precision, recall = tp / max(tp + fp, 1), tp / max(tp + fn, 1)
    return {
        "precision": precision,
        "recall": recall,
        "f1": 2 * precision * recall / max(precision + recall, 1e-12),
        "false_positive_rate": fp / max(fp + tn, 1),
        "false_negative_rate": fn / max(fn + tp, 1),
        "confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
    }


def interval(measure: Callable[[Array], float], cases: Array, rounds: int, seed: int) -> list[float]:
    """95% bootstrap interval. Whole fraud cases are drawn, because the transfers of one case are alike."""
    rng = np.random.default_rng(seed)
    honest = np.flatnonzero(cases < 0)
    fraud = np.flatnonzero(cases >= 0)
    _, inverse = np.unique(cases[fraud], return_inverse=True)
    count = int(inverse.max(initial=-1)) + 1
    values = []
    for _ in range(rounds):
        weight = np.zeros(len(cases))
        weight[honest] = rng.poisson(1, len(honest))
        weight[fraud] = rng.poisson(1, count)[inverse]
        values.append(measure(weight))
    return [float(v) for v in np.quantile(values, [0.025, 0.975])]


def quality(score: Array, y: Array, cases: Array, rounds: int = 200, seed: int = 5) -> dict[str, Any]:
    return {
        "pr_auc": float(average_precision_score(y, score)),
        "pr_auc_95": interval(lambda w: float(average_precision_score(y, score, sample_weight=w)), cases, rounds, seed),
        "roc_auc": float(roc_auc_score(y, score)),
    }


def better_by(one: Array, other: Array, y: Array, cases: Array, rounds: int = 200, seed: int = 6) -> list[float]:
    """95% interval of the difference in PR-AUC on the same drawn rows. Above zero: `one` is better for sure."""

    def difference(w: Array) -> float:
        first, second = (average_precision_score(y, s, sample_weight=w) for s in (one, other))
        return float(first - second)

    return interval(difference, cases, rounds, seed)


def reliability(probability: Array, y: Array, bins: int = 10) -> dict[str, Any]:
    """In each tenth of the predicted probability: what was predicted, what was true, and for how many."""
    place = np.minimum((probability * bins).astype(int), bins - 1)
    rows = [
        {
            "predicted": float(probability[place == b].mean()),
            "true": float(y[place == b].mean()),
            "count": int(np.sum(place == b)),
        }
        for b in range(bins)
        if np.any(place == b)
    ]
    return {"brier": float(brier_score_loss(y, probability)), "bins": rows}
