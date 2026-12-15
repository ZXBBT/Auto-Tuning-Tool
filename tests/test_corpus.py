"""Tests for the curated corpus (add/validate/load)."""

from __future__ import annotations

import pandas as pd

from dynamis.data.corpus import (
    CorpusMeta,
    Fuel,
    Source,
    Vehicle,
    add_log,
    load_corpus,
    validate_metadata,
)
from dynamis.data.synthetic import generate_cobb_wot_log


def _good_meta(entry_id="test01"):
    return CorpusMeta(
        entry_id=entry_id,
        source=Source(type="own_car", consent="self"),
        vehicle=Vehicle(model="MK7 GTI", turbo="IS20"),
        fuel=Fuel(octane_ron=98.0),
        mods=["intake", "downpipe"],
    )


def test_add_and_load_corpus(tmp_path):
    csv = tmp_path / "log.csv"
    generate_cobb_wot_log(seed=11).to_csv(csv, index=False)
    corpus = tmp_path / "corpus"

    res = add_log(str(csv), _good_meta(), corpus_dir=str(corpus))
    assert res.ok
    assert res.qa["wot_segments"] >= 1
    assert res.warnings == []  # full metadata -> no warnings

    entries = load_corpus(str(corpus))
    assert len(entries) == 1
    assert entries[0].meta.fuel.octane_ron == 98.0
    assert entries[0].meta.vehicle.turbo == "IS20"
    assert (corpus / "index.yaml").exists()


def test_rejects_non_wot_log(tmp_path):
    df = pd.DataFrame(
        {
            "Time": [0.0, 0.1, 0.2],
            "Engine Speed": [820, 815, 810],
            "Intake Manifold Pressure": [14.2, 14.1, 14.2],
            "AFR": [14.7, 14.7, 14.7],
            "Accel Pedal Position": [4, 5, 4],
        }
    )
    csv = tmp_path / "idle.csv"
    df.to_csv(csv, index=False)
    res = add_log(str(csv), _good_meta("idle01"), corpus_dir=str(tmp_path / "corpus"))
    assert not res.ok
    assert any("WOT" in p for p in res.problems)


def test_validate_warns_on_missing_context():
    warns = validate_metadata(CorpusMeta(entry_id="bare"))
    joined = " ".join(warns).lower()
    assert "octane" in joined
    assert "turbo" in joined


def test_metadata_yaml_roundtrip(tmp_path):
    import yaml

    meta = _good_meta("rt01")
    p = tmp_path / "m.yaml"
    p.write_text(yaml.safe_dump(meta.to_dict()))
    back = CorpusMeta.from_yaml(str(p))
    assert back.entry_id == "rt01"
    assert back.fuel.octane_ron == 98.0
    assert back.mods == ["intake", "downpipe"]


def test_duplicate_or_invalid_id_never_overwrites(tmp_path):
    import pytest
    csv, root = tmp_path / "a.csv", tmp_path / "corpus"
    generate_cobb_wot_log().to_csv(csv, index=False)
    assert add_log(str(csv), _good_meta(), str(root)).ok
    original = (root / "test01/log.csv").read_bytes()
    generate_cobb_wot_log(seed=99).to_csv(csv, index=False)
    assert not add_log(str(csv), _good_meta(), str(root), force=True).ok
    assert (root / "test01/log.csv").read_bytes() == original
    for key in ("", "..", "a/b", "a\\b", "."):
        with pytest.raises(ValueError):
            add_log(str(csv), _good_meta(key), str(root))


def test_force_and_partial_corpus(tmp_path):
    import pytest
    csv, root = tmp_path / "a.csv", tmp_path / "corpus"
    csv.write_text("Time,RPM,MAP\n0,900,14\n")
    result = add_log(str(csv), _good_meta(), str(root), force=True)
    assert result.ok and result.problems
    (root / "test01/log.csv").unlink()
    with pytest.raises(ValueError, match="missing log"):
        load_corpus(str(root))
    (root / "other").mkdir()
    (root / "other/log.csv").touch()
    with pytest.raises(ValueError, match="missing metadata"):
        load_corpus(str(root))


def test_bad_index_and_failed_write_leave_no_partial_entry(tmp_path, monkeypatch):
    import pytest
    csv, root = tmp_path / "a.csv", tmp_path / "corpus"
    csv.write_text("Time,RPM,MAP\n0,900,14\n")
    root.mkdir()
    index = root / "index.yaml"
    index.write_text("invalid: data")
    with pytest.raises(ValueError, match="index"):
        add_log(str(csv), _good_meta(), str(root), force=True)
    assert index.read_text() == "invalid: data" and not (root / "test01").exists()
    index.write_text("[]")

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr("pathlib.Path.replace", fail)
    with pytest.raises(OSError, match="disk full"):
        add_log(str(csv), _good_meta(), str(root), force=True)
    assert index.read_text() == "[]" and list(root.iterdir()) == [index]
