# The trusted build context contains the checkpoint and inference wheel.
ARG RUNTIME_IMAGE=dynamis-api-runtime:release
FROM ${RUNTIME_IMAGE}
ARG MODEL_SHA256
ARG WHEEL_SHA256
COPY surrogate.pt /app/models/surrogate.pt
COPY wheel/ /tmp/model-wheel/
USER root
RUN set -eu; \
    set -- /tmp/model-wheel/*.whl; \
    test "$#" -eq 1; \
    printf '%s  %s\n' "$MODEL_SHA256" /app/models/surrogate.pt | sha256sum --check --strict; \
    printf '%s  %s\n' "$WHEEL_SHA256" "$1" | sha256sum --check --strict; \
    python -m pip install --no-index --no-deps "$1"; \
    python -m pip check; \
    rm -f -- "$1"; \
    rmdir /tmp/model-wheel
USER dynamis
LABEL io.dynamis.model.sha256="${MODEL_SHA256}" \
      io.dynamis.model.wheel.sha256="${WHEEL_SHA256}"
