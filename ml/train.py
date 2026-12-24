"""Trains five models, evaluates them, and exports the best one if it passes the gate (Blueprint 10.3 to 10.6).

    python ml/train.py --data data/synthetic-datasets/offline --out ml/models

Writes a folder for the chosen model (model.onnx and card.json), and report.json with every measurement.
"""

import argparse
import hashlib
import json
import os
import platform
import time
from pathlib import Path
from typing import Any

import lightgbm
import mlflow
import numpy as np
import sklearn
from risk_features import FEATURE_VERSION, FEATURES
from risk_model.data import TEST, TRAIN, VALIDATION, Array, Data, load, shipped_rules
from risk_model.evaluate import at_limit, better_by, calibration, limits, quality, reliability
from risk_model.export import as_onnx
from risk_model.models import Trained, everything
from risk_service.model import Model, cards, shares
from risk_service.model import load as load_model

RULES = Path("services/risk-service/src/risk_service/migrations")
FALSE_POSITIVES_AT_MOST = 0.02


def probability(score: Array, a: float, b: float) -> Array:
    return np.asarray(1 / (1 + np.exp(-np.clip(a * score + b, -500, 500))))


def card(model: Trained, data: Data, kind: str) -> tuple[Model, bytes, dict[str, Any]]:
    """Calibration and limits come from the scores of the exported file, on the validation data."""
    content = as_onnx(model, len(FEATURES))
    digest = hashlib.sha256(content).hexdigest()
    known = data.x[data.rows(TRAIN)]
    edges = [sorted({float(v) for v in np.quantile(column, np.linspace(0.1, 0.9, 9))}) for column in known.T]
    facts: dict[str, Any] = {
        "version": f"{kind}-{digest[:8]}",
        "kind": model.name,
        "sha256": digest,
        "feature_version": FEATURE_VERSION,
        "features": list(FEATURES),
        "calibration": {"a": 1.0, "b": 0.0},
        "thresholds": {"review": 0.5, "reject": 1.0},
        "typical": [float(v) for v in np.median(known, axis=0)],
    }
    check = data.rows(VALIDATION)
    raw = Model(content, facts).raw(data.x[check])
    a, b = calibration(raw, data.y[check])
    score = probability(raw, a, b)
    score_edges = sorted({float(v) for v in np.quantile(score, np.linspace(0.1, 0.9, 9))})
    facts |= {
        "calibration": {"a": a, "b": b},
        "thresholds": limits(score, data.y[check]),
        "expected": {
            "features": [{"edges": e, "shares": shares(column, e)} for e, column in zip(edges, known.T, strict=True)],
            "score": {"edges": score_edges, "shares": shares(score, score_edges)},
        },
    }
    return Model(content, facts), content, facts


def latency(model: Model, rows: Array) -> dict[str, float]:
    """One transfer at a time, with its explanation, as the service does it."""
    times = []
    for row in rows[:2000].tolist():
        start = time.perf_counter()
        model.explain(row)
        times.append((time.perf_counter() - start) * 1000)
    return {"p50_ms": float(np.quantile(times, 0.5)), "p95_ms": float(np.quantile(times, 0.95))}


def explanations(trained: Trained, model: Model, rows: Array) -> dict[str, float]:
    """The simple reasons that analysts see, compared with exact SHAP values of the trees."""
    exact = trained.inner.predict(rows, pred_contrib=True)[:, :-1]
    same_first = in_top = 0
    for row, values in zip(rows.tolist(), exact, strict=True):
        reasons = [r.feature for r in model.explain(row)[1]]
        first = FEATURES[int(np.argmax(values))]
        same_first += bool(reasons) and reasons[0] == first
        in_top += first in reasons
    return {"same_first_reason": same_first / len(rows), "first_reason_in_top_3": in_top / len(rows)}


def study(data: Data, seed: int) -> tuple[dict[str, Any], bytes, dict[str, Any]]:
    models = everything(data, seed)
    check, test = data.rows(VALIDATION), data.rows(TEST)
    y, cases = data.y[test], data.case[test]
    report: dict[str, Any] = {
        "rows": {
            name: {"transfers": len(rows), "fraud": int(data.y[rows].sum())}
            for name, rows in (("training", data.rows(TRAIN)), ("validation", check), ("test", test))
        },
        "models": {},
    }
    # The rules give no score. The number of rules that matched puts transfers in an order
    rules = data.fired[test].astype(float)
    report["rules_only"] = quality(rules, y, cases) | {"at_review": at_limit(rules, y, 1.0)}
    scores: dict[str, Array] = {}
    for model in models:
        on_check = model.score(data.x[check])
        a, b = calibration(on_check, data.y[check])
        chosen = limits(probability(on_check, a, b), data.y[check])
        scores[model.name] = probability(model.score(data.x[test]), a, b)
        report["models"][model.name] = (
            {
                "parameters": model.parameters,
                "validation_pr_auc": quality(on_check, data.y[check], data.case[check], 1)["pr_auc"],
            }
            | quality(scores[model.name], y, cases)
            | {
                "at_review": at_limit(scores[model.name], y, chosen["review"]),
                "at_reject": at_limit(scores[model.name], y, chosen["reject"]),
            }
        )
        if model.history:
            h = model.history
            report["network_training"] = {
                "loss": h.loss,
                "gradient_norm": h.gradient_norm,
                "validation_pr_auc": h.validation,
            }
    # Chosen on the validation data. The test data only says how good the choice is
    best = max(models, key=lambda m: float(report["models"][m.name]["validation_pr_auc"]))
    served, content, facts = card(best, data, {"gradient boosting": "gb", "neural network": "nn"}.get(best.name, "ml"))
    score = served.scores(data.x[test])
    expected = scores[best.name]
    found: dict[str, Any] = quality(score, y, cases) | {
        "at_review": at_limit(score, y, served.review),
        "at_reject": at_limit(score, y, served.reject),
        "calibration": reliability(score, y),
        "better_than_rules_95": better_by(score, rules, y, cases),
        "largest_difference_to_training": float(np.max(np.abs(score - expected))),
        "latency": latency(served, data.x[test]),
        "with_rules": at_limit(np.maximum(score >= served.review, rules >= 1).astype(float), y, 1.0),
    }
    parts = {"new accounts": data.unseen[test], "known accounts": ~data.unseen[test]}
    found["accounts"] = {
        name: quality(score[m], y[m], cases[m], 50) | {"at_review": at_limit(score[m], y[m], served.review)}
        for name, m in parts.items()
    }
    honest = data.scenario[test] == ""
    found["scenarios"] = {}
    for name in sorted(set(data.scenario[test]) - {""}):
        m = data.scenario[test] == name
        caught = score[m] >= served.review
        whole = [caught[cases[m] == c].any() for c in np.unique(cases[m])]
        both = honest | m
        found["scenarios"][str(name)] = {
            "transfers": int(m.sum()),
            "caught": float(caught.mean()),
            "caught_by_rules": float((rules[m] >= 1).mean()),
            "cases_with_a_caught_transfer": float(np.mean(whole)),
            "pr_auc": quality(score[both], y[both], cases[both], 1)["pr_auc"],
        }
    if best.name == "gradient boosting":
        flagged = np.flatnonzero(score >= served.review)[:1000]
        found["explanations"] = explanations(best, served, data.x[test][flagged])
        gain = best.inner.feature_importance("gain")
        found["importance"] = {f: float(g / gain.sum()) for f, g in zip(FEATURES, gain, strict=True)}
    # An earlier model of this release must be beaten, too
    for version, earlier in cards().items():
        if version != facts["version"] and earlier["feature_version"] == FEATURE_VERSION:
            old = load_model(version, earlier["sha256"]).scores(data.x[test])
            found.setdefault("better_than_earlier_95", {})[version] = better_by(score, old, y, cases)
    gate = {
        "better_than_earlier": all(low > 0 for low, _ in found.get("better_than_earlier_95", {}).values()),
        "better_than_rules": found["better_than_rules_95"][0] > 0,
        "few_false_positives": found["at_review"]["false_positive_rate"] <= FALSE_POSITIVES_AT_MOST,
        "fast": found["latency"]["p95_ms"] < 20,
        "same_as_training": found["largest_difference_to_training"] < 1e-3,
    }
    report |= {
        "chosen": best.name,
        "version": facts["version"],
        "served": found,
        "gate": gate | {"passed": all(gate.values())},
    }
    facts["metrics"] = {
        "pr_auc": found["pr_auc"],
        "pr_auc_95": found["pr_auc_95"],
        "rules_pr_auc": report["rules_only"]["pr_auc"],
        "roc_auc": found["roc_auc"],
        "brier": found["calibration"]["brier"],
        "at_review": found["at_review"],
        "at_reject": found["at_reject"],
    }
    facts["gate"] = report["gate"]
    facts["trained_from"] = {
        "data": data.source,
        "seed": seed,
        "libraries": {
            "python": platform.python_version(),
            "numpy": np.__version__,
            "lightgbm": lightgbm.__version__,
            "scikit-learn": sklearn.__version__,
        },
    }
    return report, content, facts


def record(registry: Path, report: dict[str, Any], facts: dict[str, Any], folder: Path) -> None:
    """One run in MLflow for each model, so different trainings can be compared: `mlflow ui --backend-store-uri ...`"""
    mlflow.set_tracking_uri(f"sqlite:///{registry.resolve()}")
    if mlflow.get_experiment_by_name("risk") is None:
        mlflow.create_experiment("risk", artifact_location=(registry.parent / "artifacts").resolve().as_uri())
    mlflow.set_experiment("risk")
    for name, found in report["models"].items():
        chosen = name == report["chosen"]
        with mlflow.start_run(run_name=f"{name} {facts['trained_from']['data'][:8]}"):
            mlflow.log_params(found["parameters"] | {"seed": facts["trained_from"]["seed"]})
            mlflow.log_metrics({k: found[k] for k in ("validation_pr_auc", "pr_auc", "roc_auc")})
            mlflow.log_metrics({f"review_{k}": v for k, v in found["at_review"].items() if isinstance(v, float)})
            mlflow.set_tags(
                {
                    "data": facts["trained_from"]["data"],
                    "commit": os.environ.get("COMMIT", "unknown"),
                    "feature_version": FEATURE_VERSION,
                    "chosen": str(chosen),
                    "gate_passed": str(chosen and report["gate"]["passed"]),
                }
            )
            if chosen:
                mlflow.set_tag("version", facts["version"])
                mlflow.log_artifacts(str(folder), "model")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--registry", type=Path, default=Path("ml/models/registry.db"), help="MLflow database")
    given = parser.parse_args()
    started = time.monotonic()
    data = load(given.data, shipped_rules(RULES), given.seed)
    print(f"{len(data.y)} transfers after {time.monotonic() - started:.0f} s", flush=True)
    report, content, facts = study(data, given.seed)
    folder = given.out / facts["version"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "model.onnx").write_bytes(content)
    (folder / "card.json").write_text(json.dumps(facts, indent=1) + "\n", "utf-8")
    (given.out / "report.json").write_text(json.dumps(report, indent=1) + "\n", "utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "network_training"}, indent=1))
    record(given.registry, report, facts, folder)
    result = "passed" if report["gate"]["passed"] else "NOT passed"
    print(f"{facts['version']}: gate {result}, {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
