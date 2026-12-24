# Development and CI tooling image. Not a service image.
ARG PYTHON_IMAGE
ARG UV_IMAGE
FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS base
COPY --from=uv /uv /usr/local/bin/uv
# LightGBM needs the OpenMP runtime
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 git \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10001 --create-home dev && mkdir /opt/venv && chown dev /opt/venv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /workspace
USER dev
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

FROM base AS dev
RUN uv sync --locked --no-cache --all-packages --no-install-workspace

FROM base AS ml
RUN uv sync --locked --no-cache --all-packages --no-install-workspace --group ml
