"""Tests for the M4 surrogate ensemble. Skipped if torch isn't installed."""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("torch")

from dynamis.model.data import TARGETS, make_dataset, sample_inputs, simulate_targets  # noqa: E402
from dynamis.model.ensemble import DeepEnsemble  # noqa: E402


def test_surrogate_fits_held_out():
    train = make_dataset(n=400, seed=0)
    test = make_dataset(n=120, seed=1)
    ens = DeepEnsemble(k=3, hidden=(48, 48)).fit(train, epochs=400)
    mean, std = ens.predict(test)

    tq = TARGETS.index("torque_nm")
    mae = float(np.mean(np.abs(mean[:, tq] - test["torque_nm"].to_numpy())))
    km = TARGETS.index("knock_margin")
    assert np.mean(np.abs(mean[:, km] - test["knock_margin"].to_numpy())) < 0.12
    assert mae < 18.0  # Nm, against torques of ~250-450
    assert (std >= 0).all() and std.mean() > 0.0


def test_uncertainty_grows_out_of_domain():
    train = make_dataset(n=400, seed=0)
    ens = DeepEnsemble(k=3, hidden=(48, 48)).fit(train, epochs=400)

    in_dom = simulate_targets(sample_inputs(150, seed=5))
    ood = simulate_targets(sample_inputs(150, seed=5, boost_bar=(2.6, 3.4)))
    _, std_in = ens.predict(in_dom)
    _, std_ood = ens.predict(ood)
    for column in range(len(TARGETS)):
        assert std_ood[:, column].mean() > std_in[:, column].mean()


def test_roundtrip_inference_and_gradient(tmp_path):
    import torch
    df = make_dataset(32)
    model = DeepEnsemble(k=1, device="cpu").fit(df, epochs=5)
    path = tmp_path / "surrogate.pt"
    model.save(str(path))
    restored = DeepEnsemble.load(str(path), device="cpu")
    points = df[model.features].iloc[:4]
    mean, std = model.predict(points)
    np.testing.assert_allclose(restored.predict(points), (mean, std))
    assert (std == 0).all()
    x = torch.tensor(points.to_numpy(), dtype=torch.float32, requires_grad=True)
    y, uncertainty = restored.forward_tensor(x)
    np.testing.assert_allclose(y.detach().numpy(), mean, rtol=1e-5, atol=1e-5)
    assert torch.count_nonzero(uncertainty) == 0
    (y - uncertainty).sum().backward()
    assert torch.isfinite(x.grad).all() and torch.count_nonzero(x.grad)


def test_reproducible_training_and_constant_feature():
    df = make_dataset(32)
    df["octane"] = 98
    models = [DeepEnsemble(k=2, device="cpu").fit(df, epochs=4) for _ in range(2)]
    reference = models[0].predict(df)
    assert np.isfinite(reference).all()
    np.testing.assert_allclose(reference, models[1].predict(df))


def test_invalid_training_data():
    with pytest.raises(ValueError):
        DeepEnsemble(k=0)
    df = make_dataset(10)
    with pytest.raises(ValueError):
        DeepEnsemble().fit(df.iloc[:0])
    df.loc[0, "rpm"] = np.nan
    with pytest.raises(ValueError):
        DeepEnsemble().fit(df)
    with pytest.raises(KeyError):
        DeepEnsemble().fit(df.drop(columns="rpm"))


def test_invalid_model_schema_and_corruption(tmp_path):
    import torch
    from dynamis.api.app import Settings, load_or_train
    path = tmp_path / "bad.pt"
    settings = Settings(model_path=path)
    path.write_bytes(b"")
    with pytest.raises(EOFError):
        load_or_train(settings)
    torch.save({"members": [], "k": 1}, path)
    with pytest.raises(ValueError, match="count"):
        load_or_train(settings)
    model = DeepEnsemble(k=1, device="cpu").fit(make_dataset(20), epochs=1)
    model.features.reverse()
    model.save(str(path))
    with pytest.raises(ValueError, match="schema"):
        load_or_train(settings)
