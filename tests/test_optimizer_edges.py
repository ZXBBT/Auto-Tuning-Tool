"""Exercise the final constraint check independently of model fitting."""

from types import SimpleNamespace

import numpy as np
import pytest
import torch

from dynamis.optimize import SafetyLimits, optimize_sweep


class Model:
    members = [SimpleNamespace(device="cpu")]

    def __init__(self, margin=0.11, sigma=0.04):
        self.margin = margin
        self.sigma = sigma

    def forward_tensor(self, x):
        zero = x[:, 0] * 0
        return (torch.stack([zero + 300, zero + self.margin], dim=1),
                torch.stack([zero, zero + self.sigma], dim=1))


@pytest.mark.parametrize("k", [1, 3])
def test_infeasible_effective_margin(k):
    with pytest.raises(ValueError, match="feasible"):
        optimize_sweep(Model(), [4000], limits=SafetyLimits(sigma_k=k), steps=2)


@pytest.mark.parametrize("margin,sigma", [(np.nan, 0), (np.inf, 0), (0.5, np.nan), (0.5, -1)])
def test_invalid_prediction(margin, sigma):
    with pytest.raises(ValueError):
        optimize_sweep(Model(margin, sigma), [4000], steps=2)


@pytest.mark.parametrize("rpms", [[], [0], [np.inf], [2499], [7001], [3000.5]])
def test_invalid_rpms(rpms):
    with pytest.raises(ValueError):
        optimize_sweep(Model(), rpms, steps=1)


@pytest.mark.parametrize("kwargs", [
    {"boost_max_bar": 0.2}, {"lam_min": 1.1}, {"sigma_k": -1}, {"sigma_k": np.nan},
    {"spark_max": 27}, {"knock_margin_min": -1},
])
def test_invalid_limits(kwargs):
    with pytest.raises(ValueError):
        optimize_sweep(Model(), [4000], limits=SafetyLimits(**kwargs), steps=1)


def test_rounded_settings_rechecked():
    class RoundingModel(Model):
        def forward_tensor(self, x):
            mean, std = super().forward_tensor(x)
            # Initial midpoint 15.56 rounds up. That displayed setting is infeasible.
            mean[:, 1] = torch.where(x[:, 5] >= 15.6, 0.01, 0.5)
            return mean, std

    limits = SafetyLimits(spark_min=5.12, boost_max_bar=1.101, lam_min=0.7802)
    row = optimize_sweep(RoundingModel(), [4000], limits=limits, steps=1).table.iloc[0]
    assert row.spark_deg < 15.6 and row.boost_bar <= limits.boost_max_bar
    assert row["lambda"] >= limits.lam_min
    assert row.effective_margin == pytest.approx(0.46)


def test_no_uncertainty_penalty():
    row = optimize_sweep(Model(), [4000], limits=SafetyLimits(sigma_k=0), steps=1).table.iloc[0]
    assert row.effective_margin == pytest.approx(0.11)


def test_sub_grid_limits_do_not_silently_relax():
    narrow = SafetyLimits(boost_min_bar=np.nextafter(1.0, 2.0), boost_max_bar=1.009)
    with pytest.raises(ValueError, match="precision"):
        optimize_sweep(Model(), [4000], limits=narrow, steps=1)
    exact = SafetyLimits(boost_min_bar=1.15, boost_max_bar=1.15)
    row = optimize_sweep(Model(.5), [4000], limits=exact, steps=1).table.iloc[0]
    assert row.boost_bar == 1.15
