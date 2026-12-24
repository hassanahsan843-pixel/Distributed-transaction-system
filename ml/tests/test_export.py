"""Each kind of model gives the same scores after the export, so whichever wins can be served."""

import hashlib

import numpy as np
import pytest
from risk_features import FEATURE_VERSION, FEATURES
from risk_model.data import TRAIN, VALIDATION, Data
from risk_model.export import as_onnx
from risk_model.models import everything
from risk_service.model import Model


@pytest.fixture(scope="module")
def data() -> Data:
    rng = np.random.default_rng(4)
    rows = 6000
    x = np.round(rng.normal(size=(rows, len(FEATURES))) * 100, 2)
    y = (x[:, 0] + x[:, 3] > 180).astype(np.int64)
    part = np.where(np.arange(rows) < 4000, TRAIN, VALIDATION)
    nothing = np.zeros(rows, dtype=np.int64)
    return Data(x, y, part, nothing.astype(bool), nothing.astype(str), nothing - 1, nothing, "")


def test_every_model_survives_the_export(data: Data) -> None:
    names = set()
    for model in everything(data, seed=1):
        content = as_onnx(model, len(FEATURES))
        assert content == as_onnx(model, len(FEATURES)), f"{model.name}: the same model gives the same file"
        served = Model(
            content,
            {
                "version": "test", "sha256": hashlib.sha256(content).hexdigest(), "feature_version": FEATURE_VERSION,
                "features": FEATURES, "thresholds": {"review": 0.5, "reject": 0.9}, "calibration": {"a": 1, "b": 0},
                "typical": [0.0] * len(FEATURES),
            },
        )  # fmt: skip
        mine = 1 / (1 + np.exp(-model.score(data.x[:500])))
        np.testing.assert_allclose(served.scores(data.x[:500]), mine, atol=1e-4, err_msg=model.name)
        names.add(model.name)
    assert len(names) == 5
