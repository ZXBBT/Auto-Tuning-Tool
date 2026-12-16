# The build context contains only the verified, versioned checkpoint.
ARG RUNTIME_IMAGE=dynamis-api-runtime:release
FROM ${RUNTIME_IMAGE}
ARG MODEL_SHA256
COPY surrogate.pt /app/models/surrogate.pt
RUN test -n "$MODEL_SHA256" && echo "$MODEL_SHA256  /app/models/surrogate.pt" | sha256sum --check --strict -
LABEL io.dynamis.model.sha256="${MODEL_SHA256}"
ENV DYNAMIS_REQUIRE_MODEL=1
