# Dynamis API: FastAPI + the physics/ML pipeline, CPU-only PyTorch.
# The default demo target trains a simulator model. Release builds reuse the runtime target.
# No BuildKit-only syntax, so it also builds where the buildx plugin is absent.
FROM python:3.10.22-slim-trixie AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# dependencies first, in their own layers, so code changes don't re-download them
RUN pip install pip==26.1.2 setuptools==80.9.0
COPY deploy/requirements.txt ./
RUN pip install -r requirements.txt
RUN pip install --no-deps torch==2.11.0+cpu --index-url https://download.pytorch.org/whl/cpu

COPY pyproject.toml README.md ./
COPY src ./src
# --no-index: fail here if pyproject.toml needs something requirements.txt doesn't pin
RUN pip install --no-index --no-build-isolation ".[ml,web]" && pip check

FROM base AS runtime

RUN useradd --create-home --uid 10001 dynamis
USER dynamis

ENV DYNAMIS_MODEL_PATH=/app/models/surrogate.pt \
    DYNAMIS_DEVICE=cpu \
    DYNAMIS_TRUST_PROXY=1
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"

# one worker on purpose: jobs, rate-limit buckets and the model live in process memory
CMD ["uvicorn", "dynamis.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]

# Public self-hosting keeps the simulator model available without private credentials.
FROM runtime AS demo-model
USER root
RUN OMP_NUM_THREADS=1 dynamis train --out /model/surrogate.pt

FROM runtime AS demo
COPY --from=demo-model /model/surrogate.pt /app/models/surrogate.pt
