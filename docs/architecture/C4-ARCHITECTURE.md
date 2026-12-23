# C4 Architecture Document

**Project:** Distributed Transaction & Real-Time Processing System (DTPS)
**Document:** 02 of 03 | **Version:** 1.0 | **Date:** 2026-12-23 | **Status:** Draft for approval

Requirements: [SRS.md](../srs/SRS.md). Implementation detail: [TECHNICAL-BLUEPRINT.md](../implementation/TECHNICAL-BLUEPRINT.md).

## Contents

1. [Architecture principles](#1-architecture-principles)
2. [Level 1: System context](#2-level-1-system-context)
3. [Level 2: Containers](#3-level-2-containers)
4. [Service boundaries and data ownership](#4-service-boundaries-and-data-ownership)
5. [Communication](#5-communication)
6. [Trust boundaries](#6-trust-boundaries)
7. [Level 3: Components](#7-level-3-components)
8. [Key runtime flows](#8-key-runtime-flows)
9. [Consistency model](#9-consistency-model)
10. [Level 4: Code](#10-level-4-code)
11. [Deployment view](#11-deployment-view)
12. [Architecture decision records](#12-architecture-decision-records)
13. [Risks and known limits](#13-risks-and-known-limits)

---

## 1. Architecture principles

1. **The ledger decides.** Whether money moved is answered only by the Ledger Service.
2. **Correctness sits in the database.** Constraints, locks and triggers protect the invariants even if application code is wrong.
3. **Every step can be repeated.** Each command and event has an identity; repeating it changes nothing.
4. **An unknown result is not a failure.** After a timeout, ask again; never guess.
5. **One owner per piece of data.** Others use an API, an event, or a published read-only view.
6. **Facts travel by event, commands by API.**
7. **Optional parts may fail.** Notifications, analytics, ML and caches never decide financial correctness.
8. **Split only with a reason.** Eight services, no more, until a measurement justifies it.

---

## 2. Level 1: System context

```mermaid
flowchart TB
    customer(["Customer"])
    admin(["Administrator"])
    finance(["Finance operator"])
    risk(["Risk analyst"])
    auditor(["Auditor"])
    operator(["Monitoring operator"])

    dtps["<b>DTPS</b><br/>Moves money between accounts, records it in a ledger,<br/>detects risk, reconciles and reports"]

    pay["Payment provider<br/>(simulated)"]
    mail["Notification provider<br/>(simulated email)"]

    customer -->|"Opens accounts, sends transfers, reads balances"| dtps
    admin -->|"Manages users, accounts, limits"| dtps
    finance -->|"Ledger, reconciliation, reversals"| dtps
    risk -->|"Decides reviews"| dtps
    auditor -->|"Reads audit trail"| dtps
    operator -->|"Health, metrics, DLQ"| dtps
    pay -->|"Simulated deposits"| dtps
    dtps -->|"Messages to deliver"| mail
```

| Actor or system | Why it interacts | Information exchanged | Channel |
|---|---|---|---|
| Customer | Uses the financial service | Credentials, transfers, balances, statements | Customer app over HTTPS |
| Administrator | Controls users and accounts | User, account and limit changes with reasons | Admin app over HTTPS |
| Finance operator | Keeps the books correct | Journals, discrepancies, approvals | Operations app over HTTPS |
| Risk analyst | Judges uncertain transactions | Scores, reasons, decisions | Operations app over HTTPS |
| Auditor | Checks what happened and who did it | Audit records, ledger entries (read only) | Admin app, read-only views |
| Monitoring operator | Keeps the platform running | Metrics, logs, traces, DLQ replay | Operations app, Grafana |
| Payment provider (simulated) | Brings in money | Deposit instructions with an external reference | HTTPS with a service identity |
| Notification provider (simulated) | Delivers email | Recipient, template, content | SMTP to a local mail catcher |

---

## 3. Level 2: Containers

"Container" means a separately deployable application or data store, not a Docker container.

```mermaid
flowchart TB
    subgraph clients["Client layer"]
        web1["Customer app<br/>React, TypeScript"]
        web2["Admin app<br/>React, TypeScript"]
        web3["Operations app<br/>Finance, Risk, Monitoring"]
    end

    gw["API gateway: Envoy<br/>TLS, routing, JWT check, coarse rate limit"]

    subgraph services["Services: Python, FastAPI"]
        ids["Identity"]
        acc["Account"]
        txn["Transaction"]
        led["Ledger"]
        rsk["Risk"]
        rec["Reconciliation"]
        ntf["Notification"]
        rep["Reporting<br/>and audit"]
    end

    kafka[["Kafka<br/>event backbone"]]

    subgraph data["Data stores"]
        pg[("PostgreSQL<br/>one database per service")]
        redis[("Redis<br/>rate limits, session deny-list, cache")]
        s3[("Object storage<br/>S3-compatible")]
    end

    web1 & web2 & web3 --> gw
    gw --> ids & acc & txn & led & rsk & rec & ntf & rep
    txn -->|"validate"| acc
    txn -->|"assess"| rsk
    txn -->|"hold, post"| led
    acc -->|"close"| led
    rep -->|"statement data"| led
    services -.->|"publish and consume"| kafka
    services --> pg
    services --> redis
    rep --> s3
    rsk --> s3
```

Solid lines are synchronous. The dotted line is asynchronous. All services also send telemetry to the OpenTelemetry Collector (section 11).

### 3.1 Container catalogue

| Container | Technology | Responsibility | Scales by |
|---|---|---|---|
| Customer app | React, TypeScript, Vite | Customer views | Static files |
| Admin app | React, TypeScript, Vite | Administration, approvals, audit | Static files |
| Operations app | React, TypeScript, Vite | Finance, Risk and Monitoring sections, by role | Static files |
| API gateway | Envoy | Single entry point; JWT signature check, routing, body limits, coarse rate limit | Replicas |
| Identity Service | FastAPI | Users, credentials, sessions, tokens, roles, service tokens | Replicas |
| Account Service | FastAPI | Accounts, status, limits, recipient lookup | Replicas |
| Transaction Service | FastAPI, saga worker | Transfer intake, idempotency, workflow, approvals | API and worker separately |
| Ledger Service | FastAPI | Journals, entries, holds, balances | Replicas; limited by its database |
| Risk Service | FastAPI, ONNX Runtime | Rules, scoring, review queue, features | Replicas |
| Reconciliation Service | Scheduler, worker | Compares records, tracks discrepancies | Single active run |
| Notification Service | Consumer, sender | Email and in-app notifications | Up to partition count |
| Reporting Service | Consumer, FastAPI | Read models, statements, analytics, audit store | Up to partition count |
| Kafka | Apache Kafka, KRaft mode | Durable event log | Brokers, partitions |
| PostgreSQL | PostgreSQL | One database and one role set per service | Vertical; replicas as extension |
| Redis | Redis | Data that may be lost without financial harm | – |
| Object storage | SeaweedFS locally, S3 in a cloud | Statements, reports, datasets, models, backups | – |

**Development tooling, not part of the platform:** Transaction Simulator (load, data, fault injection) and ML training jobs.

### 3.2 Processes inside a service

A service is one image started with different commands, so the parts scale and fail separately:

| Process | Command | Present in |
|---|---|---|
| API | `serve` | All |
| Outbox relay | `relay` | All that publish; one active per database |
| Consumer | `consume` | All that subscribe |
| Saga worker | `saga` | Transaction |
| Scheduler | `schedule` | Ledger (hold expiry), Transaction (expiry), Reconciliation, Identity (cleanup) |
| All background work | `background` | All. Relay, consumer, workers and scheduler in one process, for the local Compose profile, where memory matters more than separate scaling |
| Migration | `migrate` | All, as a one-off job before a release |

---

## 4. Service boundaries and data ownership

| Service | Database | Owns | Must not own |
|---|---|---|---|
| Identity | `identity_db` | Users, credentials, sessions, roles, service clients | Balances, accounts |
| Account | `account_db` | Account details, status, limits, limit approvals | Ledger postings, balances |
| Transaction | `transaction_db` | Transactions, saga state, idempotency keys, daily limit usage, approvals for reversals, deposits and adjustments | The authoritative journal |
| Ledger | `ledger_db` | Ledger accounts, journals, entries, holds, balances | Authentication, workflow |
| Risk | `risk_db` | Assessments, rules, features, reviews, model metadata | Balances, transaction status |
| Reconciliation | `reconciliation_db` | Runs and discrepancies | Any change to financial history |
| Notification | `notification_db` | Preferences, messages, delivery attempts | Transaction approval |
| Reporting | `reporting_db` | Read models, aggregates, report jobs, audit log | Authoritative financial records |

**Rules**

1. A service never writes to another service's database.
2. A service never reads another service's tables, with one exception: Reconciliation has `SELECT` on versioned views published by the Ledger and Transaction databases (ADR-012).
3. Database roles enforce both rules. They are not a convention.
4. No foreign key crosses a database. Cross-service references are plain IDs.

---

## 5. Communication

### 5.1 Synchronous calls between services

| Caller | Callee | Purpose | Timeout | Attempts | If it fails |
|---|---|---|---|---|---|
| Transaction | Account | Validate accounts, status, limits | 1 s | 3 | Saga retries later; after 10 min `FAILED` |
| Transaction | Risk | Assess | 500 ms | 2 | Fallback policy FR-08.6 |
| Transaction | Ledger | Place or release hold | 2 s | 3 | Saga retries later |
| Transaction | Ledger | Post | 2 s | 3 | Saga retries until a definite answer |
| Account | Ledger | Close account if balance is zero | 2 s | 2 | Closure refused with `503`, can be retried |
| Reporting | Ledger | Statement data | 10 s | 2 | Report job retried |
| Notification | Identity | Contact address, mint verification or reset token | 1 s | 2 | Message stays queued and is retried |
| All | Identity | Service token, public keys, session check fallback | 1 s | 2 | Use cached keys and token until expiry |

Each caller uses a circuit breaker and a bounded connection pool per callee (bulkhead). Immediate retries use exponential backoff with full jitter. The attempts above are inside one saga step attempt; the saga then schedules later attempts.

### 5.2 Asynchronous events

```mermaid
flowchart LR
    ids["Identity"] --> t1[["dtps.identity.events.v1"]]
    acc["Account"] --> t2[["dtps.account.events.v1"]]
    txn["Transaction"] --> t3[["dtps.transaction.events.v1"]]
    led["Ledger"] --> t4[["dtps.ledger.events.v1"]]
    rsk["Risk"] --> t5[["dtps.risk.events.v1"]]
    rec["Reconciliation"] --> t6[["dtps.reconciliation.events.v1"]]

    t1 --> ntf["Notification"]
    t1 --> rep["Reporting"]
    t1 --> acc2["Account"]
    t2 --> led2["Ledger"]
    t2 --> txn2["Transaction"]
    t2 --> rep
    t2 --> ntf
    t3 --> ntf
    t3 --> rep
    t3 --> rsk2["Risk"]
    t4 --> acc2
    t4 --> rep
    t5 --> txn2
    t5 --> rep
    t6 --> rep
    t6 --> ntf
```

All services also publish to `dtps.audit.events.v1`, which Reporting consumes. The event catalogue is in Blueprint section 5.

### 5.3 When to use which

| Need | Use |
|---|---|
| The caller cannot continue without the answer | REST with timeout |
| Telling others that something happened | Kafka event through the outbox |
| Starting work in another service that can wait | Kafka event |
| Reading the authoritative balance | REST to the Ledger |

---

## 6. Trust boundaries

```mermaid
flowchart LR
    subgraph z0["Zone 0: untrusted"]
        browser["Browsers and simulator"]
    end
    subgraph z1["Zone 1: edge"]
        ing["Ingress: TLS"] --> gw["Envoy gateway"]
    end
    subgraph z2["Zone 2: services"]
        svc["Services"]
    end
    subgraph z3["Zone 3: data"]
        store[("PostgreSQL, Kafka, Redis, object storage")]
    end
    subgraph z4["Zone 4: operations"]
        obs["Prometheus, Grafana, Loki, Tempo"]
    end
    browser -->|"HTTPS"| ing
    gw -->|"User JWT forwarded"| svc
    svc -->|"Service JWT between services"| svc
    svc -->|"Per-service credentials"| store
    svc -->|"Telemetry"| obs
```

| Crossing | Control |
|---|---|
| 0 → 1 | TLS, body size limit, IP rate limit, JWT signature check. Client-supplied internal headers are removed |
| 1 → 2 | JWT verified again by the service, then permission and ownership checks. `/internal/*` is never routed by the gateway |
| 2 → 2 | Service JWT with the callee as audience and an explicit scope such as `ledger:post`; network policy lists allowed pairs |
| 2 → 3 | Separate database role, Kafka principal and storage credentials per service |
| 2 → 4 | Telemetry field allow-list. Grafana needs its own login |

---

## 7. Level 3: Components

Every service has these shared components from the service kit, so they are not repeated below: authentication middleware, permission guard, problem-details error handler, correlation and tracing middleware, health endpoints, outbox writer and relay, inbox, settings loader.

### 7.1 Transaction Service

```mermaid
flowchart TB
    api["Transaction API controller"] --> val["Request validator"]
    val --> idem["Idempotency manager"]
    idem --> intake["Transfer intake use case"]
    intake --> db[("transaction_db")]
    appr["Approval use cases"] --> intake
    worker["Saga worker"] --> orch["Saga orchestrator"]
    orch --> sm["State machine"]
    orch --> lim["Daily limit guard"]
    orch --> accc["Account client"]
    orch --> riskc["Risk client and fallback policy"]
    orch --> ledc["Ledger client"]
    sm --> db
    lim --> db
    worker --> db
    cons["Event consumers<br/>account, risk"] --> db
    sched["Expiry scheduler"] --> db
    relay["Outbox relay"] --> db
    relay --> k[["Kafka"]]
    k --> cons
```

| Aspect | Detail |
|---|---|
| Responsibilities | Accept requests once, drive the workflow, own transaction status, enforce the daily limit, maker-checker for reversals, deposits and adjustments |
| APIs | `/api/v1/transactions`, `/api/v1/deposits`, `/api/v1/adjustments`, `/api/v1/transaction-approvals` |
| Produces | `transaction.created`, `.under_review`, `.posted`, `.completed`, `.rejected`, `.failed`, `.cancelled`, `.expired`, `.reversed` |
| Consumes | `account.*` (local reference copy), `risk.review_decided` |
| Dependencies | Account, Risk, Ledger, PostgreSQL. Kafka only for publishing and review decisions |
| Failure behaviour | Workflow state is persisted before and after each call. A crashed worker's lease expires after 30 s and another continues |
| Permissions | Holds `account:validate`, `risk:assess`, `ledger:hold`, `ledger:post`. The only service with `ledger:post` |

### 7.2 Ledger Service

```mermaid
flowchart TB
    iapi["Internal command API<br/>hold, release, post, close"] --> hold["Hold manager"]
    iapi --> post["Posting engine"]
    papi["Public query API<br/>balance, entries, journals"] --> qry["Balance and statement queries"]
    hold --> dom["Domain rules<br/>balance, currency, account state"]
    post --> dom
    dom --> repo["Repositories with ordered row locks"]
    repo --> db[("ledger_db<br/>constraints and append-only triggers")]
    qry --> db
    cons["Account event consumer"] --> open["Ledger account manager"]
    open --> db
    exp["Hold expiry job"] --> hold
```

| Aspect | Detail |
|---|---|
| Responsibilities | Authoritative financial record; prevents overspending; holds; statements data |
| APIs | Public: balance, entries, journals. Internal: `/internal/v1/holds`, `/internal/v1/journals`, `/internal/v1/ledger-accounts/{id}/close` |
| Produces | `ledger.account_opened`, `ledger.journal_posted`, `ledger.balance_changed` |
| Consumes | `account.created`, `account.status_changed` |
| Dependencies | PostgreSQL only. It calls no other service |
| Failure behaviour | A command commits completely or not at all. Repeats return the first result. If its database is down it returns `503` |
| Permissions | Runtime role can insert journals and entries but not update or delete them |

### 7.3 Identity Service

Components: registration, login, token issuer (EdDSA keys, JWKS endpoint), session manager with refresh rotation, password hasher, role manager, service-client token issuer, cleanup job.

| Aspect | Detail |
|---|---|
| APIs | `/api/v1/users`, `/api/v1/auth/*`, `/api/v1/admin/users`, `/internal/v1/service-token`, `/internal/v1/sessions/{id}`, `/internal/v1/users/{id}/contact`, `/internal/v1/users/{id}/action-tokens`, `/.well-known/jwks.json` |
| Produces | `user.registered`, `user.verified`, `user.status_changed`, `user.role_changed`, `session.revoked`, `user.action_token_requested` (carries no secret) |
| Consumes | None |
| Dependencies | PostgreSQL, Redis |
| Failure behaviour | If down, existing access tokens keep working until expiry (10 min); no new logins |
| Permissions | Only holder of the token signing key |

### 7.4 Account Service

Components: account API, status state machine, limit manager with maker-checker, recipient lookup, account number generator, activation consumer.

| Aspect | Detail |
|---|---|
| APIs | `/api/v1/accounts`, `/api/v1/admin/accounts`, `/api/v1/limit-approvals`, `/internal/v1/accounts/validate-transfer` |
| Produces | `account.created`, `account.activated`, `account.status_changed`, `account.limits_changed` |
| Consumes | `ledger.account_opened`, `user.verified`, `user.status_changed` |
| Dependencies | PostgreSQL, Ledger (closure only) |
| Failure behaviour | If down, new transfers are accepted and wait in `VALIDATING` |
| Permissions | Holds `ledger:close-account` only |

### 7.5 Risk Service

Components: assessment API, rules engine, feature builder (same library as training), model scorer, decision combiner, review queue, event consumer that maintains features, drift monitor.

| Aspect | Detail |
|---|---|
| APIs | `/internal/v1/assessments`, `/api/v1/risk/reviews`, `/api/v1/risk/models` |
| Produces | `risk.assessment_completed`, `risk.review_decided` |
| Consumes | `transaction.*`, `account.created` |
| Dependencies | PostgreSQL, object storage (model file, loaded at start) |
| Failure behaviour | Model missing or failing → rules only. Service down → callers apply FR-08.6. Reviews for fallback cases are created from the `transaction.under_review` event |
| Permissions | Cannot call the Ledger or change transactions directly |

### 7.6 Reconciliation Service

Components: scheduler, run manager, check library (balance, hold, journal, transaction, stuck work), discrepancy classifier, discrepancy API.

| Aspect | Detail |
|---|---|
| APIs | `/api/v1/admin/reconciliation`, `/api/v1/admin/reconciliation/run`, `/api/v1/admin/reconciliation/discrepancies` |
| Produces | `reconciliation.run_completed`, `reconciliation.discrepancy_detected` |
| Consumes | None |
| Dependencies | Read-only views in `ledger_db` and `transaction_db` |
| Failure behaviour | An incomplete run is `FAILED`, never `PASSED`. A run can be repeated safely |
| Permissions | `SELECT` on `recon_v1` views only |

### 7.7 Notification Service

Components: event consumer, template renderer, preference manager, channel adapters (email, in-app), retry scheduler, circuit breaker on the provider.

| Aspect | Detail |
|---|---|
| APIs | `/api/v1/notifications`, `/api/v1/notification-preferences` |
| Produces | `notification.delivery_failed` |
| Consumes | `transaction.*`, `user.*`, `account.*`, `session.revoked`. Staff hear of discrepancies through the alert `LedgerInvariantBroken`, not from here |
| Dependencies | PostgreSQL, Identity (contact address and single-use link tokens, fetched at send time), simulated mail server |
| Failure behaviour | Messages queue in its database and are retried for up to 24 hours |
| Permissions | No access to financial APIs |

### 7.8 Reporting Service

Components: projection consumers, rollup calculator, statement and report generator, audit module (append-only, hash chain), export, operations module (live metrics, DLQ inspection and replay).

| Aspect | Detail |
|---|---|
| APIs | `/api/v1/reports`, `/api/v1/accounts/{id}/statements`, `/api/v1/accounts/{id}/balance-history`, `/api/v1/analytics`, `/api/v1/audit`, `/api/v1/ops` (health summary, DLQ inspection and replay) |
| Produces | Audit events; replayed DLQ events to the retry topic of the original consumer |
| Consumes | All domain topics and the audit topic |
| Dependencies | PostgreSQL, object storage, Ledger (statement data) |
| Failure behaviour | Data becomes stale and is labelled so. Read models can be rebuilt by replay |
| Permissions | `ledger:read-statement` only |

---

## 8. Key runtime flows

### 8.1 Successful transfer

```mermaid
sequenceDiagram
    autonumber
    participant C as Customer app
    participant T as Transaction API
    participant W as Saga worker
    participant A as Account
    participant R as Risk
    participant L as Ledger
    participant K as Kafka
    C->>T: POST /transactions with Idempotency-Key
    T->>T: One DB transaction: key, transaction, saga, outbox
    T-->>C: 202 Accepted, PENDING
    W->>W: Claim saga, PENDING to VALIDATING
    W->>A: Validate accounts and limits
    A-->>W: Valid
    W->>W: Reserve daily limit, then RISK_CHECK
    W->>R: Assess
    R-->>W: APPROVE
    W->>W: PROCESSING
    W->>L: Place hold (transaction id)
    L-->>W: Hold active
    W->>L: Post journal (transaction id)
    L->>L: One DB transaction: entries, balances, hold captured, outbox
    L-->>W: Journal id
    W->>W: POSTED, then COMPLETED, with outbox events
    W-)K: transaction.posted, transaction.completed
    K-)C: Notification Service informs both parties
```

### 8.2 Manual review and compensation

```mermaid
sequenceDiagram
    autonumber
    participant W as Saga worker
    participant R as Risk
    participant L as Ledger
    participant K as Kafka
    participant N as Risk analyst
    W->>R: Assess
    R-->>W: REVIEW
    W->>L: Place hold (26 h lifetime)
    L-->>W: Hold active
    W->>W: UNDER_REVIEW, saga parked
    W-)K: transaction.under_review
    K-)R: Create review case
    N->>R: Decide
    R-)K: risk.review_decided
    K-)W: Decision consumed once
    alt Approved
        W->>L: Post journal
        L-->>W: Posted
    else Rejected, cancelled or expired
        W->>W: Terminal status, saga COMPENSATING
        W->>L: Release hold
        L-->>W: Released
        W->>W: Return daily limit, saga COMPENSATED
    end
```

### 8.3 Crash after posting

```mermaid
sequenceDiagram
    autonumber
    participant W1 as Worker 1
    participant L as Ledger
    participant DB as transaction_db
    participant W2 as Worker 2
    W1->>L: Post journal for T
    L->>L: Commit
    Note over W1: Crashes before saving the answer
    W2->>DB: Claim saga after lease expiry
    W2->>L: Post journal for T again
    L-->>W2: Existing journal, replayed = true
    W2->>DB: POSTED, then COMPLETED
```

### 8.4 Account opening

```mermaid
sequenceDiagram
    autonumber
    participant C as Customer
    participant A as Account
    participant K as Kafka
    participant L as Ledger
    C->>A: POST /accounts
    A-->>C: 201, PENDING_ACTIVATION
    A-)K: account.created
    K-)L: Open ledger account, zero balance
    L-)K: ledger.account_opened
    K-)A: Set ACTIVE
```

---

## 9. Consistency model

| Data | Guarantee | How |
|---|---|---|
| Journals, entries, holds, balances | Strong, inside `ledger_db` | One ACID transaction with row locks |
| Transaction status and saga step | Strong, inside `transaction_db` | One ACID transaction with version check |
| Transaction status compared with the ledger | Eventual, always converges | Saga retries; reconciliation verifies |
| Daily limit usage | Strong, inside `transaction_db` | Conditional update |
| Account status in the Ledger and Transaction copies | Eventual, target 5 s | Events; authoritative check during validation |
| Read models, notifications, analytics, audit | Eventual, target 5 s at p95 | Events, versioned projections |

**Read-after-write.** The balance endpoint and `GET /transactions/{id}` read the authoritative databases. A client that sees `POSTED` will see the new balance. List views in Reporting may lag and show `as_of`.

**Delivery guarantees.**

| Term | Meaning | Where in DTPS |
|---|---|---|
| At most once | May be lost, never repeated | Not used for business data; accepted for telemetry |
| At least once | Never lost, may repeat | Outbox to Kafka, Kafka to consumers, saga commands |
| Effectively once | Repeats have no further effect | Inside one database, using unique identities and the inbox |

DTPS does **not** claim exactly-once delivery across Kafka, PostgreSQL and services. The financial effect happens once because the ledger refuses a second posting for the same transaction.

---

## 10. Level 4: Code

### 10.1 Service layout

```text
services/transaction-service/
├── src/transaction_service/
│   ├── api/              # Routes, request and response models. No business rules
│   ├── application/      # Use cases, unit-of-work boundaries, saga steps
│   ├── domain/           # Entities, Money, state machine, rules. No framework imports
│   ├── infrastructure/   # Repositories, HTTP clients, settings adapters
│   ├── messaging/        # Event builders, consumers
│   ├── security/         # Permissions and ownership checks
│   ├── config/           # Typed settings
│   └── main.py           # Commands: serve, relay, consume, saga, schedule, migrate
├── tests/{unit,integration,contract}/
├── migrations/
├── Dockerfile
└── pyproject.toml
```

The brief lists `requirements.txt`. DTPS uses `pyproject.toml` with one locked dependency set (`uv.lock`) for the repository, which pins hashes (ADR-018). Cross-service tests live in the top-level `tests/` folder.

### 10.2 Dependency rule

```mermaid
flowchart LR
    api["api"] --> app["application"]
    msg["messaging"] --> app
    app --> dom["domain"]
    infra["infrastructure"] --> app
    infra --> dom
```

`domain` imports nothing from the other layers. `application` defines ports (protocols) that `infrastructure` implements.

Small services (Identity, Account, Reconciliation, Notification) use one module per layer instead of a folder, and their use cases call SQL directly: `api` → `application` → `domain`. Their rules live mostly in PostgreSQL constraints and locks, so they are tested against a real database, and a repository layer would only hide that. Migrations are part of the package, and one parameterised Dockerfile builds every service image.
 `import-linter` fails the build when the rule is broken. Services never import each other; they share only `shared/` packages.

### 10.3 Central domain types

| Type | Service | Rule it protects |
|---|---|---|
| `Money(amount: Decimal, currency)` | Shared | BR-06, BR-10. Refuses floats and mixed currencies |
| `TransactionStatus` and `transition()` | Transaction | BR-12 |
| `Saga`, `SagaStep` | Transaction | BR-18 |
| `Journal`, `Entry`, `Side` | Ledger | BR-02 |
| `Hold` | Ledger | BR-01 |
| `RequestFingerprint` | Transaction | BR-23 |

### 10.4 Repository layout

As in part 14 of the brief, with these changes: `shared/` holds installable packages (`dtps-kit`, `event-schemas`, `api-contracts`), `apps/` gains a shared `ui` package, and `tools/simulator/` holds the Transaction Simulator. The full tree is in the [Implementation Plan](../implementation/IMPLEMENTATION-PLAN.md#3-repository-structure).

---

## 11. Deployment view

```mermaid
flowchart TB
    user(["User"]) --> ing["Ingress controller<br/>TLS"]
    subgraph cluster["Kubernetes cluster"]
        subgraph nsEdge["namespace: dtps-edge"]
            ing --> envoy["Envoy, 2 replicas"]
            ing --> webs["Web apps"]
        end
        subgraph nsApp["namespace: dtps-app"]
            apis["API deployments with HPA"]
            workers["Saga workers, consumers, relays"]
            jobs["Migration jobs, CronJobs"]
        end
        subgraph nsData["namespace: dtps-data"]
            pg[("PostgreSQL StatefulSet")]
            kf[("Kafka StatefulSet")]
            rd[("Redis")]
            obj[("Object storage")]
        end
        subgraph nsObs["namespace: dtps-obs"]
            otel["OpenTelemetry Collector"] --> prom["Prometheus"]
            otel --> loki["Loki"]
            otel --> tempo["Tempo"]
            graf["Grafana"] --> prom & loki & tempo
        end
        envoy --> apis
        apis & workers --> nsData
        apis & workers --> otel
    end
```

| Environment | Runtime | Purpose |
|---|---|---|
| `local` | Docker Compose with profiles | Daily development |
| `ci` | Testcontainers, temporary kind cluster | Verification |
| `staging` | kind | Release candidate, smoke tests, chaos |
| `production-like` | Separate kind cluster, or cloud as extension | Demonstration; faults cannot be enabled |

A local PostgreSQL StatefulSet with one instance is a single point of failure. That is accepted for the demo and covered by backups. A cloud deployment should use a managed, replicated database.

---

## 12. Architecture decision records

All are **Accepted** as of 2026-12-23 unless stated. ADR-001 to ADR-008 answer the questions in the brief. During Phase 0 each is copied to `docs/adr/` so that later changes are tracked one by one.

### ADR-001 PostgreSQL is the authoritative financial database
- **Context:** The ledger needs atomic multi-row writes, strict constraints and exact decimals.
- **Alternatives:** MySQL; MongoDB; a distributed SQL database (CockroachDB, YugabyteDB); a purpose-built ledger (TigerBeetle).
- **Decision:** PostgreSQL, one database per service.
- **Trade-offs:** Mature, with deferred constraint triggers and `NUMERIC`. Write throughput is limited by one primary.
- **Consequences:** Invariants are enforced in the database. Horizontal write scaling would need sharding by account, which is an extension.

### ADR-002 Kafka for asynchronous communication
- **Context:** Several consumers need the same events, in order per transaction, and must be able to replay.
- **Alternatives:** RabbitMQ; Redis Streams; NATS JetStream; polling over HTTP.
- **Decision:** Apache Kafka in KRaft mode.
- **Trade-offs:** Retained, replayable, partitioned log. Heavier to run, and retry and DLQ must be built.
- **Consequences:** Consumers must be idempotent. Kafka is not on the path that moves money.

### ADR-003 Double-entry ledger
- **Context:** A single balance column cannot explain itself or prove that money was not created.
- **Alternatives:** Balance column with a history table; single-entry log.
- **Decision:** Append-only journals with balanced debit and credit entries.
- **Trade-offs:** More rows and more discipline, in return for self-checking records.
- **Consequences:** Every flow needs two sides, so system accounts such as cash clearing exist. Corrections are new journals.

### ADR-004 Services own their data
- **Context:** Shared tables tie services together and bypass business rules.
- **Alternatives:** One shared database; one schema per service with cross-schema queries.
- **Decision:** One logical database and separate credentials per service. All run on one PostgreSQL server locally.
- **Trade-offs:** No cross-service joins or transactions.
- **Consequences:** Sagas, events and reconciliation are required. Any service's database can later move to its own server.

### ADR-005 Mandatory idempotency keys
- **Context:** Clients cannot know whether a request that timed out was executed.
- **Alternatives:** Detect duplicates by similar content and time; optional keys.
- **Decision:** The key is required on every endpoint with a financial effect, stored in PostgreSQL in the same database transaction as the new record.
- **Trade-offs:** Clients must manage keys. Heuristic detection would block genuine repeated payments.
- **Consequences:** No "in progress" state exists: concurrent duplicates wait on the unique index and then read the committed result. Redis is not used for this.

### ADR-006 Transactional outbox
- **Context:** A database commit and a Kafka publish cannot be made atomic.
- **Alternatives:** Publish after commit (can lose events); publish before commit (can announce things that did not happen); change data capture with Debezium.
- **Decision:** An outbox table with a polling relay, one active relay per database chosen by advisory lock.
- **Trade-offs:** Simple and has no extra infrastructure. Adds polling load and tens of milliseconds of delay. One relay per database keeps order but limits throughput, mitigated by batching.
- **Consequences:** Events may be published twice, so consumers need the inbox. CDC is the upgrade path if the relay becomes a bottleneck.

### ADR-007 Orchestrated saga
- **Context:** A transfer spans Account, Risk and Ledger, which have separate databases.
- **Alternatives:** Two-phase commit; choreography through events only; a workflow engine such as Temporal.
- **Decision:** The Transaction Service orchestrates, with persisted state, leases and compensations. Ledger posting is the pivot: before it the saga can compensate, after it the saga only goes forward.
- **Trade-offs:** The flow is visible in one place. We maintain the engine ourselves, which is part of what the project demonstrates; Temporal would be a reasonable commercial choice.
- **Consequences:** Every participant command must be idempotent, and a release must be safe even if it arrives before its hold.

### ADR-008 Balances are projections of the journal
- **Context:** Summing all entries for each check is too slow. A free-standing balance can drift from the journal.
- **Alternatives:** Calculate on every read; asynchronous projection only.
- **Decision:** `balance_projections` lives in `ledger_db` and is updated **in the same database transaction** as the entries. It is derived and can be rebuilt, yet always current. Reporting keeps a separate, delayed copy for display.
- **Trade-offs:** The row lock serialises activity per account.
- **Consequences:** Overspending is prevented by a lock and a check constraint on this row. A busy customer account has a throughput ceiling, which is measured. System accounts keep no synchronous row, so they are not a bottleneck.

### ADR-009 Risk informs, and never owns, financial correctness
- **Context:** Models can be wrong, slow or unavailable.
- **Alternatives:** Risk inside the ledger; asynchronous scoring only after posting.
- **Decision:** Risk returns a decision before funds are reserved, with an explicit fallback policy.
- **Trade-offs:** Adds latency; some fallback transfers wait for people.
- **Consequences:** Ledger invariants hold whatever the model returns.

### ADR-010 REST for commands, Kafka for facts
- **Context:** Saga steps need a definite answer; other services only need to know the outcome.
- **Alternatives:** Command and reply topics on Kafka; gRPC.
- **Decision:** Saga steps use REST. Outcomes are published as events.
- **Trade-offs:** The saga needs its participants to be up at that moment, handled by retry. gRPC would be faster but adds tooling; it can replace internal REST later.
- **Consequences:** Money movement continues while Kafka is down.

### ADR-011 Envoy as API gateway
- **Context:** One entry point is needed for TLS, routing, JWT signature checks and coarse limits.
- **Alternatives:** A custom FastAPI gateway; Kong; Traefik alone.
- **Decision:** Envoy with the same configuration in Compose and Kubernetes. In Kubernetes an Ingress resource, served by Traefik, terminates TLS and forwards to Envoy.
- **Trade-offs:** Configuration is verbose. A custom gateway would be a performance and security liability.
- **Consequences:** No business logic in the gateway. Per-user limits are enforced by the services.

### ADR-012 Reconciliation reads published database views
- **Context:** Reconciliation must compare large sets inside one consistent snapshot and must not rely on the code it checks.
- **Alternatives:** Ledger exposes a verification API; rebuild from events.
- **Decision:** Ledger and Transaction publish read-only `recon_v1` views; a dedicated role has `SELECT` on them only.
- **Trade-offs:** The views are a contract that needs versioning. This is the only cross-database read.
- **Consequences:** Checks are independent of ledger application code. Contract tests cover the views.

### ADR-013 Audit store inside the Reporting Service
- **Context:** The brief lists `audit_logs` and an "Audit consumer" without assigning a service.
- **Alternatives:** A ninth service; audit tables in each service only.
- **Decision:** All services send audit events through their outbox. A separate schema and database role in Reporting stores them, append-only, chained by hash.
- **Trade-offs:** Audit shares a deployment with reporting, but not permissions.
- **Consequences:** Audit records arrive slightly late and are never lost, because they share the business transaction's outbox.

### ADR-014 Analytics in PostgreSQL first
- **Context:** The expected volume is millions of rows, not billions.
- **Alternatives:** ClickHouse; Flink or Spark.
- **Decision:** Partitioned fact tables and incremental rollups in `reporting_db`.
- **Trade-offs:** Not suited to very large scans.
- **Consequences:** Fewer parts to run. Move to ClickHouse when a dashboard query exceeds 2 s at p95 on the reference dataset.

### ADR-015 S3-compatible object storage
- **Context:** Statements, datasets, models and backups need object storage locally and in a cloud.
- **Alternatives:** MinIO; local disk; Garage.
- **Decision:** Code uses only the S3 API. SeaweedFS runs locally.
- **Trade-offs:** SeaweedFS is less widely known than MinIO. MinIO's community edition has been cut back and is no longer a safe default.
- **Consequences:** The local store can be swapped by configuration.

### ADR-016 Token strategy
- **Context:** Browser clients need secure sessions, and services need stateless checks.
- **Alternatives:** Server sessions only; long-lived JWT; an external provider such as Keycloak.
- **Decision:** 10-minute EdDSA access tokens held in memory; opaque rotating refresh tokens in an `HttpOnly`, `Secure`, `SameSite=Strict` cookie; a session deny-list in Redis for quick revocation.
- **Trade-offs:** Building identity teaches the subject but carries risk. Interfaces follow OIDC conventions so Keycloak could replace it.
- **Consequences:** If Redis is down, money-moving and staff endpoints check the session with Identity instead; if that also fails, they refuse.

### ADR-017 JSON Schema contracts kept in the repository
- **Context:** Producers and consumers must agree on event structure.
- **Alternatives:** Avro or Protobuf with a schema registry.
- **Decision:** JSON Schema files in `shared/event-schemas`, checked for backward compatibility in CI and validated by producers.
- **Trade-offs:** Larger messages, easier to read and debug.
- **Consequences:** A registry becomes worthwhile if services move to separate repositories.

### ADR-018 One repository with independently built services
- **Context:** One small team, shared contracts, many cross-service changes.
- **Alternatives:** One repository per service.
- **Decision:** Monorepo with a `uv` workspace for Python and `pnpm` for the web apps. Each service has its own image and version.
- **Trade-offs:** CI must detect which services changed.
- **Consequences:** Contract changes and their consumers can be reviewed together, yet must still be backward compatible because services deploy separately.

---

## 13. Risks and known limits

| ID | Risk or limit | Effect | Response |
|---|---|---|---|
| AR-01 | One row lock per account | A single account cannot process unlimited parallel transfers | Measure and publish the ceiling; keep lock time short |
| AR-02 | 500 transfers per second on one machine shared by all components may not be reached | NFR-PERF-01 missed | Measure early in Phase 2, tune, then publish the real number |
| AR-03 | One local PostgreSQL server | One failure stops all services | Backups, restore drill, managed replicated database in a cloud |
| AR-04 | Suspension reaches the ledger by event | In-flight transfers may complete within a few seconds | Documented in UC-10; lag is alerted |
| AR-05 | Custom saga engine | Subtle defects | Crash tests at every step, property-based state tests |
| AR-06 | Eight services raise operating cost | Slower development | Shared service kit, profiles, templates |
| AR-07 | A database owner can bypass triggers | Ledger could be altered | Restricted owner role, reconciliation, audit chain |
| AR-08 | The model learns from synthetic data | Results do not transfer to real fraud | Claims policy in SRS 11.3 |
| AR-09 | Restoring databases to an earlier time | Services can disagree | Restore all to the same time, reconcile, then reopen (RB-06) |
