# Run the system locally

You need Docker with Compose 2.30 or later. Nothing else is installed on your computer.

```bash
docker compose --profile core up -d --wait
```

After a change of the source, build first: `docker compose --profile core build`. The services named `…-setup` own the images, so do not build single services by name.

| Application | Address |
|---|---|
| Customers | `http://localhost:8080` |
| Administration | `http://admin.localhost:8080` |
| Operations | `http://operations.localhost:8080` |

Chrome, Edge and Firefox find the names with `.localhost` without any setting. Safari does not accept the sign-in cookie without HTTPS.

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

Grafana is at `http://localhost:3300`, with Prometheus, Tempo and Loki as data sources and two dashboards: transactions, and the platform. To see what happened to one request, ask Loki for `{service_name=~".+"} |= "ITS CORRELATION ID"`.

Alerts work without the profile `obs`. They arrive as emails to `operators@dtps.local` in the mailbox of the stack, and each one names its runbook:

| Runbook | For |
|---|---|
| [RB-01](RB-01-LEDGER-DISCREPANCY.md) | Records of money do not agree |
| [RB-02](RB-02-STUCK-TRANSACTIONS.md) | Stuck or failing transactions |
| [RB-03](RB-03-API-PROBLEMS.md) | Errors, slow answers or an outage of the API |
| [RB-04](RB-04-EVENTS-DELAYED.md) | Events are late |
| [RB-05](RB-05-DEAD-LETTERS.md) | Events that a consumer could not process |
| [RB-06](RB-06-RESTORE.md) | Restore the databases |
| [RB-07](RB-07-DATABASE-SATURATION.md) | The database cannot keep up |
| [RB-08](RB-08-RISK-MODEL.md) | The Risk Service or its model |
| [RB-09](RB-09-RELEASE.md) | A release, and the way back |
| [RB-10](RB-10-ROTATION.md) | Change keys and passwords, or one has leaked |

`scripts/look.sh SERVICE "SELECT …"` asks a database a question and cannot change it.

## Tests

| Command | What it does |
|---|---|
| `scripts/check.sh` | Service, security, kit and specification tests, in parallel, on their own PostgreSQL, Kafka and Redis |
| `apps/run.sh check` | Types, unit and page tests, and build of the web applications. `apps/run.sh install` once before |
| `scripts/logs.sh` | Counts all warnings and errors of the stack with their reasons, and containers that were started again. With `strict`, an unexpected error is a failure |
| `scripts/browser.sh` | The web applications in a real browser, with accessibility checks |
| `scripts/swap.sh` | Two services restart with exchanged addresses. The wrong service must not answer |
| `scripts/e2e.sh e2e` | Use cases through the gateway of the running stack |
| `scripts/e2e.sh recovery test_account_opening.py` | Opens accounts while processes are killed |
| `scripts/e2e.sh recovery test_transfers.py` | 100 transfers while APIs, workers and PostgreSQL are killed, then all invariants |
| `scripts/e2e.sh recovery test_events.py` | Transfers without Kafka and mail, then consumers that die again and again |
| `scripts/e2e.sh recovery test_risk.py` | Transfers without the Risk Service: fallback rules, then a later assessment |
| `scripts/e2e.sh recovery test_alerts.py` | Breaks parts of the system and waits until each alert has arrived as an email, and has ended |
| `scripts/e2e.sh recovery test_rotation.py` | Changes the signing key and all passwords while people are signed in |
| `scripts/e2e.sh recovery test_restore.py` | Loses the database server under load and restores it from the backup. Prints RPO and RTO |
| `scripts/chaos.sh FS-01` | Breaks one part under load, FS-01 to FS-08 and FS-10. Needs people from `simulate.sh seed` |
| `scripts/drill.sh RB-01` | Makes a problem and carries out its runbook: RB-01, 02, 03 and 07 |
| `scripts/cluster.sh up staging`, `scripts/cluster-test.sh e2e` | The whole system in Kubernetes on this computer, and its tests |
| `scripts/soak.sh` | Concurrency tests 20 times and 10,000 random operation sequences. About half an hour |
| `scripts/benchmark.sh 10,20,40 12` | Transfers per second on the running stack |
| `scripts/benchmark.sh ledger` | The ledger alone, on a PostgreSQL of its own |
| `scripts/simulate.sh seed 200` | Registers 200 invented people with 400 accounts through the API. Without a number: 10,000 with 20,000 |
| `scripts/simulate.sh load mixed 0.2 0.1` | Puts one of the [load shapes](../../tools/simulator/README.md) on the stack, here at 20% of its rate and 10% of its time. Ends with `PASSED` only if every rule holds and all counts agree |

Two workflows on GitHub do the long measurements on a machine that does nothing else: `Measure` and `Full load`. Start them by hand, or push to a branch `measure/…` or `gate/…`.

The first use builds the image `dtps-dev:local`: see [the toolchain check](../../tools/toolchain-check/README.md).

## Emails, dead letters and the audit log

The Notification Service sends real emails to Mailpit, which is only reachable inside the network. The last ones:

```bash
docker compose exec reporting python -c "import json, urllib.request as r; [print(m['To'][0]['Address'], '|', m['Subject']) for m in json.load(r.urlopen('http://mail:8025/api/v1/messages?limit=20'))['messages']]"
```

| Task | How |
|---|---|
| Events that a consumer could not process | `GET /api/v1/ops/dlq` as OPERATOR |
| Send one again after the cause is fixed | `POST /api/v1/ops/dlq/{id}/replay` with a reason. Only the consumer that failed gets it |
| Check the audit log | `docker compose run --rm --no-deps reporting verify-audit`. Exit code 1 means that it was changed |
| Compare all records of money | `POST /api/v1/admin/reconciliation/run` as FINANCE, then `GET` the run. It also runs every 5 minutes |
| Test the newest backup | `scripts/restore.sh check`. The system keeps running |
| Restore the databases | `scripts/restore.sh full`: see [RB-06](RB-06-RESTORE.md) |
| Check the analytics | `docker compose run --rm --no-deps reporting check`. It also runs every 5 minutes, and a problem shows on the page |
| Count the analytics again from the read models | `docker compose run --rm --no-deps reporting backfill` |
| Build the read models again | `docker compose run --rm --no-deps reporting rebuild`. Safe while everything runs |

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
| An account stays `PENDING_ACTIVATION` | Look at `docker compose logs account-background ledger-background` |
