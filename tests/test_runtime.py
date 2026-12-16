"""Deterministic tests of the in-memory job queue, streams and client limits."""

import asyncio
import threading
from types import SimpleNamespace

import pytest

from dynamis.api.jobs import JobManager, QueueFull
from dynamis.api.ratelimit import TokenBucket, client_ip


def test_refill_and_independent_buckets(monkeypatch):
    clock = iter([0, 0, .25, .5, 1])
    monkeypatch.setattr("dynamis.api.ratelimit.time", SimpleNamespace(monotonic=lambda: next(clock)))
    bucket = TokenBucket(1, 1)
    assert bucket.allow("a") == (True, 0)
    assert bucket.allow("b") == (True, 0)
    assert bucket.allow("a") == (False, .75)
    assert bucket.allow("a") == (False, .5)
    assert bucket.allow("a") == (True, 0)


def test_bucket_capacity_evicts_only_oldest():
    bucket = TokenBucket(.001, 1, max_clients=2)
    for key in "abc":
        assert bucket.allow(key)[0]
    assert len(bucket._buckets) == 2
    assert not bucket.allow("b")[0]
    assert not bucket.allow("c")[0]


def test_concurrent_bucket_consumption():
    from concurrent.futures import ThreadPoolExecutor
    bucket = TokenBucket(.001, 3)
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert sum(ok for ok, _ in pool.map(bucket.allow, ["a"] * 24)) == 3


@pytest.mark.parametrize("trust,headers,expected", [
    (False, {"cf-connecting-ip": "edge"}, "peer"),
    (True, {"cf-connecting-ip": "edge", "x-forwarded-for": "a, b"}, "edge"),
    (True, {"x-forwarded-for": "a, b"}, "b"), (True, {}, "peer"),
])
def test_proxy_identity(trust, headers, expected):
    conn = SimpleNamespace(headers=headers, client=SimpleNamespace(host="peer"))
    assert client_ip(conn, trust) == expected


def test_job_capacity_progress_and_eviction():
    started, release = threading.Event(), threading.Event()
    manager = JobManager(max_pending=2, keep=2)

    def block(progress):
        progress(1, 2)
        started.set()
        release.wait(5)
        progress(2, 2)
        return 1

    try:
        first = manager.submit("test", block)
        assert started.wait(3)
        second = manager.submit("test", lambda progress: 2)
        assert first.snapshot()["progress"]["done"] == 1 and second.status == "queued"
        with pytest.raises(QueueFull):
            manager.submit("test", block)
        release.set()
        manager._pool.submit(lambda: None).result(timeout=5)
        assert first.done == first.total == 2
        assert first.result == 1 and second.result == 2
        manager.submit("test", lambda progress: 3)
        assert manager.get(first.id) is None and manager.get(second.id) is second
    finally:
        release.set()
        manager.shutdown()


def test_sse_progress_disconnect_and_late_subscriber(monkeypatch):
    from dynamis.api import create_app
    from dynamis.api import app as module
    from dynamis.api.jobs import Job

    job = Job(id="test", kind="optimize", status="running", done=1, total=2)
    app = create_app(ensemble=object())
    monkeypatch.setattr(module, "build_cycle", lambda: [])
    monkeypatch.setattr(JobManager, "get", lambda self, key: job)
    endpoint = next(route.endpoint for route in app.routes if route.path.endswith("/events"))

    async def exercise():
        disconnected = False

        async def is_disconnected():
            return disconnected

        request = SimpleNamespace(is_disconnected=is_disconnected)
        async with app.router.lifespan_context(app):
            stream = (await endpoint(job.id, request)).body_iterator
            assert (await anext(stream)).startswith("event: progress")
            disconnected = True
            with pytest.raises(StopAsyncIteration):
                await anext(stream)
            assert job.status == "running"
            job.status, job.result = "done", {"ok": True}
            disconnected = False
            late = (await endpoint(job.id, request)).body_iterator
            assert (await anext(late)).startswith("event: done")
            with pytest.raises(StopAsyncIteration):
                await anext(late)

    asyncio.run(exercise())


@pytest.mark.parametrize("args", [(0, 1, 1), (1, 0, 1), (1, 1, 0)])
def test_invalid_bucket_settings(args):
    with pytest.raises(ValueError):
        TokenBucket(*args)
