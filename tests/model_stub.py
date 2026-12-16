"""Deterministic predictor for application tests. The release image never includes this file."""

from types import SimpleNamespace

import torch

from dynamis.model_contract import FEATURES, TARGETS


class PredictorStub:
    k = 2
    features = FEATURES
    targets = TARGETS
    members = [SimpleNamespace(device="cpu")]

    def forward_tensor(self, x):
        torque = 250 + 0.0004 * x[:, 1] + 1.2 * x[:, 5]
        margin = 0.42 - 0.005 * x[:, 5]
        mean = torch.stack([torque, margin], dim=1)
        return mean, torch.ones_like(mean) * 0.01

    @torch.no_grad()
    def predict(self, frame):
        x = torch.as_tensor(frame[self.features].to_numpy(), dtype=torch.float32)
        mean, spread = self.forward_tensor(x)
        return mean.numpy(), spread.numpy()


def create_test_app():
    from dynamis.api import create_app

    return create_app(ensemble=PredictorStub())
