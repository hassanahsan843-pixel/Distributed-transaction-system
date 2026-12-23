"""Proves that training libraries, ONNX export and serving agree on this Python version."""

import lightgbm
import numpy as np
import onnxruntime
import pandas as pd
import pytest
import shap
import torch
from mlflow.tracking import MlflowClient
from onnxmltools import convert_lightgbm
from onnxmltools.convert.common.data_types import FloatTensorType as LightGbmFloat
from skl2onnx import to_onnx
from sklearn.linear_model import LogisticRegression

RNG = np.random.default_rng(42)
X = RNG.normal(size=(500, 14)).astype(np.float32)
Y = (X[:, 0] + X[:, 1] * X[:, 2] > 0).astype(int)


def serve(model: bytes) -> np.ndarray:
    session = onnxruntime.InferenceSession(model, providers=["CPUExecutionProvider"])
    return np.asarray(session.run(None, {session.get_inputs()[0].name: X})[1])[:, 1]


def test_logistic_regression_export() -> None:
    model = LogisticRegression().fit(X, Y)
    exported = to_onnx(model, X[:1], options={"zipmap": False}).SerializeToString()
    np.testing.assert_allclose(serve(exported), model.predict_proba(X)[:, 1], atol=1e-5)


def test_gradient_boosting_export_and_explanation() -> None:
    frame = pd.DataFrame(X, columns=[f"f{i}" for i in range(14)])
    model = lightgbm.LGBMClassifier(n_estimators=20, verbose=-1, n_jobs=1).fit(frame, Y)
    exported = convert_lightgbm(
        model, initial_types=[("input", LightGbmFloat([None, 14]))], zipmap=False
    ).SerializeToString()
    np.testing.assert_allclose(serve(exported), model.predict_proba(frame)[:, 1], atol=1e-5)
    values = np.asarray(shap.TreeExplainer(model).shap_values(frame.head(5)))
    assert np.isfinite(values).all()


def test_torch_autograd() -> None:
    weights = torch.zeros(14, dtype=torch.float64, requires_grad=True)
    inputs = torch.from_numpy(X.astype(np.float64))
    labels = torch.from_numpy(Y.astype(np.float64))
    loss = torch.nn.functional.binary_cross_entropy_with_logits(inputs @ weights, labels)
    loss.backward()
    assert weights.grad is not None
    expected = X.astype(np.float64).T @ (0.5 - Y) / len(Y)
    np.testing.assert_allclose(weights.grad.numpy(), expected, atol=1e-9)


def test_registry(tmp_path_factory: pytest.TempPathFactory) -> None:
    client = MlflowClient(f"sqlite:///{tmp_path_factory.mktemp('mlflow')}/registry.db")
    run = client.create_run(client.create_experiment("check"))
    client.log_metric(run.info.run_id, "pr_auc", 0.5)
    assert client.get_run(run.info.run_id).data.metrics["pr_auc"] == 0.5
