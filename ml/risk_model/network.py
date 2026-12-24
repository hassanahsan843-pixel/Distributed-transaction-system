"""A feed-forward network written by hand (Blueprint 10.4): 15 inputs, 32 ReLU, 16 ReLU, 1 sigmoid.

Forward propagation, loss, backpropagation and the update are spelled out, because showing them is the purpose.
`gradient_check` and the comparison with PyTorch in ml/tests prove that the derivatives are right.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any, Final

import numpy as np

type Array = np.ndarray[Any, np.dtype[Any]]
HIDDEN: Final = (32, 16)


def sigmoid(z: Array) -> Array:
    return np.asarray(np.where(z >= 0, 1 / (1 + np.exp(-np.abs(z))), np.exp(-np.abs(z)) / (1 + np.exp(-np.abs(z)))))


@dataclass
class Step:
    """Every value between the input and the output, as backpropagation needs them."""

    a: list[Array]  # A0 = X, A1, A2
    z: list[Array]  # Z1, Z2, Z3


@dataclass
class History:
    loss: list[float] = field(default_factory=list)
    gradient_norm: list[float] = field(default_factory=list)
    validation: list[float] = field(default_factory=list)


class Network:
    def __init__(self, inputs: int, seed: int, hidden: tuple[int, ...] = HIDDEN) -> None:
        rng = np.random.default_rng(seed)
        sizes = (inputs, *hidden, 1)
        # He initialisation keeps the size of the signal through ReLU layers
        self.w: list[Array] = [rng.normal(0, np.sqrt(2 / a), (a, b)) for a, b in pairwise(sizes)]
        self.b: list[Array] = [np.zeros(b) for b in sizes[1:]]

    @property
    def parameters(self) -> list[Array]:
        return [*self.w, *self.b]

    def forward(self, x: Array) -> Step:
        """Z = A W + b, A = ReLU(Z). The last Z is the score before the sigmoid."""
        step = Step([x], [])
        for i, (w, b) in enumerate(zip(self.w, self.b, strict=True)):
            step.z.append(step.a[-1] @ w + b)
            if i < len(self.w) - 1:
                step.a.append(np.maximum(step.z[-1], 0))
        return step

    def score(self, x: Array) -> Array:
        return self.forward(x).z[-1][:, 0]

    def loss(self, x: Array, y: Array, weight: float, l2: float = 0.0) -> float:
        """Weighted cross-entropy from Z3: log(1 + e^z) - y z never takes the logarithm of zero."""
        z = self.score(x)
        w = np.where(y == 1, weight, 1.0)
        return float(np.mean(w * (np.logaddexp(0, z) - y * z)) + l2 / 2 * sum(np.sum(m * m) for m in self.w))

    def backward(self, step: Step, y: Array, weight: float, l2: float = 0.0) -> list[Array]:
        """The derivative of the loss for each parameter, from the output back to the input."""
        m = len(y)
        w = np.where(y == 1, weight, 1.0)[:, None]
        delta = w * (sigmoid(step.z[-1]) - y[:, None]) / m
        for_w: list[Array] = []
        for_b: list[Array] = []
        for k in reversed(range(len(self.w))):
            for_w.insert(0, step.a[k].T @ delta + l2 * self.w[k])
            for_b.insert(0, delta.sum(axis=0))
            if k:
                delta = (delta @ self.w[k].T) * (step.z[k - 1] > 0)
        return [*for_w, *for_b]


class Sgd:
    def __init__(self, rate: float = 0.05) -> None:
        self._rate = rate

    def update(self, parameters: list[Array], gradients: list[Array]) -> None:
        for p, g in zip(parameters, gradients, strict=True):
            p -= self._rate * g


class Adam:
    """Each parameter gets its own step size from the average of its gradients and of their squares."""

    def __init__(self, rate: float = 1e-3, first: float = 0.9, second: float = 0.999) -> None:
        self._rate, self._first, self._second = rate, first, second
        self._time = 0
        self._m: list[Array] = []
        self._v: list[Array] = []

    def update(self, parameters: list[Array], gradients: list[Array]) -> None:
        if not self._m:
            self._m, self._v = ([np.zeros_like(p) for p in parameters] for _ in range(2))
        self._time += 1
        for p, g, m, v in zip(parameters, gradients, self._m, self._v, strict=True):
            m += (1 - self._first) * (g - m)
            v += (1 - self._second) * (g * g - v)
            p -= self._rate * (m / (1 - self._first**self._time)) / (np.sqrt(v / (1 - self._second**self._time)) + 1e-8)


def train(
    network: Network,
    x: Array,
    y: Array,
    quality: Callable[[Network], float],
    *,
    weight: float,
    seed: int,
    epochs: int = 40,
    batch: int = 1024,
    patience: int = 5,
    l2: float = 1e-5,
    optimiser: Sgd | Adam | None = None,
) -> History:
    """Mini-batches. Stops when `quality` on the validation data gets no better, and keeps the best parameters."""
    rng, history = np.random.default_rng(seed), History()
    optimiser = optimiser or Adam()
    best, kept, waited = -np.inf, [p.copy() for p in network.parameters], 0
    for _ in range(epochs):
        order = rng.permutation(len(y))
        losses, norms = [], []
        for start in range(0, len(y), batch):
            chosen = order[start : start + batch]
            step = network.forward(x[chosen])
            gradients = network.backward(step, y[chosen], weight, l2)
            norms.append(float(np.sqrt(sum(np.sum(g * g) for g in gradients))))
            z, w = step.z[-1][:, 0], np.where(y[chosen] == 1, weight, 1.0)
            losses.append(float(np.mean(w * (np.logaddexp(0, z) - y[chosen] * z))))
            optimiser.update(network.parameters, gradients)
        history.loss.append(float(np.mean(losses)))
        history.gradient_norm.append(float(np.mean(norms)))
        history.validation.append(quality(network))
        if history.validation[-1] > best:
            best, kept, waited = history.validation[-1], [p.copy() for p in network.parameters], 0
        else:
            waited += 1
            if waited >= patience:
                break
    for p, k in zip(network.parameters, kept, strict=True):
        p[...] = k
    return history


def gradient_check(network: Network, x: Array, y: Array, weight: float, l2: float = 1e-3, h: float = 1e-5) -> float:
    """The largest relative difference between backpropagation and (L(p + h) - L(p - h)) / 2h."""
    exact = network.backward(network.forward(x), y, weight, l2)
    worst = 0.0
    for parameter, gradient in zip(network.parameters, exact, strict=True):
        numeric = np.empty_like(parameter)
        for place in np.ndindex(parameter.shape):
            kept = parameter[place]
            parameter[place] = kept + h
            above = network.loss(x, y, weight, l2)
            parameter[place] = kept - h
            below = network.loss(x, y, weight, l2)
            parameter[place] = kept
            numeric[place] = (above - below) / (2 * h)
        size = np.linalg.norm(numeric) + np.linalg.norm(gradient)
        worst = max(worst, float(np.linalg.norm(numeric - gradient) / max(size, 1e-12)))
    return worst


def away_from_kinks(network: Network, x: Array, distance: float = 1e-3) -> Array:
    """Rows on which no ReLU input is near zero, where the derivative does not exist."""
    step = network.forward(x)
    near = [np.abs(z).min(axis=1) < distance for z in step.z[:-1]]
    return np.asarray(~np.logical_or.reduce(near))
