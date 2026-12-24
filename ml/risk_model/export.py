"""Writes a trained model as ONNX, a format that contains only numbers and known operations, and never code."""

from typing import Any

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper
from onnxmltools import convert_lightgbm
from onnxmltools.convert.common.data_types import FloatTensorType as LightgbmInput
from skl2onnx import to_onnx

from risk_model.models import Trained

OPSET = 17


def as_onnx(model: Trained, inputs: int) -> bytes:
    if model.name == "gradient boosting":
        made = convert_lightgbm(
            model.inner,
            initial_types=[("input", LightgbmInput([None, inputs]))],
            zipmap=False,
            target_opset=15,
            name="risk",
        )
    elif model.scaler is not None:  # logistic regression is a network without hidden layers
        made = _layers(model, inputs)
    else:
        made = to_onnx(model.inner, np.zeros((1, inputs), np.float32), options={"zipmap": False}, target_opset=OPSET)
    made.graph.name = "risk"  # converters choose a random name, and the same training must give the same file
    onnx.checker.check_model(made)
    return bytes(made.SerializeToString(deterministic=True))


def _layers(model: Trained, inputs: int) -> Any:
    """sign(x) log(1 + |x|), scaling, the layers, and a sigmoid."""
    assert model.scaler is not None  # noqa: S101
    if model.name == "neural network":
        weights, offsets = model.inner.w, model.inner.b
    else:
        weights, offsets = [model.inner.coef_.T], [model.inner.intercept_]
    fixed = {"one": np.array(1.0), "mean": model.scaler.mean_, "scale": model.scaler.scale_}
    nodes = [
        helper.make_node("Abs", ["input"], ["size"]),
        helper.make_node("Add", ["size", "one"], ["more"]),
        helper.make_node("Log", ["more"], ["log"]),
        helper.make_node("Sign", ["input"], ["sign"]),
        helper.make_node("Mul", ["sign", "log"], ["squeezed"]),
        helper.make_node("Sub", ["squeezed", "mean"], ["centred"]),
        helper.make_node("Div", ["centred", "scale"], ["a0"]),
    ]
    for i, (w, b) in enumerate(zip(weights, offsets, strict=True)):
        fixed |= {f"w{i}": w, f"b{i}": b}
        nodes.append(helper.make_node("MatMul", [f"a{i}", f"w{i}"], [f"m{i}"]))
        nodes.append(helper.make_node("Add", [f"m{i}", f"b{i}"], [f"z{i}"]))
        last = i == len(weights) - 1
        nodes.append(
            helper.make_node("Sigmoid" if last else "Relu", [f"z{i}"], ["probability" if last else f"a{i + 1}"])
        )
    graph = helper.make_graph(
        nodes,
        "risk",
        [helper.make_tensor_value_info("input", TensorProto.FLOAT, [None, inputs])],
        [helper.make_tensor_value_info("probability", TensorProto.FLOAT, [None, 1])],
        [numpy_helper.from_array(np.asarray(v, dtype=np.float32), n) for n, v in fixed.items()],
    )
    return helper.make_model(graph, opset_imports=[helper.make_opsetid("", OPSET)], ir_version=8)
