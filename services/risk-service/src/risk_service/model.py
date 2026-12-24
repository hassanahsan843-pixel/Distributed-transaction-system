"""A trained model as a file: checked before use, and explained for people (Blueprint 10.6).

Training uses the same class for its last measurements, so the numbers in the report are those of the served file.
"""

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import numpy as np
import onnxruntime as ort
from risk_features import FEATURE_VERSION, FEATURES

FOLDER: Final = Path(__file__).parent / "models"
REASONS: Final = 3
type Array = np.ndarray[Any, np.dtype[Any]]


class UnusableModel(Exception):
    """The file is not the one that was evaluated, or it needs other features."""


@dataclass(frozen=True)
class Reason:
    feature: str
    value: float
    typical: float
    effect: float  # how much lower the score would be with the typical value


class Model:
    def __init__(self, content: bytes, card: Mapping[str, Any]) -> None:
        if hashlib.sha256(content).hexdigest() != card["sha256"]:
            raise UnusableModel("the model file has been changed")
        if card["feature_version"] != FEATURE_VERSION or tuple(card["features"]) != FEATURES:
            raise UnusableModel("the model needs another version of the features")
        self.card, self.version = card, str(card["version"])
        self.review, self.reject = float(card["thresholds"]["review"]), float(card["thresholds"]["reject"])
        self._a, self._b = float(card["calibration"]["a"]), float(card["calibration"]["b"])
        self._typical = np.array(card["typical"], dtype=np.float32)
        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1  # one row at a time is faster without threads
        self._session = ort.InferenceSession(content, options, providers=["CPUExecutionProvider"])
        self._input = self._session.get_inputs()[0].name
        self._output = self._session.get_outputs()[-1].name

    def raw(self, rows: Array) -> Array:
        """Log-odds as the file gives them, before calibration."""
        found = self._session.run([self._output], {self._input: rows.astype(np.float32)})[0]
        p = np.clip(np.asarray(found, dtype=np.float64).reshape(len(rows), -1)[:, -1], 1e-6, 1 - 1e-6)
        return np.asarray(np.log(p / (1 - p)))

    def scores(self, rows: Array) -> Array:
        return np.asarray(1 / (1 + np.exp(-(self._a * self.raw(rows) + self._b))))

    def explain(self, vector: Sequence[float]) -> tuple[float, list[Reason]]:
        """The score, and the numbers that raise it most. For each one: what if it had been typical?"""
        row = np.array(vector, dtype=np.float32)
        rows = np.tile(row, (len(row) + 1, 1))
        rows[np.arange(1, len(rows)), np.arange(len(row))] = self._typical
        scores = self.scores(rows)
        score = float(scores[0])
        if not math.isfinite(score):
            raise UnusableModel("the model gave no number")
        effect = score - scores[1:]
        order = [int(i) for i in np.argsort(-effect, kind="stable")[:REASONS] if effect[i] > 0.001]
        return score, [
            Reason(FEATURES[i], float(row[i]), float(self._typical[i]), round(float(effect[i]), 5)) for i in order
        ]


def cards(folder: Path = FOLDER) -> dict[str, dict[str, Any]]:
    """The models that came with this release."""
    found = (json.loads(p.read_text("utf-8")) for p in sorted(folder.glob("*/card.json")))
    return {card["version"]: card for card in found}


def load(version: str, sha256: str, folder: Path = FOLDER) -> Model:
    """`sha256` comes from the database, so an exchanged file does not pass together with an exchanged card."""
    card = cards(folder).get(version)
    if card is None:
        raise UnusableModel("this release does not contain the model")
    if card["sha256"] != sha256:
        raise UnusableModel("the model is not the one that was registered")
    return Model((folder / version / "model.onnx").read_bytes(), card)


def shares(values: Array, edges: Sequence[float]) -> list[float]:
    """The share of values in each part between the edges. The first and the last part have no end."""
    counts = np.bincount(np.searchsorted(np.asarray(edges), values, side="right"), minlength=len(edges) + 1)
    return [float(c) for c in counts / max(len(values), 1)]


def stability(expected: Sequence[float], actual: Sequence[float]) -> float:
    """Population stability index: 0 for equal distributions. A warning from 0.1, an alert from 0.25."""
    e, a = (np.maximum(np.asarray(s), 1e-4) for s in (expected, actual))
    return float(np.sum((a - e) * np.log(a / e)))
