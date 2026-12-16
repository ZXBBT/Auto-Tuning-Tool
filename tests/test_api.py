"""Tests for the HTTP API. Skipped if torch or fastapi isn't installed."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("torch")
pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from dynamis.api import Settings, create_app  # noqa: E402
from dynamis.data import generate_cobb_wot_log  # noqa: E402
from dynamis.model.data import make_dataset  # noqa: E402
from dynamis.model.ensemble import DeepEnsemble  # noqa: E402
from dynamis.telemetry import FRAMES_BY_ID, crc_ok, decode  # noqa: E402


@pytest.fixture(scope="module")
def ensemble():
    return DeepEnsemble(k=2, hidden=(32, 32), device="cpu").fit(make_dataset(n=400, seed=0), epochs=200)


@pytest.fixture(scope="module")
def client(ensemble):
    settings = Settings()
    settings.limits["analyze"] = (30, 30)
    with TestClient(create_app(settings, ensemble=ensemble)) as c:
        yield c


def test_health_and_meta(client):
    h = client.get("/api/health").json()
    assert h["status"] == "ok" and h["model_loaded"]
    m = client.get("/api/meta").json()
    assert m["model"]["members"] == 2
    assert m["domain"]["rpm"] == [2500.0, 7000.0]
    assert "uncalibrated" in m["caveat"]


def test_sample_analysis(client):
    ids = [s["id"] for s in client.get("/api/samples").json()]
    r = client.get(f"/api/samples/{ids[0]}/analysis")
    assert r.status_code == 200
    body = r.json()
    assert body["wot"]["t_end"] > body["wot"]["t_start"]
    assert {f["category"] for f in body["findings"]} >= {"knock", "fueling", "boost", "timing"}
    assert len(body["series"]["rpm"]) == len(body["series"]["time_s"])
    assert client.get("/api/samples/nope/analysis").status_code == 404


def test_upload_analysis_and_bad_input(client, tmp_path):
    csv = generate_cobb_wot_log(spark_offset_deg=-4, seed=1).to_csv(index=False).encode()
    r = client.post("/api/logs/analyze", files={"file": ("pull.csv", csv, "text/csv")}, data={"octane": "95"})
    assert r.status_code == 200, r.text
    assert r.json()["source"] == "pull.csv"

    r = client.post("/api/logs/analyze", files={"file": ("x.csv", b"foo,bar\n1,2\n", "text/csv")})
    assert r.status_code == 422 and "missing required channels" in r.json()["detail"]


def test_predict_and_domain_validation(client):
    r = client.post("/api/predict", json={"rpm": 5000, "boost_bar": 1.5, "lam": 0.85, "spark_deg": 15})
    assert r.status_code == 200
    body = r.json()
    assert body["surrogate"]["torque_nm"] > 0 and body["surrogate"]["torque_sigma"] >= 0
    assert body["physics"]["torque_nm"] > 0
    assert len(body["sweep"]["spark_deg"]) == len(body["sweep"]["torque_mean"]) == len(body["sweep"]["physics_torque"])
    # outside the surrogate's training domain -> rejected, not extrapolated
    assert client.post("/api/predict", json={"rpm": 9000}).status_code == 422


def test_optimize_job_streams_progress_then_result(client):
    r = client.post("/api/optimize", json={"rpm_start": 4000, "rpm_end": 5600, "rpm_step": 800})
    assert r.status_code == 202
    job_id = r.json()["id"]

    events = []
    with client.stream("GET", f"/api/jobs/{job_id}/events") as s:
        name = None
        for line in s.iter_lines():
            if line.startswith("event:"):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                events.append((name, json.loads(line[5:])))
                if name in ("done", "error"):
                    break
    assert events[-1][0] == "done", events[-1]
    result = events[-1][1]["result"]
    assert [row["rpm"] for row in result["rows"]] == [4000, 4800, 5600]
    assert len(result["baseline_power_hp"]) == 3
    # A client subscribing after completion receives only the terminal event.
    assert all(name == "progress" for name, _ in events[:-1])

    status = client.get(f"/api/jobs/{job_id}").json()
    assert status["status"] == "done" and status["result"]["gain_hp"] == result["gain_hp"]
    assert client.get("/api/jobs/doesnotexist").status_code == 404


def test_telemetry_ws_frames_decode_and_faults_are_detectable(client):
    dbc = client.get("/api/telemetry/dbc").json()
    assert {f["frame_id"] for f in dbc["frames"]} == set(FRAMES_BY_ID)

    with client.websocket_connect("/api/telemetry/ws") as ws:
        msg = ws.receive_json()
        for fr in msg["frames"]:
            data = bytes.fromhex(fr["data"])
            assert crc_ok(fr["id"], data)
            assert "counter" in decode(FRAMES_BY_ID[fr["id"]], data)

        ws.send_json({"cmd": "corrupt"})
        bad = 0
        for _ in range(10):
            bad += sum(not crc_ok(f["id"], bytes.fromhex(f["data"])) for f in ws.receive_json()["frames"])
        assert bad == 1


def test_rate_limit_returns_429(ensemble):
    settings = Settings()
    settings.limits = {**settings.limits, "predict": (0.001, 2)}
    with TestClient(create_app(settings, ensemble=ensemble)) as c:
        codes = [c.post("/api/predict", json={}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_startup_survives_unwritable_model_dir(ensemble, tmp_path, monkeypatch):
    """torch.save reports a read-only volume as RuntimeError, not OSError."""
    from dynamis.api.app import load_or_train

    def read_only(self, path):
        raise RuntimeError("open file failed with strerror: Read-only file system")

    monkeypatch.setattr("dynamis.model.data.make_dataset", lambda **kw: None)
    monkeypatch.setattr(DeepEnsemble, "fit", lambda self, *a, **kw: ensemble)
    monkeypatch.setattr(DeepEnsemble, "save", read_only)
    assert load_or_train(Settings(model_path=tmp_path / "surrogate.pt")) is not None


@pytest.mark.parametrize("content", [
    b"", b"Time,RPM,MAP\n", b"Time,RPM,MAP\n0,bad,15\n", b"\xff\xfe",
    b'Time,RPM,MAP\n0,4000,"15\n', b"Time,RPM,MAP\n0,inf,15\n",
    b"Time,RPM,MAP\n0,4000,15\n0,4100,16\n",
    b"Time,RPM,Boost,Pedal\n0,,10,100\n" + b"".join(f"{i},{3000+200*i},10,100\n".encode() for i in range(1, 10)),
])
def test_upload_rejects_unusable_data(client, content):
    response = client.post("/api/logs/analyze", files={"file": ("bad.csv", content, "text/csv")})
    assert response.status_code == 422 and response.json()["detail"]


def test_upload_limits(ensemble):
    from dynamis.api.service import parse_upload, InputError

    row = b"Time,RPM,MAP\n0,4000,15\n"
    with TestClient(create_app(Settings(), ensemble=ensemble)) as c:
        for size, status in [(5 * 1024**2, 200), (5 * 1024**2 + 1, 413)]:
            csv = row.ljust(size, b"\n")
            assert c.post("/api/logs/analyze", files={"file": ("test.csv", csv)}).status_code == status
    csv = b"Time,RPM,MAP\n" + b"".join(f"{i},4000,15\n".encode() for i in range(200_000))
    assert len(parse_upload(csv, "limit.csv")) == 200_000
    with pytest.raises(InputError, match="too long"):
        parse_upload(csv + b"200000,4000,15\n", "limit.csv")


def test_full_log_statistics_before_downsampling():
    from dynamis.api.service import analyze_log, parse_upload

    rows = ["Time,RPM,Boost,Pedal,KR Cyl 1"]
    for i in range(1501):
        rows.append(f"{i},{3000+i},{20 if i == 750 else 10},100,{2 if i == 750 else 0}")
    result = analyze_log(parse_upload("\n".join(rows).encode(), "spike.csv"))
    assert len(result["series"]["time_s"]) == 1500
    assert result["stats"]["peak_boost_bar"] == pytest.approx(1.3789514)
    assert result["stats"]["knock_samples"] == 1


@pytest.mark.parametrize("field,lo,hi", [
    ("rpm", 2500, 7000), ("boost_bar", 0.3, 2), ("lam", 0.78, 1),
    ("spark_deg", 5, 26), ("octane", 91, 104), ("charge_temp_c", 30, 70),
])
def test_predict_domain_edges(field, lo, hi):
    from dynamis.api.app import PredictIn
    for bound in [lo, hi]:
        assert getattr(PredictIn(**{field: bound}), field) == bound
    for value in [lo - 0.001, hi + 0.001, None, "", float("inf"), float("nan"), True]:
        with pytest.raises(ValueError):
            PredictIn(**{field: value})


@pytest.mark.parametrize("params", [
    {"rpm_start": 5000, "rpm_end": 4000}, {"rpm_step": 0}, {"rpm_step": -1},
    {"rpm_step": 1001}, {"sigma_k": 3.01}, {"sigma_k": -1}, {"boost_max": 1.5},
    {"lam_min": 0.77}, {"octane": None}, {"knock_margin_min": 0.51},
])
def test_invalid_optimizer_body(client, params):
    assert client.post("/api/optimize", json=params).status_code == 422


def test_nonfinite_json_and_unknown_field(client):
    for body in ('{"rpm":NaN}', '{"lam":Infinity}', '{"boost_bra":1}'):
        response = client.post("/api/predict", content=body, headers={"Content-Type": "application/json"})
        assert response.status_code == 422


def test_queue_full_and_job_error(ensemble, monkeypatch):
    import threading
    from dynamis.api import service

    started, release = threading.Event(), threading.Event()

    def fail(*args):
        started.set()
        release.wait(5)
        raise ValueError("no feasible result")

    monkeypatch.setattr(service, "run_optimize", fail)
    settings = Settings()
    settings.limits["optimize"] = (1, 20)
    with TestClient(create_app(settings, ensemble=ensemble)) as c:
        try:
            jobs = [c.post("/api/optimize", json={}) for _ in range(8)]
            assert all(r.status_code == 202 for r in jobs) and started.wait(2)
            assert c.post("/api/optimize", json={}).status_code == 429
        finally:
            release.set()
        path = "/api/jobs/" + jobs[-1].json()["id"]
        assert "event: error" in c.get(path + "/events").text
        status = c.get(path).json()
        assert status["status"] == "error" and status["result"] is None
        assert "no feasible" in status["error"]
        monkeypatch.setattr(service, "run_optimize", lambda *args: {"ok": True})
        next_id = c.post("/api/optimize", json={}).json()["id"]
        url = f"/api/jobs/{next_id}/events"
        assert "event: done" in c.get(url).text
        assert c.get(url).text.startswith("event: done")
        assert c.get("/api/jobs/missing/events").status_code == 404


def test_ws_capacity_drop_and_reconnect(ensemble):
    from starlette.websockets import WebSocketDisconnect
    path = "/api/telemetry/ws"
    with TestClient(create_app(Settings(max_ws_clients=1), ensemble=ensemble)) as c:
        with c.websocket_connect(path) as ws:
            expected = len(ws.receive_json()["frames"])
            with pytest.raises(WebSocketDisconnect):
                with c.websocket_connect(path):
                    pass
            ws.send_text("invalid json")
            ws.send_json([])
            ws.send_json({"cmd": "drop"})
            assert any(len(ws.receive_json()["frames"]) == expected - 1 for _ in range(12))
        with c.websocket_connect(path) as ws:
            assert len(ws.receive_json()["frames"]) == expected


def test_ws_session_timeout(ensemble):
    from starlette.websockets import WebSocketDisconnect
    with TestClient(create_app(Settings(ws_session_s=0), ensemble=ensemble)) as c:
        with c.websocket_connect("/api/telemetry/ws") as ws:
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 1000


@pytest.mark.parametrize("field,lo,hi", [
    ("rpm_start", 2500, 6500), ("rpm_end", 3000, 7000), ("rpm_step", 100, 1000),
    ("octane", 91, 104), ("charge_temp_c", 30, 70), ("boost_max_bar", 0.5, 2),
    ("knock_margin_min", 0, 0.5), ("lam_min", 0.78, 0.95), ("sigma_k", 0, 3),
])
def test_optimizer_domain_edges(field, lo, hi):
    from dynamis.api.app import OptimizeIn

    for bound in [lo, hi]:
        assert getattr(OptimizeIn(**{field: bound}), field) == bound
    for value in [lo - 1, hi + 1, None, "", float("inf"), float("nan"), False]:
        with pytest.raises(ValueError):
            OptimizeIn(**{field: value})


@pytest.mark.parametrize("end,expected", [(4000, [4000]), (4999, [4000, 4500])])
def test_optimizer_single_and_partial_steps(ensemble, end, expected):
    from dynamis.api.app import OptimizeIn
    from dynamis.api.service import run_optimize

    params = OptimizeIn(rpm_start=4000, rpm_end=end, rpm_step=500).model_dump()
    result = run_optimize(ensemble, params, progress=None)
    assert [row["rpm"] for row in result["rows"]] == expected
    assert len(result["baseline_power_hp"]) == len(expected)


@pytest.mark.parametrize("octane", ["90.99", "104.01", "nan", "inf"])
def test_invalid_octane_on_sample_and_upload(client, octane):
    url = "/api/samples/conservative/analysis"
    assert client.get(url, params={"octane": octane}).status_code == 422
    files = {"file": ("pull.csv", b"Time,RPM,Boost\n0,3000,10\n")}
    response = client.post("/api/logs/analyze", files=files, data={"octane": octane})
    assert response.status_code == 422


def test_websocket_failed_accept_releases_capacity():
    import asyncio
    from unittest.mock import AsyncMock

    app = create_app(Settings(max_ws_clients=1))
    endpoint = next(route.endpoint for route in app.routes if route.path.endswith("/telemetry/ws"))

    async def exercise():
        ws = AsyncMock()
        ws.client.host = "test"
        ws.accept.side_effect = ConnectionError("closed during handshake")
        for _ in range(2):
            with pytest.raises(ConnectionError):
                await endpoint(ws)
        assert ws.accept.await_count == 2
        ws.close.assert_not_awaited()

    asyncio.run(exercise())


def test_missing_model_fails_without_training_in_release_mode(tmp_path, monkeypatch):
    from dynamis.api.app import load_or_train

    def unexpected_training(*args, **kwargs):
        pytest.fail("production must not train a fallback model")

    monkeypatch.setattr("dynamis.model.data.make_dataset", unexpected_training)
    model = tmp_path / "missing.pt"
    with pytest.raises(FileNotFoundError, match="required model"):
        load_or_train(Settings(model_path=model, require_model=True))
    assert not model.exists()
