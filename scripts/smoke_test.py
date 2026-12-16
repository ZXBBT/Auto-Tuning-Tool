"""Run inside the API container against Caddy on the isolated CI Compose network."""

import json
import os
import re
import time
from urllib.request import Request, urlopen

from websockets.sync.client import connect

from dynamis.data import generate_cobb_wot_log
from dynamis.telemetry import crc_ok

BASE = "http://web:8080"


def api(path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = Request(BASE + "/api/" + path, data, {"Content-Type": "application/json"})
    with urlopen(req, timeout=15) as response:
        return json.load(response)


def check_web():
    with urlopen(BASE, timeout=10) as response:
        html = response.read().decode()
    assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)
    assert 'id="root"' in html and any(path.endswith(".js") for path in assets)
    for path in assets:
        with urlopen(BASE + path, timeout=10) as response:
            assert response.headers.get_content_type() != "text/html" and response.read(1), path
    assert api("health")["model_loaded"]
    members = api("meta")["model"]["members"]
    if os.environ.get("DYNAMIS_REQUIRE_MODEL") == "1":
        assert members >= 1
    else:
        # The public build must use its five-member baked model.
        assert members == 5
    prediction = api("predict", {})
    assert prediction["surrogate"]["torque_nm"] > 0 and prediction["physics"]["torque_nm"] > 0
    print("Frontend assets, baked model and prediction OK")


def check_upload():
    csv = generate_cobb_wot_log(spark_offset_deg=-4).to_csv(index=False).encode()
    form = (
        b'--dynamis-ci\r\nContent-Disposition: form-data; name="file"; filename="demo.csv"\r\n'
        b"Content-Type: text/csv\r\n\r\n" + csv + b"\r\n--dynamis-ci--\r\n"
    )
    headers = {"Content-Type": "multipart/form-data; boundary=dynamis-ci"}
    with urlopen(Request(BASE + "/api/logs/analyze", form, headers), timeout=15) as response:
        result = json.load(response)
    assert result["source"] == "demo.csv" and result["wot"]["t_end"] > result["wot"]["t_start"]
    print("CSV upload and analysis OK")


def check_optimizer():
    job = api("optimize", {"rpm_start": 4000, "rpm_end": 5600, "rpm_step": 800})
    path = "jobs/" + job["id"]
    events = []
    deadline = time.monotonic() + 60
    with urlopen(BASE + "/api/" + path + "/events", timeout=20) as stream:
        assert stream.headers.get_content_type() == "text/event-stream"
        for line in stream:
            if time.monotonic() > deadline:
                raise TimeoutError("Optimizer did not finish within 60 seconds")
            if line.startswith(b"event:"):
                events.append(line[6:].strip())
            if line.startswith(b"data:") and events and events[-1] in (b"done", b"error"):
                break
    status = api(path)
    assert status["status"] == "done", status.get("error")
    assert events and events[-1] == b"done" and all(e == b"progress" for e in events[:-1]), events
    assert all(r["effective_margin"] >= status["result"]["limits"]["knock_margin_min"]
               for r in status["result"]["rows"])
    assert [row["rpm"] for row in status["result"]["rows"]] == [4000, 4800, 5600]
    print("Optimizer and SSE progress OK")


def check_telemetry():
    with connect("ws://web:8080/api/telemetry/ws", open_timeout=10) as ws:
        batches = [json.loads(ws.recv(timeout=5)) for _ in range(3)]
    assert batches[-1]["t"] > batches[0]["t"]
    for batch in batches:
        assert batch["frames"]
        for frame in batch["frames"]:
            data = bytes.fromhex(frame["data"])
            assert len(data) == 8 and crc_ok(frame["id"], data)
    print("WebSocket telemetry and CAN checksums OK")


if __name__ == "__main__":
    check_web()
    check_upload()
    check_optimizer()
    check_telemetry()
