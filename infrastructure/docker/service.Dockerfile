# One image for each Python service: --build-arg SERVICE=identity
ARG PYTHON_IMAGE
ARG UV_IMAGE
FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1 UV_HTTP_RETRIES=8 \
    UV_CONCURRENT_DOWNLOADS=8
WORKDIR /build
COPY pyproject.toml uv.lock .python-version ./
COPY shared/dtps-kit/pyproject.toml shared/dtps-kit/
COPY shared/risk-features/pyproject.toml shared/risk-features/
COPY services/identity-service/pyproject.toml services/identity-service/
COPY services/account-service/pyproject.toml services/account-service/
COPY services/ledger-service/pyproject.toml services/ledger-service/
COPY services/transaction-service/pyproject.toml services/transaction-service/
COPY services/notification-service/pyproject.toml services/notification-service/
COPY services/reporting-service/pyproject.toml services/reporting-service/
COPY services/risk-service/pyproject.toml services/risk-service/
COPY services/reconciliation-service/pyproject.toml services/reconciliation-service/
# Libraries first: this layer is shared by all services and changes only with the lock file
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-default-groups --all-packages --no-install-workspace
ARG SERVICE
COPY shared/dtps-kit shared/dtps-kit
COPY shared/risk-features shared/risk-features
COPY services/${SERVICE}-service services/${SERVICE}-service
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-default-groups --no-editable --inexact --package ${SERVICE}-service

FROM ${PYTHON_IMAGE}
# Nothing is installed at run time, and pip brings old libraries of its own
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin dtps \
    && rm -rf /usr/local/lib/python3*/site-packages/pip* /usr/local/lib/python3*/ensurepip /usr/local/bin/pip*
COPY --from=build /opt/venv /opt/venv
COPY shared/event-schemas /app/event-schemas
COPY infrastructure/kafka/topics.yaml /app/topics.yaml
ARG SERVICE
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    DTPS_EVENT_SCHEMAS=/app/event-schemas DTPS_SERVICE_MODULE=${SERVICE}_service
WORKDIR /app
USER 10001
# `exec` makes Python process 1, so it receives the stop signal
ENTRYPOINT ["/bin/sh", "-c", "exec python -m ${DTPS_SERVICE_MODULE} \"$@\"", "service"]
CMD ["serve"]
