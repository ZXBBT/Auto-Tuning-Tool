"""Regression tests for simulator, data and protocol boundaries."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from dynamis.config import EA888_GEN3
from dynamis.data import detect_wot_segments, ingest_dataframe, qa_report
from dynamis.data.units import to_canonical
from dynamis.diagnostics import diagnose
from dynamis.diagnostics.detectors import detect_boost, detect_fueling, detect_knock
from dynamis.physics import OperatingPoint, simulate_wot
from dynamis.telemetry import FRAMES_BY_ID, crc_ok, decode, encode


def pull(n=10, rise=1500, pedal=95.0):
    return pd.DataFrame({"Time": np.arange(n, dtype=float), "RPM": np.linspace(3000, 3000+rise, n),
                         "Boost": 10., "Pedal": pedal})


@pytest.mark.parametrize("n,rise,pedal,found", [
    (9, 1500, 95, False), (10, 1499, 95, False), (10, 1500, 94.99, False),
    (10, 1500, 95, True), (11, 1501, 100, True),
])
def test_wot_thresholds(n, rise, pedal, found):
    segments = detect_wot_segments(ingest_dataframe(pull(n, rise, pedal)).df)
    assert segments == ([(0, n - 1)] if found else [])


@pytest.mark.parametrize("column,index,value", [
    ("Time", 3, 2.), ("Time", 3, 1.), ("Time", 4, np.inf),
    ("RPM", 0, np.nan), ("RPM", 9, np.nan), ("RPM", 5, np.inf), ("Boost", 3, np.nan),
])
def test_invalid_rows_are_not_valid_pulls(column, index, value):
    df = pull()
    df.loc[index, column] = value
    lf = ingest_dataframe(df)
    assert not detect_wot_segments(lf.df)
    assert qa_report(lf)["data_errors"]


def test_multiple_pulls_and_missing_pedal():
    assert detect_wot_segments(ingest_dataframe(pull().drop(columns="Pedal")).df) == [(0, 9)]
    raw = pd.concat([pull(), pull(1, pedal=0), pull(13, 2500)], ignore_index=True)
    raw["Time"] = np.arange(len(raw))
    lf = ingest_dataframe(raw)
    assert detect_wot_segments(lf.df) == [(0, 9), (11, 23)]
    assert diagnose(lf).wot_rpm == (3000, 5500)


@pytest.mark.parametrize("unit", ["degBTDC", "DEGBTDC", "kPa_abs", "kPa_gauge", "degC", "rpm"])
def test_unit_case(unit):
    assert to_canonical(pd.Series([1.25]), unit).iloc[0] == 1.25


@pytest.mark.parametrize("level,severity", [(0.5, "info"), (0.51, "low"), (1.5, "medium"), (3, "high")])
def test_knock_levels(level, severity):
    df = pd.DataFrame({"rpm": [4000], "knock_retard_deg": [level]})
    assert detect_knock(df)[0].severity == severity


def test_detector_boundaries():
    df = pd.DataFrame({"rpm": [4000, 5000], "boost_kpa": [100., 92.]})
    assert len(detect_boost(df)) == 1
    df.loc[1, "boost_kpa"] = 91.9
    assert len(detect_boost(df)) == 2
    assert detect_fueling(df)[0].severity == "info"
    df["lambda_target"] = 0.9
    df["lambda"] = [0.94, 0.84]
    assert [f.severity for f in detect_fueling(df)] == ["info"]
    df["lambda"] = [0.941, 0.839]
    assert {f.severity for f in detect_fueling(df)} == {"low", "high"}


@pytest.mark.parametrize("size", [0, 1, 7, 9, 16])
def test_reject_malformed_payload_sizes(size):
    frame = FRAMES_BY_ID[0x100]
    payload = encode(frame, {"rpm": 4200}, 1)[:size].ljust(size, b"X")
    assert not crc_ok(frame.frame_id, payload)
    with pytest.raises(ValueError):
        decode(frame, payload)


@pytest.mark.parametrize("key,value", [
    ("rpm", 0), ("rpm", -1), ("rpm", np.nan), ("p_im_pa", -1),
    ("charge_temp_k", 0), ("lam", 0), ("octane", np.inf),
])
def test_invalid_physics_inputs(key, value):
    params = dict(rpm=3500, p_im_pa=180000, charge_temp_k=320)
    params[key] = value
    with pytest.raises(ValueError):
        simulate_wot(OperatingPoint(**params), EA888_GEN3)


def test_power_units():
    result = simulate_wot(OperatingPoint(3500, 180000, 320), EA888_GEN3)
    assert result.torque_nm * 2 * np.pi * result.rpm / 60 == pytest.approx(result.power_kw * 1000)
    assert result.power_hp == pytest.approx(result.power_kw * 1000 / 745.7, rel=1e-4)


@pytest.mark.parametrize("unit,value,expected", [
    ("bar_gauge", -0.1, -10), ("bar_abs", 1.25, 125), ("degF", -40, -40),
    ("g_per_stroke", 0.25, 250), ("mg_per_stroke", 250, 250),
])
def test_conversions(unit, value, expected):
    assert to_canonical(pd.Series([value]), unit).iloc[0] == pytest.approx(expected)


def test_unknown_unit():
    with pytest.raises(ValueError, match="unknown source unit"):
        to_canonical(pd.Series([1]), "invalid")
