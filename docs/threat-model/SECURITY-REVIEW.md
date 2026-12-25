# Security review (Task 8.4)

Date: 2026-12-25, before release 1.0. It was made by the author of the system, not by an independent person. That is a limit of this review.

## Result

- No open critical or high finding in the code of this project, in its libraries or in its own images, as far as a correction exists.
- Images of other makers have known weaknesses. They are listed below with the reason why they are accepted for now.

## The threats and their tests

All of these run in GitHub Actions. *Checks* runs on every change ([run 51761096300](https://github.com/hassanahsan843-pixel/Distributed-transaction-system/actions/runs/51761096300)).

| Threat | Test | Where |
|---|---|---|
| T-01 stolen passwords and sessions | Limits for sign-ins, reuse of a refresh token ends the session, list of common passwords | `services/identity-service/tests` |
| T-02 a false service | Every internal route without a token, for another audience and without the permission | `tests/security/test_permissions.py`; in Kubernetes also the network rules and the Kafka logins (`tests/kubernetes/access.py`) |
| T-03 changed requests | Another content with a used key gives 422; TLS at the ingress | `tests/money`, `scripts/cluster.sh smoke` |
| T-04 changed ledger | SQL attacks with the role of the service are refused; injected errors are found | `tools/spec-check`, `tests/money/test_reconciliation.py` |
| T-05 false events | A service cannot write to the topic of another one; invalid events become dead letters | `shared/dtps-kit/tests/test_access.py`, `tests/kubernetes/access.py`, `tests/e2e/test_events.py` |
| T-06 denied actions | The tests of the services fail if a public route that changes something succeeds without an audit record; four harmless ones are excepted with their reasons. A changed, missing or moved record breaks the chain | `tests/support.py` with `conftest.py`, `services/reporting-service/tests/test_reporting.py` |
| T-07 data of others | Each public route with an object of another customer answers 404 | `tests/e2e/test_security.py` |
| T-08 secrets in logs and traces | Names, addresses, passwords and tokens of a complete flow are searched for in Loki and Tempo. The error about a wrong setting showed a part of all settings, found while testing the production-like cluster and corrected | `tests/e2e/test_security.py`, `test_basics.py` of the kit |
| T-09 searching for accounts | Limit for lookups, and only a masked name in the answer | `services/account-service/tests` |
| T-10 overload | Large requests are refused; [spike and ramp](../performance-reports/) | `tests/e2e/test_security.py`, workflow *Stress* |
| T-11 poisoned events | Later events are still processed | `shared/dtps-kit/tests/test_messaging.py` |
| T-12 rights of others | The matrix of all routes and roles, generated from the contracts | `tests/security/test_permissions.py` |
| T-13 approving oneself | Refused by the database and by the API | `tools/spec-check`, `tests/money/test_approvals.py` |
| T-14 the way to production | Locked versions with sums, images by digest, Actions by commit, scans of secrets, libraries and images | `pr.yml`, `security.yml` |
| T-15 changed model | A file with another sum is refused | `services/risk-service/tests` |

## Attack scan

ZAP attacked every API and the pages as a person with every role ([run 51760600580](https://github.com/hassanahsan843-pixel/Distributed-transaction-system/actions/runs/51760600580)).

| | |
|---|---|
| Requests | 16,855 |
| Routes on which an attack got as far as a success | 54 |
| Answers with 500 | 0 |
| Findings: high, medium | 0, 0 |
| Findings: low | Missing `Cross-Origin-Resource-Policy` and `Cross-Origin-Embedder-Policy`; answers in another form than JSON |
| Afterwards | A transfer completes, and no rule about money is broken |

The job itself is marked as failed: the script that judges the reports read a file that was no report. It was corrected, and judged the stored reports of the same run as passed.

The low findings stay. No page or answer is meant to be used by another site, and the content security policy forbids embedding. The scan had no example of a review, a discrepancy or a dead letter, so routes with their identifiers were only attacked with identifiers that do not exist.

## Libraries and images

- Python and web libraries: no known weakness.
- The ten images of this project: none that a correction exists for. In Debian, 53 with the level high wait for a correction by Debian. Most count one weakness once for each package that contains it.
- Images of others:

| Image | Highest | Why it is accepted for now |
|---|---|---|
| Kafka | Critical: `brotli-libs` CVE-2026-111497 | A library of the system for tools like curl. Kafka is a Java program and has no Brotli compression |
| PostgreSQL | Critical: Go inside `gosu` CVE-2025-68121 | The program changes the user once at the start, and opens no connection. In Kubernetes it does not run at all |
| Redis, Envoy, Mailpit, Loki, Tempo, Prometheus, Alertmanager, Grafana | High | Reachable only from the internal network. Envoy is the exception: it faces people, so its next version comes first |

`security.yml` scans all of them every week.

## Found and corrected in this phase

| Finding | Correction |
|---|---|
| The gateway turned everybody away when Identity was down for longer than its key cache | Keys are fetched in the background, and the last ones stay |
| Many sign-ins at once filled the memory of Identity, and others waited for minutes | Three password checks at a time, a queue with an end, then 503 |
| pip with old libraries in the images, known weaknesses in nginx and in packages of Alpine | Removed, updated |
| Kafka and Redis had no login | Both have one in Kubernetes. The Compose stack stays without, and is for one computer only |
