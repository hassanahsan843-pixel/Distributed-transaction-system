"""AC-13: backpropagation is right. Four independent proofs (Blueprint 10.4)."""

import numpy as np
import pytest
import torch
from risk_model.network import Adam, Network, Sgd, away_from_kinks, gradient_check, sigmoid, train


@pytest.fixture
def example() -> tuple[Network, np.ndarray, np.ndarray]:
    rng = np.random.default_rng(3)
    network = Network(15, seed=4)
    x = rng.normal(size=(200, 15))
    x = x[away_from_kinks(network, x)][:40]
    assert len(x) == 40
    return network, x, (rng.random(40) < 0.3).astype(np.int64)


@pytest.mark.parametrize("seed", range(3))
def test_gradients_equal_numerical_ones(seed: int) -> None:
    rng = np.random.default_rng(seed)
    network = Network(15, seed)
    x = rng.normal(size=(200, 15))
    x = x[away_from_kinks(network, x)][:30]
    error = gradient_check(network, x, (rng.random(len(x)) < 0.4).astype(np.int64), weight=7.0)
    print(f"largest relative error: {error:.2e}")
    assert error < 1e-6


def test_a_wrong_derivative_is_found(example: tuple[Network, np.ndarray, np.ndarray]) -> None:
    """The check itself works: a small mistake in one layer does not pass."""
    network, x, y = example
    right = network.backward

    def wrong(*given: object) -> list[np.ndarray]:
        gradients = right(*given)  # type: ignore[arg-type]
        gradients[1] = gradients[1] * 1.001
        return gradients

    network.backward = wrong  # type: ignore[method-assign, assignment]
    assert gradient_check(network, x, y, weight=7.0) > 1e-5


def test_pytorch_gives_the_same(example: tuple[Network, np.ndarray, np.ndarray]) -> None:
    network, x, y = example
    weight = 7.0
    w = [torch.tensor(m, requires_grad=True) for m in network.w]
    b = [torch.tensor(m, requires_grad=True) for m in network.b]
    a = torch.tensor(x)
    for i in range(3):
        a = a @ w[i] + b[i]
        if i < 2:
            a = torch.relu(a)
    target = torch.tensor(y, dtype=torch.float64)
    each = torch.nn.functional.binary_cross_entropy_with_logits(a[:, 0], target, reduction="none")
    (each * torch.where(target == 1, weight, 1.0)).mean().backward()  # type: ignore[no-untyped-call]
    step = network.forward(x)
    np.testing.assert_allclose(step.z[-1], a.detach().numpy(), rtol=1e-12)
    for mine, theirs in zip(network.backward(step, y, weight), [*w, *b], strict=True):
        assert theirs.grad is not None
        np.testing.assert_allclose(mine, theirs.grad.numpy(), rtol=1e-9, atol=1e-14)


@pytest.mark.parametrize("optimiser", [Sgd(0.1), Adam(3e-3)])
def test_learns_fifty_samples_by_heart(optimiser: Sgd | Adam) -> None:
    rng = np.random.default_rng(8)
    x, y = rng.normal(size=(50, 15)), (rng.random(50) < 0.5).astype(np.int64)
    network = Network(15, seed=1)
    train(network, x, y, lambda n: -n.loss(x, y, 1.0), weight=1.0, seed=1, epochs=2500, batch=10, patience=2500, l2=0,
          optimiser=optimiser)  # fmt: skip
    assert network.loss(x, y, 1.0) < 0.01
    assert ((sigmoid(network.score(x)) > 0.5) == y).all()


def test_no_overflow_at_the_ends() -> None:
    network = Network(15, seed=1)
    huge = np.full((2, 15), 1e4)
    with np.errstate(over="raise", invalid="raise", divide="raise"):
        assert np.isfinite(network.loss(huge, np.array([0, 1]), 5.0))
        assert ((sigmoid(np.array([-1e4, 0.0, 1e4]))) == [0.0, 0.5, 1.0]).all()
