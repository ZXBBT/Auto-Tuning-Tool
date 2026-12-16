"""Application-side schema and loader for the private inference package."""

from pathlib import Path

FEATURES = ["rpm", "p_im_pa", "charge_temp_k", "lam", "octane", "spark_deg"]
TARGETS = ["torque_nm", "knock_margin"]

RPM = (2500.0, 7000.0)
BOOST_BAR = (0.3, 2.0)
CHARGE_C = (30.0, 70.0)
LAM = (0.78, 1.0)
OCTANE = (91.0, 104.0)
SPARK = (5.0, 26.0)


def load_model(path: Path, device: str):
    if not path.is_file():
        raise FileNotFoundError(f"required model not found: {path}")
    try:
        from dynamis_model import load_checkpoint
    except ModuleNotFoundError as exc:
        if exc.name != "dynamis_model":
            raise
        raise RuntimeError("install the matching private dynamis-model wheel before loading the model") from exc

    model = load_checkpoint(path, device=device)
    if list(model.features) != FEATURES or list(model.targets) != TARGETS:
        raise ValueError("model features or targets do not match the application schema")
    return model
