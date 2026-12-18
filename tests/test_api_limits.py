"""Regression checks for input validation and request admission."""

import asyncio
import csv
import io
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import anyio.to_thread
import httpx
import pandas as pd
import pytest
from fastapi.concurrency import run_in_threadpool

from dynamis.api import Settings, create_app, service
from dynamis.config import EA888_GEN3
from dynamis.physics import OperatingPoint, mvem
from dynamis.physics.constants import P_ATM
from model_stub import PredictorStub


def _csv(width: int, *, leading_blank=False, quoted_header=False) -> bytes:
    header = ["Time", "RPM", "MAP"] + [f"unused_{i}" for i in range(width - 3)]
    if quoted_header:
        header[-1] = "extra,\nchannel"
    out = io.StringIO(newline="")
    if leading_blank:
        out.write("\n  \n")
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerow([0, 4000, 15] + [0] * (width - 3))
    return out.getvalue().encode()


@pytest.mark.parametrize("rpm,status", [(0, 200), (10_000, 200), (10_001, 422), (-1, 422)])
def test_upload_rpm_bounds(rpm, status):
    from fastapi.testclient import TestClient

    app = create_app(ensemble=PredictorStub())
    # No lifespan is needed for request validation and log analysis.
    response = TestClient(app).post("/api/logs/analyze", files={
        "file": ("rpm.csv", f"Time,RPM,MAP\n0,{rpm},15\n".encode()),
    })
    assert response.status_code == status


@pytest.mark.parametrize("width", [512, 513])
@pytest.mark.parametrize("leading_blank,quoted_header", [(False, False), (True, False), (False, True), (True, True)])
def test_csv_width_limits(width, leading_blank, quoted_header):
    data = _csv(width, leading_blank=leading_blank, quoted_header=quoted_header)
    if width == 512:
        assert len(service.parse_upload(data, "sample.csv")) == 1
    else:
        # Wide headers must be rejected before invoking pandas' CSV parser.
        with patch.object(service.pd, "read_csv", side_effect=AssertionError("unexpected parse")):
            with pytest.raises(service.InputError, match="too many columns"):
                service.parse_upload(data, "sample.csv")


@pytest.mark.parametrize("record", [b"0,4000,15,extra\n", b"0,4000\n", b'""\n'])
def test_csv_records_must_match_header_width(record):
    # Reject malformed records before pandas can fill missing columns.
    with pytest.raises(service.InputError, match="columns"):
        service.parse_upload(b"Time,RPM,MAP\n" + record, "sample.csv")


@pytest.mark.parametrize("rpm", [2500, 3500, 5000, 6000, 7000])
def test_spark_sweep_reuses_search_and_preserves_outputs(rpm):
    with patch.object(mvem, "knock_limited_spark", wraps=mvem.knock_limited_spark) as search:
        actual = service.predict_point(PredictorStub(), rpm, 1.5, 0.85, 15, 45, 98)
        assert search.call_count == 1

    op = OperatingPoint(rpm, P_ATM + 1.5e5, 318.15, 0.85, 98)
    expected = [mvem.simulate_wot(op, EA888_GEN3, spark_deg=s) for s in actual["sweep"]["spark_deg"]]
    assert actual["sweep"]["physics_torque"] == [r.torque_nm for r in expected]
    assert actual["sweep"]["physics_knock_margin"] == [r.knock_margin for r in expected]


@pytest.mark.parametrize("sample_id", list(service.SAMPLES))
def test_cached_sample_matches_upload_and_does_not_mutate(sample_id):
    service._cached_sample_log.cache_clear()
    spec = service.SAMPLES[sample_id]
    raw = service.generate_cobb_wot_log(spark_offset_deg=spec["spark_offset_deg"], seed=spec["seed"])
    try:
        with patch.object(service, "generate_cobb_wot_log", return_value=raw) as generate:
            original = service.sample_log(sample_id).df.copy(deep=True)
            upload = service.parse_upload(raw.to_csv(index=False).encode(), f"sample:{sample_id}")
            for octane in (91, 98, 104):
                cached = service.sample_log(sample_id)
                assert service.analyze_log(cached, octane) == service.analyze_log(upload, octane)
                pd.testing.assert_frame_equal(cached.df, original)
            assert generate.call_count == 1
    finally:
        service._cached_sample_log.cache_clear()


def test_simultaneous_sample_requests_generate_only_once():
    service._cached_sample_log.cache_clear()
    barrier = threading.Barrier(2)

    def request():
        barrier.wait(timeout=5)
        return service.sample_log("conservative")

    try:
        with patch.object(service, "generate_cobb_wot_log", wraps=service.generate_cobb_wot_log) as generate:
            with ThreadPoolExecutor(max_workers=2) as workers:
                logs = list(workers.map(lambda _: request(), range(2)))
            assert logs[0] is logs[1]
            assert generate.call_count == 1
    finally:
        service._cached_sample_log.cache_clear()


def test_sample_rate_limit_and_retry_header(monkeypatch):
    from fastapi.testclient import TestClient

    settings = Settings()
    settings.limits["sample"] = (0.001, 30)
    monkeypatch.setattr(service, "sample_log", lambda sample_id: object())
    monkeypatch.setattr(service, "analyze_log", lambda *args, **kwargs: {"result": "ok"})
    client = TestClient(create_app(settings, ensemble=PredictorStub()))
    # A complete integer-octane slider round-trip fits within the normal burst.
    for octane in list(range(91, 105)) + list(range(104, 90, -1)) + [98, 98]:
        assert client.get(f"/api/samples/conservative/analysis?octane={octane}").status_code == 200
    denied = client.get("/api/samples/conservative/analysis")
    assert denied.status_code == 429 and int(denied.headers["Retry-After"]) >= 1


def test_health_responds_while_worker_pool_is_occupied():
    async def exercise():
        limiter = anyio.to_thread.current_default_thread_limiter()
        previous = limiter.total_tokens
        limiter.total_tokens = 2
        release = threading.Event()
        started = [threading.Event(), threading.Event()]

        def block(event):
            event.set()
            release.wait(5)

        tasks = [asyncio.create_task(run_in_threadpool(block, event)) for event in started]
        try:
            for event in started:
                assert await asyncio.to_thread(event.wait, 2)
            transport = httpx.ASGITransport(app=create_app(ensemble=PredictorStub()))
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await asyncio.wait_for(client.get("/api/health"), timeout=1)
                assert response.status_code == 200 and response.json()["model_loaded"] is True
        finally:
            release.set()
            await asyncio.gather(*tasks)
            limiter.total_tokens = previous

    asyncio.run(exercise())


def test_heavy_work_shares_capacity_and_releases_slots(monkeypatch):
    release = threading.Event()
    started = [threading.Event(), threading.Event()]

    def block(event):
        event.set()
        release.wait(5)
        return {"result": "ok"}

    monkeypatch.setattr(service, "predict_point", lambda *args, **kwargs: block(started[0]))
    monkeypatch.setattr(service, "sample_log", lambda _id: object())
    monkeypatch.setattr(service, "analyze_log", lambda *args, **kwargs: block(started[1]))

    async def exercise():
        app = create_app(Settings(heavy_wait_s=0.1), ensemble=PredictorStub())
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            tasks = [
                asyncio.create_task(client.post("/api/predict", json={})),
                asyncio.create_task(client.get("/api/samples/conservative/analysis")),
            ]
            try:
                for event in started:
                    assert await asyncio.to_thread(event.wait, 2)
                denied = await client.post("/api/logs/analyze", files={
                    "file": ("log.csv", b"Time,RPM,MAP\n0,4000,15\n"),
                })
                assert denied.status_code == 429 and denied.headers["Retry-After"] == "1"
                health = await asyncio.wait_for(client.get("/api/health"), timeout=1)
                assert health.status_code == 200
            finally:
                release.set()
                for response in await asyncio.gather(*tasks):
                    assert response.status_code == 200

            def fail(*args, **kwargs):
                raise service.InputError("invalid operating point")

            monkeypatch.setattr(service, "predict_point", fail)
            assert (await client.post("/api/predict", json={})).status_code == 422
            # After an exception both slots must be available again.
            release.clear()
            for event in started:
                event.clear()
            monkeypatch.setattr(service, "predict_point", lambda *a, **k: block(started[0]))
            recovered = [
                asyncio.create_task(client.post("/api/predict", json={})),
                asyncio.create_task(client.get("/api/samples/conservative/analysis?octane=99")),
            ]
            try:
                for event in started:
                    assert await asyncio.to_thread(event.wait, 2)
            finally:
                release.set()
                assert all(r.status_code == 200 for r in await asyncio.gather(*recovered))

    asyncio.run(exercise())


@pytest.mark.skipif(not hasattr(os, "sched_setaffinity"), reason="single-core Linux integration check")
def test_health_during_parallel_predictions_and_large_valid_upload(monkeypatch):
    # A near-limit CSV with normal mapped operating values, plus a prediction burst.
    count = 190_000
    content = (
        "Time,RPM,MAP,Pedal,Charge Air Temp,AFR,Ignition Timing Final\n"
        + "".join(f"{i},{2500 + i * 6000 // (count - 1)},15,100,45,12,10\n" for i in range(count))
    ).encode()
    assert len(content) < 5 * 1024**2
    started = threading.Event()
    original_parse = service.parse_upload

    def mark_parse(*args, **kwargs):
        started.set()
        return original_parse(*args, **kwargs)

    monkeypatch.setattr(service, "parse_upload", mark_parse)

    async def exercise():
        app = create_app(ensemble=PredictorStub())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            upload = asyncio.create_task(client.post("/api/logs/analyze", files={"file": ("valid.csv", content)}))
            predictions = []
            try:
                assert await asyncio.to_thread(started.wait, 5)
                predictions = [asyncio.create_task(client.post("/api/predict", json={})) for _ in range(40)]
                while not upload.done() or any(not task.done() for task in predictions):
                    before = time.monotonic()
                    health = await asyncio.wait_for(client.get("/api/health"), timeout=5)
                    assert health.status_code == 200 and time.monotonic() - before < 5
                    await asyncio.sleep(0.05)
                assert upload.result().status_code == 200
                assert upload.result().json()["qa"]["rows"] == count
                statuses = [task.result().status_code for task in predictions]
                assert 200 in statuses and set(statuses) <= {200, 429}
            finally:
                await asyncio.gather(upload, *predictions, return_exceptions=True)

    affinity = os.sched_getaffinity(0)
    try:
        os.sched_setaffinity(0, {min(affinity)})
        asyncio.run(exercise())
    finally:
        os.sched_setaffinity(0, affinity)
