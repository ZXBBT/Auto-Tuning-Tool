# Project Dynamis

> Working codename — rename freely. *Dynamis* (δύναμις, "power / potential").

An automated, **physics-informed** engineering pipeline that analyzes vehicle ECU
data logs and calibration maps, learns the underlying engine physics, and proposes
**optimized calibration adjustments** to improve performance — bounded at every step
by hard safety limits and kept human-in-the-loop.

**🔗 Live demo: [tuner.dynamistuning.com](https://tuner.dynamistuning.com)**, self-hosted on a home PC
([direct path](https://direct.dynamistuning.com) · [API docs](https://tuner.dynamistuning.com/api/docs) ·
[how it's deployed](#web-demo)). All outputs come from an uncalibrated simulator; see Status.

## Status

🟢 **v1 pipeline running on simulated data.** The full spine is built and tested —
physics → data → calibration → surrogate (+uncertainty) → constrained optimizer.
Training currently runs on **simulator-generated** data; calibrating against real
EA888 logs (the M3 anchor) is the remaining step to make outputs trustworthy.
Design: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Web demo

The pipeline is also served as a full-stack web app, self-hosted from a home PC and
reachable two ways:

| URL | Ingress path |
|---|---|
| **https://tuner.dynamistuning.com** | Cloudflare Tunnel. The PC dials out to Cloudflare's edge, and the home IP stays hidden |
| **https://direct.dynamistuning.com** | Direct: DNS → home IP (kept current by DDNS) → router port forward → Caddy with a Let's Encrypt cert |

> Hosted on a personal machine, so it may occasionally be offline.

| | |
|---|---|
| ![Optimizer](docs/images/optimizer.png) | ![Live CAN telemetry](docs/images/live-can-dark.png) |
| ![Log analysis](docs/images/log-analysis.png) | ![Physics explorer](docs/images/explorer-dark.png) |

- **Log analysis.** Upload a COBB CSV. You get the WOT pull, findings (observed vs model-estimated), and channel charts.
- **Optimizer.** The constrained optimizer runs as a background job, with live progress over **Server-Sent Events**.
- **Physics explorer.** Sliders query the surrogate ensemble (mean ± 2σ) next to the physics model it imitates.
- **Live CAN.** A simulated ECU streams 8-byte CAN frames over a **WebSocket** at 20 Hz. The browser decodes the
  bit fields itself and checks each frame's **CRC-8 (SAE J1850)** and **alive counter**. Use the fault-injection
  buttons to see both checks catch errors.

**Stack:** FastAPI + uvicorn (`src/dynamis/api/`) · React + TypeScript + Vite + Recharts (`frontend/`) ·
Caddy (static files, reverse proxy, TLS, security headers) · Docker Compose · ingress through a **Cloudflare Tunnel**
(outbound-only, works behind NAT) *or* **direct** via router port forwarding + dynamic DNS + Let's Encrypt.

Authorized deployments run the versioned API and Web images using Docker Engine and Docker Compose.
The API image contains the matching inference wheel and checkpoint from the private
[Dynamis models repository](https://github.com/ZXBBT/dynamis-models).
The [Ubuntu deployment guide](deploy/DEPLOY.md#cloud-server) walks through installation,
downloading the release configuration, choosing the approved digest pair from the private
workflow run summary, and signing in to GHCR with pull access.

For an existing Docker host that already has the matching Compose files, prepare `.env` from
[`.env.example`](.env.example) and fill in both required image references:

```dotenv
DYNAMIS_API_IMAGE=ghcr.io/<owner>/<api-package>@sha256:<api-digest>
DYNAMIS_WEB_IMAGE=ghcr.io/<owner>/<web-package>@sha256:<web-digest>
```

Then authenticate Docker according to the guide and run:

```bash
docker compose config -q
docker compose pull
docker compose up -d --wait
```

Cloud servers, HTTPS and home hosting (tunnel, port forwarding, DNS) are covered step by step in
[`deploy/DEPLOY.md`](deploy/DEPLOY.md).

### Clean Ubuntu self-host verification

In December 2026, the deployment guide was followed on a new local Ubuntu 24.04.5 LTS
x86-64 QEMU VM (2 vCPUs, 4 GB RAM, 20 GB disk). Docker Engine 29.10.2 and Docker Compose
v5.8.1 were installed on the guest using the documented commands. The application commit
was [`bf203f6`](https://github.com/ZXBBT/Auto-Tuning-Tool/commit/bf203f626dd80abb6afd770176c6e1200096eb51),
with the approved `sim-v1.1.0` model and matching inference wheel from the
[private staging release](https://github.com/ZXBBT/dynamis-models/actions/runs/50217554262).

- GHCR authentication, release configuration, digest-pinned image pulls and `docker compose up -d --wait` succeeded.
- The API reported `model_loaded: true` and the frontend returned HTTP 200. Both deployed digests matched the release.
- Nine command-line test groups passed, covering static assets, sample and uploaded CSV analysis,
  input validation, the 43-point prediction sweep, optimizer results and SSE progress, CSV result data,
  CAN WebSocket streaming, CRC/counter checks and injected faults.
- A guest cold boot automatically restored the same API and Web containers without rerunning Compose.
  QEMU's virtual BIOS stalled during the initial warm reboot, so the cold boot used the same virtual disk.

This verification used the private loopback mode with real model artifacts and required only
Docker Engine, Compose and standard Ubuntu utilities on the deployment host. Browser UI interactions,
browser downloads and public ingress were outside this local test's scope. Cloud HTTP/HTTPS and
browser integration are covered by CI. The local test used staging images and did not deploy a production release.

## The one-paragraph idea

Clean, paired `(map-change → outcome)` datasets barely exist online, so we don't try to
learn tuning end-to-end from scraped logs. Instead we build a **differentiable, mean-value
engine model** (physics for structure), **anchor it to abundant real wide-open-throttle
logs** (data for the residuals), and then **optimize *through* that model** under safety
constraints to find calibration changes that increase performance. The first version
targets **steady-state peak power** on **VAG EA888 (MK7 GTI/Golf R)**.

## Scope at a glance (v1)

| Dimension      | v1 choice                                                            |
|----------------|---------------------------------------------------------------------|
| Data           | Simulator-first; real WOT logs as calibration/validation anchor     |
| Simulator      | Differentiable Python mean-value engine model (gray-box)            |
| Model          | Physics-informed forward model, **inverted via constrained optimization** |
| Objective      | Steady-state **peak power** (WOT)                                    |
| Platforms      | **VAG EA888 (MK7 GTI/Golf R)** — v1 target; N55 secondary           |
| Output         | **Advisory** map-change recommendations + confidence (no auto-flash) |

## Continuous integration

[CI](.github/workflows/ci.yml) runs three parallel checks on GitHub-hosted Ubuntu 24.04
runners for branch pushes and pull requests.

- **Backend** runs Ruff and pytest with Python 3.10 and CPU PyTorch and reports line and branch coverage.
- **Frontend** installs the locked npm dependencies, runs ESLint and Vitest, type-checks and builds the app.
- **Docker integration** validates the Compose configurations and builds the isolated test stack from
  source with a test-only predictor. It checks the published port, then runs
  [smoke tests](scripts/smoke_test.py) through Caddy for frontend assets, prediction, CSV upload, optimizer progress
  over SSE and WebSocket telemetry. Playwright exercises the built UI in Chromium. The job also
  checks fresh-release configuration, process reaping, restart and unhealthy-update recovery,
  plus the cloud overlay over HTTP and local HTTPS using Caddy's test CA.

Public CI uses no deployment credentials and publishes no images. The private release workflow verifies the real model and runtime on a separate runner.

For frontend unit and component tests, use Node.js 22.24.0 as in CI and run
`npm ci && npm test` in `frontend/`.
To run the browser tests, install Chromium with `npx playwright install chromium` and run
`DYNAMIS_E2E_URL=http://127.0.0.1:8080 npm run test:e2e` against a disposable stack on an
isolated host. The tests submit optimizer jobs and upload sample data.

## Development

Python 3.10+, isolated venv. CI uses Python 3.10 and CPU PyTorch. For Blackwell / RTX 50-series
development, the matching PyTorch CUDA 12.8 wheel is available from the CUDA wheel index.

```bash
python3 -m venv .venv --without-pip                       # system python may lack ensurepip
curl -fsSL https://bootstrap.pypa.io/get-pip.py | .venv/bin/python
.venv/bin/pip install --no-deps torch==2.11.0+cpu --index-url https://download.pytorch.org/whl/cpu
# For CUDA 12.8 development, use torch==2.11.0+cu128 and the cu128 index instead of the CPU command.
.venv/bin/pip install -c deploy/requirements.txt -e ".[ml,web,dev]"
.venv/bin/python -m pytest -q
```

For full API development install the approved private inference wheel and set `DYNAMIS_MODEL_PATH`
to the matching checkpoint. The API requires both to start. Vite proxies `/api` to uvicorn.

```bash
.venv/bin/pip install /path/to/dynamis_model-1.0.0-py3-none-any.whl
DYNAMIS_MODEL_PATH=/path/to/surrogate.pt .venv/bin/uvicorn dynamis.api.app:create_app --factory --reload --port 8000
cd frontend && npm ci && npm run dev                  # -> http://localhost:5173
```

When you add or change a runtime dependency in `pyproject.toml`, also pin it and its dependencies in
[`deploy/requirements.txt`](deploy/requirements.txt), which the Docker build installs from. (PyTorch is
pinned in [`deploy/api.Dockerfile`](deploy/api.Dockerfile) instead.)

## Usage

After installation, the CLI supports log ingestion, diagnostics, and corpus collection without
PyTorch. `dynamis optimize` requires the approved checkpoint and inference wheel.

> Training/optimization currently use **simulator-generated** data (simulator-first). They
> validate the machinery and are *not* a substitute for real-data calibration — see Status.

The private models repository owns training, generated datasets, evaluation and model releases.

```bash
# generate a synthetic COBB-style WOT log to try the tool
# (--spark-offset -4 leaves timing on the table; omit for an "optimal" tune)
.venv/bin/dynamis make-synthetic --out data/synthetic/demo.csv --spark-offset -4

# ingest + QA a log   /   diagnose it for bottlenecks
.venv/bin/dynamis ingest   data/synthetic/demo.csv
.venv/bin/dynamis diagnose data/synthetic/demo.csv

# optimize using the approved checkpoint and installed matching inference wheel
.venv/bin/dynamis optimize --model /path/to/surrogate.pt --boost-max 1.8 --knock-margin 0.10

# add a real log to the curated corpus
cp configs/metadata_template.yaml mylog.yaml          # fill in fuel / mods / source
.venv/bin/dynamis add-log mylog.csv mylog.yaml

.venv/bin/dynamis --help                              # all commands
.venv/bin/python -m pytest -q                         # tests
```

The standalone `scripts/*.py` demos (e.g. `sanity_mvem.py` and `diagnose_demo.py`) remain
for stage-by-stage exploration and also run with `PYTHONPATH=src python3 <script>`.

API uploads have a default 5 MiB size limit, a 200,000-row limit, a 512-column limit and an RPM range of 0–10,000.
CSV records must match the header width. Mapped channels must be numeric and finite, and
timestamps strictly increasing.
Summary statistics use the full log even when the chart is downsampled. Corpus IDs are
unique. `add-log --force` can bypass QA findings but cannot replace an existing entry.

## Example — optimizer output

The optimizer re-evaluates the rounded settings for each RPM. The `knock_margin` column is
the model mean and `sigma_margin` is the ensemble spread. The requested minimum applies to
`effective_margin = knock_margin - sigma_k * sigma_margin`. If the bounded search cannot
find a feasible row, the sweep fails without exporting a partial result.

The table below is an abridged historical example from an earlier optimizer run using
simulated data. Current exports include the uncertainty columns.

```text
=== recommended WOT calibration (98 RON, 50°C charge) ===
 rpm  boost_bar  lambda  spark_deg  torque_nm  power_hp  knock_margin  active_limit
3000       1.79   0.781        9.9        399       168         0.106  knock
3800       1.79   0.781       12.6        423       226         0.107  knock
4600       1.79   0.781       16.1        440       284         0.103  knock
5400       1.80   0.781       19.9        443       336         0.106  knock
5800       1.80   0.789       22.2        439       358         0.107  knock
6200       1.80   0.822       23.1        432       376         0.132  boost ceiling
6600       1.80   0.781       24.0        423       392         0.192  boost ceiling

peak power: 392 hp   baseline: 201 hp   gain: +191 hp
min knock margin across sweep: 0.103  (limit 0.10)
```

The interesting part is the *reasoning*, not the numbers:
- **boost → ceiling (1.8 bar)** everywhere (maximize air);
- **λ → rich limit (~0.78)** for charge cooling, which buys ignition timing;
- a **knock-limited timing schedule rising 10° → 24°** with RPM;
- the **binding constraint flips `knock` → `boost ceiling`** up top, where knock margin opens up;
- **knock margin held ≥ 0.10** across the sweep (safety as a hard constraint);
- **+191 hp** vs a conservative baseline.

> ⚠️ These numbers come from the **uncalibrated simulator**, so they demonstrate the
> machinery — not a real-world tune. Trustworthy output requires the M3 real-data calibration.

## Intended use & boundaries

Off-road / track / dyno / research use. Recommendations are advisory and require
human + dyno validation before anything is flashed. No emissions-control-defeat
functionality. See [Safety, Legal & Ethics](docs/ARCHITECTURE.md#12-safety-legal--ethics).
