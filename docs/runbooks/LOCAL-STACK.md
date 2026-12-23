# Run the system locally

You need Docker with Compose 2.30 or later. Nothing else is installed on your computer.

```bash
docker compose --profile core up -d --wait
```

The API is at `http://localhost:8080/api/v1`. No other service port is open. Set `DTPS_PORT` if 8080 is in use.

## Secrets

The first start creates random passwords and keys in the Docker volume `dtps_secrets`. The repository contains none. Each service sees only its own folder, and only the migration jobs get the database owner role.

Password of the first administrator, `admin@dtps.local`:

```bash
docker run --rm --entrypoint cat -v dtps_secrets:/s:ro dtps-identity:local /s/identity-setup/dtps_admin_password
```

## Traces and metrics

```bash
DTPS_OTLP_ENDPOINT=http://collector:4318 docker compose --profile core --profile obs up -d --wait
```

Grafana is at `http://localhost:3300`, with Prometheus and Tempo as data sources.

## Tests

| Command | What it does |
|---|---|
| `scripts/check.sh` | Service, security, kit and specification tests, in parallel, on their own PostgreSQL, Kafka and Redis |
| `scripts/e2e.sh e2e` | Use cases through the gateway of the running stack |
| `scripts/e2e.sh recovery` | Opens accounts while relays and consumers are killed |

The first use builds the image `dtps-dev:local`: see [the toolchain check](../../tools/toolchain-check/README.md).

## Stop

```bash
docker compose --profile core --profile obs down      # keeps data
docker compose --profile core --profile obs down -v   # deletes all data and secrets
```

## Problems

| Sign | Cause |
|---|---|
| Services need minutes to become healthy | The computer is overloaded. Stop other containers |
| `Cannot allocate memory` in tests or type checks | Docker has no free memory left |
| `503 PROFILE_NOT_READY` right after email verification | Normal for a moment: the Account Service has not received the user yet |
| An account stays `PENDING_ACTIVATION` | Look at `docker compose logs account-relay ledger-consumer ledger-relay account-consumer` |
