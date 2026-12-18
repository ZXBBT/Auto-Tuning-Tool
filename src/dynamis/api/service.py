"""Glue between the HTTP layer and the library: run a pipeline stage, return plain
JSON-safe dicts. Kept free of FastAPI so it is unit-testable on its own."""

from __future__ import annotations

import csv
import io
import math
from dataclasses import asdict
from functools import lru_cache
from threading import Lock
from typing import Any

import numpy as np
import pandas as pd

from ..config import EA888_GEN3
from ..data import COBB_EA888, detect_wot_segments, generate_cobb_wot_log, ingest_dataframe, qa_report
from ..data.schema import LogFrame
from ..data.qa import data_errors
from ..diagnostics import diagnose
from .. import model_contract as domain
from ..model_contract import FEATURES, TARGETS
from ..optimize import SafetyLimits, optimize_sweep
from ..physics import OperatingPoint, simulate_wot
from ..physics.constants import P_ATM, WATT_PER_HP

CAVEAT = (
    "All model outputs come from an uncalibrated physics simulator and a neural surrogate "
    "trained on it. They demonstrate the method, not a real-world tune. Never flash these numbers."
)

# channels plotted in the log view (whichever are present)
PLOT_CHANNELS = [
    "time_s", "rpm", "boost_kpa", "map_kpa", "lambda", "lambda_target", "ignition_deg",
    "knock_retard_cyl1", "knock_retard_cyl2", "knock_retard_cyl3", "knock_retard_cyl4",
    "charge_temp_c", "pedal_pct",
]
MAX_PLOT_POINTS = 1500
MAX_UPLOAD_COLUMNS = 512
MAX_UPLOAD_RPM = 10_000
BASELINE = (12.0, 1.0, 0.92)  # (spark_deg, boost_bar, lambda) reference for the gain figure

SAMPLES = {
    "conservative": {"title": "Conservative tune", "detail": "timing 4 deg below the knock limit", "spark_offset_deg": -4.0, "seed": 3},
    "near-limit": {"title": "Near the knock limit", "detail": "best-safe timing; occasional knock retard", "spark_offset_deg": 0.0, "seed": 0},
}


class InputError(ValueError):
    """The request's data is unusable (bad CSV, missing channels, ...)."""


def clean(obj: Any) -> Any:
    """Recursively convert numpy/pandas scalars and NaN/inf into strict-JSON values."""
    if isinstance(obj, dict):
        return {str(k): clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return clean(obj.tolist())
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        f = float(obj)
        return f if math.isfinite(f) else None
    return obj


# ------------------------------- logs -------------------------------
_sample_lock = Lock()


@lru_cache(maxsize=len(SAMPLES))
def _cached_sample_log(sample_id: str) -> LogFrame:
    spec = SAMPLES[sample_id]
    raw = generate_cobb_wot_log(spark_offset_deg=spec["spark_offset_deg"], seed=spec["seed"])
    return ingest_dataframe(raw, profile=COBB_EA888, meta={"source_path": f"sample:{sample_id}"})


def sample_log(sample_id: str) -> LogFrame:
    """Generate each built-in log once, including concurrent first requests."""
    with _sample_lock:
        return _cached_sample_log(sample_id)


def _validate_csv_shape(content: bytes, max_rows: int) -> None:
    """Check logical records, including quoted headers, before allocating a DataFrame."""
    try:
        with io.TextIOWrapper(io.BytesIO(content), encoding="utf-8-sig", newline="") as stream:
            last_line = ""

            def lines():
                nonlocal last_line
                for last_line in stream:
                    yield last_line

            reader = csv.reader(lines(), strict=True)
            width = None
            rows = 0
            for row in reader:
                # Ignore blank physical lines, while still validating quoted empty fields.
                if not row or (len(row) == 1 and not last_line.strip()):
                    continue
                if len(row) > MAX_UPLOAD_COLUMNS:
                    raise InputError(f"CSV has too many columns (maximum {MAX_UPLOAD_COLUMNS})")
                if width is None:
                    width = len(row)
                    continue
                if len(row) != width:
                    raise InputError("CSV record must have the same number of columns as its header")
                rows += 1
                if rows > max_rows:
                    raise InputError(f"log too long (> {max_rows} rows)")
    except (csv.Error, UnicodeError) as exc:
        raise InputError(f"could not parse CSV: {exc}") from exc


def parse_upload(content: bytes, filename: str, max_rows: int = 200_000) -> LogFrame:
    _validate_csv_shape(content, max_rows)
    try:
        raw = pd.read_csv(io.BytesIO(content), nrows=max_rows + 1)
    except Exception as e:  # pandas raises a zoo of parser errors
        raise InputError(f"could not parse CSV: {e}") from e
    if len(raw) > max_rows:
        raise InputError(f"log too long (> {max_rows} rows)")
    try:
        lf = ingest_dataframe(raw, profile=COBB_EA888, meta={"source_path": filename})
    except (TypeError, ValueError, OverflowError) as exc:
        raise InputError("mapped CSV columns must contain numeric values") from exc
    if lf.missing:
        raise InputError(
            f"missing required channels {lf.missing}; recognised columns: {sorted(lf.df.columns)}"
        )
    errors = data_errors(lf.df)
    if errors:
        raise InputError("; ".join(errors))
    if not lf.df["rpm"].between(0, MAX_UPLOAD_RPM).all():
        raise InputError(f"RPM must be within 0–{MAX_UPLOAD_RPM}")
    return lf


def _downsample(df: pd.DataFrame, n: int) -> pd.DataFrame:
    if len(df) <= n:
        return df
    idx = np.linspace(0, len(df) - 1, n).round().astype(int)
    return df.iloc[np.unique(idx)]


def analyze_log(lf: LogFrame, octane: float = 98.0) -> dict:
    df = lf.df
    try:
        report = diagnose(lf, octane=octane)
    except (ArithmeticError, ValueError) as exc:
        raise InputError("log contains invalid operating values") from exc
    segs = detect_wot_segments(df)
    wot = None
    if segs and "time_s" in df.columns:
        a, b = max(segs, key=lambda s: s[1] - s[0])
        wot = {"t_start": df["time_s"].iloc[a], "t_end": df["time_s"].iloc[b]}
    plot = _downsample(df[[c for c in PLOT_CHANNELS if c in df.columns]], MAX_PLOT_POINTS)
    return clean(
        {
            "source": lf.meta.get("source_path"),
            "qa": qa_report(lf),
            "stats": {
                "peak_boost_bar": float(df["boost_kpa"].max()) / 100,
                "knock_samples": int((df["knock_retard_deg"] > 0.5).sum())
                if "knock_retard_deg" in df else None,
            },
            "wot": wot,
            "wot_rpm": report.wot_rpm,
            "findings": [asdict(f) for f in report.findings],
            "est_power_left_hp": report.est_power_left_hp,
            "report_text": report.render(),
            "series": {c: plot[c].to_numpy() for c in plot.columns},
            "caveat": CAVEAT,
        }
    )


# ---------------------------- explorer ----------------------------
def _features(rpm, boost_bar, lam, spark_deg, charge_temp_c, octane) -> pd.DataFrame:
    spark = np.atleast_1d(np.asarray(spark_deg, dtype=float))
    n = len(spark)
    return pd.DataFrame(
        {
            "rpm": np.full(n, rpm),
            "p_im_pa": np.full(n, P_ATM + boost_bar * 1e5),
            "charge_temp_k": np.full(n, charge_temp_c + 273.15),
            "lam": np.full(n, lam),
            "octane": np.full(n, octane),
            "spark_deg": spark,
        }
    )[FEATURES]


def predict_point(ensemble, rpm, boost_bar, lam, spark_deg, charge_temp_c, octane, sweep_n: int = 43) -> dict:
    """Surrogate (mean +/- sigma) and physics model at one point, plus a spark sweep."""
    tq, km = TARGETS.index("torque_nm"), TARGETS.index("knock_margin")
    omega = 2.0 * math.pi * rpm / 60.0

    mean, std = ensemble.predict(_features(rpm, boost_bar, lam, spark_deg, charge_temp_c, octane))
    op = OperatingPoint(rpm, P_ATM + boost_bar * 1e5, charge_temp_c + 273.15, lam, octane)
    phys = simulate_wot(op, EA888_GEN3, spark_deg=spark_deg)

    sparks = np.linspace(*domain.SPARK, sweep_n)
    s_mean, s_std = ensemble.predict(_features(rpm, boost_bar, lam, sparks, charge_temp_c, octane))
    knock_limit = (phys.knock_limited_deg, phys.knock_unavoidable)
    phys_sweep = [
        simulate_wot(op, EA888_GEN3, spark_deg=float(s), knock_limit=knock_limit)
        for s in sparks
    ]

    return clean(
        {
            "surrogate": {
                "torque_nm": mean[0, tq],
                "torque_sigma": std[0, tq],
                "power_hp": mean[0, tq] * omega / WATT_PER_HP,
                "knock_margin": mean[0, km],
                "knock_margin_sigma": std[0, km],
            },
            "physics": {
                "torque_nm": phys.torque_nm,
                "power_hp": phys.power_hp,
                "knock_margin": phys.knock_margin,
                "mbt_deg": phys.mbt_deg,
                "knock_limited_deg": phys.knock_limited_deg,
                "egt_c": phys.egt_c,
                "afr": phys.afr,
            },
            "sweep": {
                "spark_deg": sparks,
                "torque_mean": s_mean[:, tq],
                "torque_sigma": s_std[:, tq],
                "knock_margin_mean": s_mean[:, km],
                "knock_margin_sigma": s_std[:, km],
                "physics_torque": [r.torque_nm for r in phys_sweep],
                "physics_knock_margin": [r.knock_margin for r in phys_sweep],
            },
        }
    )


# ---------------------------- optimizer ----------------------------
def run_optimize(ensemble, params: dict, progress=None) -> dict:
    limits = SafetyLimits(
        knock_margin_min=params["knock_margin_min"],
        boost_max_bar=params["boost_max_bar"],
        lam_min=params["lam_min"],
        sigma_k=params["sigma_k"],
    )
    rpms = list(range(int(params["rpm_start"]), int(params["rpm_end"]) + 1, int(params["rpm_step"])))
    res = optimize_sweep(
        ensemble, rpms, charge_temp_c=params["charge_temp_c"], octane=params["octane"],
        limits=limits, baseline=BASELINE, progress=progress,
    )
    # Keep full margin precision for clients checking a non-grid floor.
    table = res.table
    return clean(
        {
            "rows": table.to_dict(orient="records"),
            "baseline_power_hp": res.baseline_power_hp,
            "baseline": dict(zip(("spark_deg", "boost_bar", "lambda"), BASELINE)),
            "peak_power_hp": res.peak_power_hp,
            "baseline_peak_hp": res.baseline_peak_hp,
            "gain_hp": res.gain_hp,
            "limits": asdict(limits),
            "params": params,
            "caveat": CAVEAT,
        }
    )


def model_domain() -> dict:
    """The surrogate's training domain: inputs outside it are extrapolation."""
    return {
        "rpm": domain.RPM,
        "boost_bar": domain.BOOST_BAR,
        "charge_temp_c": domain.CHARGE_C,
        "lambda": domain.LAM,
        "octane": domain.OCTANE,
        "spark_deg": domain.SPARK,
    }
