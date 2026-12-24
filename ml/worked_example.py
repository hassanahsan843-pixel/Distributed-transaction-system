"""One training step of a tiny network with every value in between, to follow Blueprint 10.4 by hand.

    python ml/worked_example.py

Two samples, two inputs, hidden layers of 3 and 2. The same class as in the training.
"""

import numpy as np
from risk_model.network import Network, Sgd, away_from_kinks, gradient_check, sigmoid


def main() -> None:
    np.set_printoptions(precision=4, suppress=True)
    x, y, weight = np.array([[1.0, 2.0], [-1.0, 0.5]]), np.array([1, 0]), 3.0
    network = Network(2, seed=2, hidden=(3, 2))
    for layer in network.w:
        layer[...] = np.round(layer, 1)
    for offset in network.b[:2]:
        offset[...] = 0.1  # so that no ReLU gets exactly zero, where it has no derivative

    def show(name: str, value: object) -> None:
        print(f"{name} =\n{value}\n")

    show("X", x)
    for k, (w, b) in enumerate(zip(network.w, network.b, strict=True), 1):
        show(f"W{k}", w)
        show(f"b{k}", b)
    step = network.forward(x)
    assert away_from_kinks(network, x).all()  # noqa: S101
    show("Z1 = X W1 + b1", step.z[0])
    show("A1 = ReLU(Z1)", step.a[1])
    show("Z2 = A1 W2 + b2", step.z[1])
    show("A2 = ReLU(Z2)", step.a[2])
    show("Z3 = A2 W3 + b3", step.z[2])
    probability = sigmoid(step.z[2])
    show("y_hat = sigmoid(Z3)", probability)
    show("loss", round(network.loss(x, y, weight), 6))
    d3 = np.array([[weight], [1.0]]) * (probability - y[:, None]) / 2
    d2 = (d3 @ network.w[2].T) * (step.z[1] > 0)
    d1 = (d2 @ network.w[1].T) * (step.z[0] > 0)
    show("delta3 = w (y_hat - y) / m", d3)
    show("delta2 = (delta3 W3') * ReLU'(Z2)", d2)
    show("delta1 = (delta2 W2') * ReLU'(Z1)", d1)
    gradients = network.backward(step, y, weight)
    for k, (by_hand, gradient) in enumerate(
        zip((x.T @ d1, step.a[1].T @ d2, step.a[2].T @ d3), gradients, strict=False), 1
    ):
        assert np.allclose(by_hand, gradient)  # noqa: S101
        show(f"dL/dW{k} = A{k - 1}' delta{k}", gradient)
    print(f"largest relative difference to numerical gradients: {gradient_check(network, x, y, weight, l2=0):.1e}")
    Sgd(0.1).update(network.parameters, gradients)
    show("loss after one step with rate 0.1", round(network.loss(x, y, weight), 6))


if __name__ == "__main__":
    main()
