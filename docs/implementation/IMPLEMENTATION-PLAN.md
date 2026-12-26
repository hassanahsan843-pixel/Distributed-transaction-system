# Implementation Plan

**Project:** Distributed Transaction & Real-Time Processing System (DTPS)
**Version:** 1.0 | **Date:** 2026-12-23 | **Status:** Draft for approval

This plan turns the [SRS](../srs/SRS.md), [C4 Architecture](../architecture/C4-ARCHITECTURE.md) and [Technical Blueprint](TECHNICAL-BLUEPRINT.md) into ordered work. References such as FR-05, INV-3, CC-01 or FS-02 point to those documents.

## Contents

1. [How the plan works](#1-how-the-plan-works)
2. [Phase overview](#2-phase-overview)
3. [Repository structure](#3-repository-structure)
4. [Phases in detail](#4-phases-in-detail)
5. [Coverage by engineering field](#5-coverage-by-engineering-field)
6. [Final demonstration checklist](#6-final-demonstration-checklist)
7. [Definition of done](#7-definition-of-done)
8. [Risks](#8-risks)
9. [Decisions to confirm](#9-decisions-to-confirm)
10. [First tasks](#10-first-tasks)

---

## 1. How the plan works

1. **Exit criteria move the project forward, not dates.** The week numbers come from the 20-week outline in the brief and are only a guide.
2. **Correct first, then distributed, then fast, then polished.** No phase may break an invariant proven earlier.
3. **Every phase ends with something that runs** and can be shown.
4. **Tests are written with the feature.** Phase 8 increases scale and severity; it is not when testing starts.
5. **Scope is cut from the end.** If time runs short, extensions go first, then ML depth, then secondary screens. Ledger, idempotency, concurrency and recovery work is never cut.

### Changes to the order in the brief

| Brief | This plan | Reason |
|---|---|---|
| Docker, CI, observability in weeks 19–20 | Basic versions in Phase 1, completed in Phase 9 | Integration tests need containers, and debugging a distributed system needs traces from the start |
| Kafka first appears in weeks 7–8 | A minimal outbox, relay and inbox in Phase 1; hardening in Phase 3 | Opening an account already needs an event between Account and Ledger. A temporary shortcut would be thrown away |
| Saga in weeks 9–10 | Persisted saga with the success path in Phase 2; compensation, review and approvals in Phase 4 | A transfer already spans services in Phase 2. Rewriting the workflow later would be wasteful |
| Testing in weeks 17–18 | Concurrency and crash tests from Phase 2 | These defects are cheapest to fix while the design is fresh |

---

## 2. Phase overview

```mermaid
flowchart LR
    P0["0<br/>Specification"] --> P1["1<br/>Foundation,<br/>identity, accounts"]
    P1 --> P2["2<br/>Ledger and<br/>transactions"]
    P2 --> P3["3<br/>Event<br/>platform"]
    P3 --> P4["4<br/>Workflow, recovery,<br/>reconciliation"]
    P4 --> P5["5<br/>Web apps"]
    P4 --> P6["6<br/>Simulator,<br/>analytics"]
    P6 --> P7["7<br/>ML risk"]
    P5 --> P8["8<br/>Performance, chaos,<br/>security"]
    P7 --> P8
    P8 --> P9["9<br/>Kubernetes, delivery,<br/>demonstration"]
```

| Phase | Brief's weeks | Main result | Gate |
|---|---|---|---|
| 0 | 1–2 | Approved specifications, contracts, verified toolchain | Documents approved |
| 1 | 3–4 | Users and accounts work; CI and tracing run | **G1** Platform base |
| 2 | 5–6 | Money moves correctly under concurrency | **G2** Financial correctness |
| 3 | 7–8 | Reliable events, notifications, audit | **G3** Reliable messaging |
| 4 | 9–10 | Compensation, review, reversal, reconciliation | **G4** Recoverability |
| 5 | 11–12 | Three web applications | **G5** Usable product |
| 6 | 13–14 | Realistic data, load, analytics | **G6** Realistic workload |
| 7 | 15–16 | Evaluated and served risk model | **G7** Risk intelligence |
| 8 | 17–18 | Published performance, chaos and security evidence | **G8** Proven quality |
| 9 | 19–20 | Kubernetes, delivery pipeline, demonstration | **G9** Release 1.0 |

Critical path: 0 → 1 → 2 → 3 → 4 → 6 → 7 → 8 → 9. Phase 5 can run alongside 6 and 7.

### Progress

| Task | State |
|---|---|
| Phase 0 | Complete on 2026-12-23. All checks pass locally. The GitHub workflow has not run yet, because there is no remote repository. No licence has been chosen |
| Phase 1 | Built on 2026-12-23. Gate G1 is met on the local stack: UC-01, UC-02 and UC-10 through the gateway, every route against its contract and all roles, one trace across Account, Kafka and Ledger, and 32 accounts activated exactly once while relays and consumers were killed 12 times |
| Left open in Phase 1 | The CI workflow has not run on GitHub. Loki and Alertmanager join the `obs` profile with the first dashboards. Verification links are created by the tests until the Notification Service exists (Phase 3) |
| Phase 2 | Built on 2026-12-23. Gate G2 is met on the local stack: concurrency tests 20 times, 10,000 random sequences, and 100 transfers during 8 rounds of kills without a violated invariant. The first run of the kill test was invalid and was repeated in Phase 3, see the correction in the report. [Report](../performance-reports/2026-12-23-first-measurement.md) |
| Left open in Phase 2 | NFR-PERF-01 is kept but not demonstrated: about 15 transfers per second here instead of 500. Transfers skip the risk check until Phase 4. The nightly workflow has not run on GitHub |
| Phase 3 | Built on 2026-12-23. Gate G3 is met on the local stack: duplicated and shuffled events give identical projections, every kind of changed audit record is found, one correlation ID returns the whole history, and no event was lost or counted twice while Kafka and mail were away and consumers were killed. A rebuild from the event log afterwards found no difference |
| Left open in Phase 3 | The daily export of audit chain heads to object storage follows in Phase 4. Until then, somebody who controls the database and rewrites a whole chain with its head is not detected |
| Phase 4 | Built on 2026-12-23. Gate G4 is met on the local stack since 2026-12-24: UC-05 to UC-09 through the gateway, the crash matrix, CC-07 to CC-10, every injected kind of discrepancy, and outages of Kafka, mail, the Risk Service and PostgreSQL. In the timed drill the database server was lost under load: open again after 77 s, 6 s of data lost, and every repeated request was carried out exactly once. [Report](../performance-reports/2026-12-24-recovery.md) |
| Left open in Phase 4 | The risk report (FR-12.2) follows with the analytics in Phase 6. Backups are on the same computer as the data. The storage key of the Reporting Service can overwrite the copies of the audit chain heads, which needs Object Lock in a real deployment |
| Phase 5 | Done, gate G5 met on 2026-12-24. 16 browser journeys pass: UC-01 to UC-07 and UC-09 to UC-11 through the pages (UC-08 has no user, and is covered by the recovery tests), one transfer after a double click, a reload and a lost network, roles, security headers, WCAG 2.2 AA in light and dark, and 320 pixels width. The manual keyboard test covered sign-in, booking, lists and dialogs of the operations app. The work also found and closed a gap in which a service could answer for another one after a restart (`scripts/swap.sh`) |
| Phase 6 | Done. The same seed gives the same files, the analytics equal a direct count at the source, and four times as many transfers pass as in Phase 2 ([report](../performance-reports/2026-12-25-throughput.md)). The hour of mixed load ran with 10,000 people and 20,000 accounts: 41,283 transfers and as many questions, 11 of each per second, nothing refused, half of the transfers completed within 0.04 seconds, every rule held. It took three runs. The first ended after 75 seconds because the load generator had no memory left, and was reported as passed. In the second, most people had spent their money. Such runs fail now |
| Left open in Phase 6 | NFR-PERF-01 is not met on one machine: 30 to 40 transfers per second instead of 500, limited by processor time |
| Phase 7 | Done, gate G7 met on 2026-12-25. Gradient boosting has a PR-AUC of 0.948 on later, unseen transfers, the rules alone 0.457, at 1.6% false positives ([report](../performance-reports/2026-12-25-risk-model.md)). Two machines trained byte for byte the same model. It is served inside the Risk Service on trial, with activation, retirement, reasons for each score, and drift |
| Left open in Phase 7 | The data is invented, so the numbers say nothing about real fraud. A person activates the model, it never does so by itself |
| Phase 8 | Done, gate G8 met on 2026-12-25. [Load of every shape](../performance-reports/2026-12-25-load-shapes.md), faults under load, the security review, alert tests and the drills of the runbooks. The load of three hours passed at the third attempt: 216,000 transfers, none refused, half of them completed within 0.06 seconds, every rule held. The first two attempts failed and showed five faults that no short test had found |
| Left open in Phase 8 | NFR-PERF-01 to 03 ask for 500 transfers per second and are not met on one machine. The limits and their causes are published |
| Phase 9 | Built and [measured](../performance-reports/2026-12-25-kubernetes.md): the charts, both environments, scaling, lost pods and Kafka servers, a release and three rollbacks under load. All demonstration items have passed from a clean checkout, and on 2026-12-26 every test passed once more on one version (`21fd776`). Open: the first run of `main.yml` and `release.yml`, and version 1.0.0 |

---

## 3. Repository structure

The project folder is the repository root.

```text
/
├── apps/
│   ├── customer-dashboard/
│   ├── admin-dashboard/
│   ├── operations-dashboard/
│   └── shared/                 # ui, api-client, auth, money
├── services/
│   ├── identity-service/       # src, tests, migrations, Dockerfile, pyproject.toml
│   ├── account-service/
│   ├── transaction-service/
│   ├── ledger-service/
│   ├── risk-service/
│   ├── reconciliation-service/
│   ├── notification-service/
│   └── reporting-service/
├── shared/
│   ├── dtps-kit/               # technical library, includes Money and IDs
│   ├── event-schemas/
│   ├── api-contracts/
│   └── risk-features/          # used by training and serving
├── tools/
│   ├── simulator/              # data generator, workload, fault tools
│   └── invariant-checker/
├── data/                       # schemas; generated datasets are not committed
├── ml/                         # datasets, preprocessing, training, evaluation, export
├── pipelines/                  # analytics backfill, model training
├── infrastructure/
│   ├── docker/  kubernetes/  terraform/  kafka/  postgres/  envoy/  monitoring/
├── tests/
│   ├── e2e/  concurrency/  load/  chaos/  security/  recovery/  contract/
├── docs/
│   ├── srs/  architecture/  implementation/  adr/  api/  event-schemas/
│   ├── threat-model/  test-strategy/  performance-reports/  runbooks/
├── scripts/
├── .github/workflows/
├── docker-compose.yml
├── pyproject.toml  uv.lock  pnpm-workspace.yaml
└── README.md
```

The brief's `common-models` and `utilities` become one package, `dtps-kit`. Shared business models are avoided on purpose, because they tie services together.

---

## 4. Phases in detail

### Phase 0: Specification and toolchain

**Goal:** agree on what is built, and prove that the chosen tools work together.

| Task | Deliverable |
|---|---|
| 0.1 | SRS, C4 and Blueprint reviewed and approved; decisions in section 9 confirmed |
| 0.2 | Git repository, licence, `README`, `.gitignore`, `.editorconfig`, contribution rules |
| 0.3 | ADRs copied to `docs/adr/`, one file each |
| 0.4 | OpenAPI files and event JSON Schemas for Phases 1 and 2 |
| 0.5 | Toolchain check: every image and library of Blueprint section 1 installed together; versions and digests pinned |
| 0.6 | Threat model and test strategy as separate living documents, taken from SRS section 9 and Blueprint section 12 |

**Exit criteria:** documents approved; contracts pass validation; the toolchain check runs in CI.

### Phase 1: Foundation, identity and accounts

**Goal:** a service template that is right once, and two services built on it. **Requirements:** FR-01, FR-02, part of FR-07.

| Task | Deliverable |
|---|---|
| 1.1 | `dtps-kit`: settings, logging, errors, tracing, authentication guard, health, HTTP client, `Money`, IDs |
| 1.2 | Compose `core` and `obs` profiles; PostgreSQL bootstrap with databases and roles; Kafka topics as code |
| 1.3 | Outbox writer and relay, inbox, consumer loop (basic form) |
| 1.4 | Identity Service: registration, verification, login, refresh rotation, sessions, password reset, roles, service tokens, JWKS |
| 1.5 | Account Service: creation, status, history, limits with maker-checker, lookup |
| 1.6 | Ledger Service start: ledger accounts and zero balances opened by event |
| 1.7 | Envoy gateway: routes, JWT check, limits, internal routes blocked |
| 1.8 | `pr.yml`: lint, types, import rules, tests, scans, image build |
| 1.9 | Permission matrix test generated from the route list |

**Exit criteria (G1)**
- UC-01, UC-02 and UC-10 pass end to end through the gateway.
- Every route has a permission, and the role and ownership tests pass.
- One trace shows account creation across Account, Kafka and Ledger.
- Killing the relay or consumer during account opening still ends in an `ACTIVE` account.
- `docker compose --profile core up` works on a clean checkout.

### Phase 2: Ledger and transaction engine

**Goal:** money moves exactly once and is never created or lost. **Requirements:** FR-03, FR-04, FR-05, FR-06. This phase matters most.

| Task | Deliverable |
|---|---|
| 2.1 | Ledger schema with all constraints and triggers; tests that attack it with direct SQL |
| 2.2 | Hold: place, release, release before place, expire |
| 2.3 | Posting engine with ordered locks and replay |
| 2.4 | Balance and entry queries |
| 2.5 | Idempotent acceptance and fingerprint |
| 2.6 | State machine, status history |
| 2.7 | Saga engine: persisted steps, leases, resume, success path and refusals |
| 2.8 | Daily limits; deposits for funding |
| 2.9 | `invariant-checker` with INV-1 to INV-9 |
| 2.10 | Property-based model test; CC-01 to CC-06, CC-11, CC-12 |
| 2.11 | First benchmark: ledger alone, then the full transfer path |

**Exit criteria (G2)**
- AC-01 to AC-06 pass.
- The crash matrix passes for the saga success path, including FS-01 and FS-02.
- Concurrency tests pass 20 times in a row.
- First measured throughput is published, together with a decision about NFR-PERF-01: keep, tune, or restate the target.

**Stop rule:** Phase 3 does not start while any invariant failure is unexplained.

### Phase 3: Event platform

**Goal:** events are never lost, and repeats are harmless. **Requirements:** FR-07, FR-10, FR-13.

| Task | Deliverable |
|---|---|
| 3.1 | Relay hardening: leadership, batching, parked events, metrics |
| 3.2 | Retry topics, DLQ, replay with audit |
| 3.3 | Schema compatibility check in CI; contract tests for each consumer |
| 3.4 | Notification Service: templates, preferences, retries, Mailpit |
| 3.5 | Reporting Service: transaction and balance projections |
| 3.6 | Audit module with hash chain, verification command and search |
| 3.7 | Tools to duplicate and reorder events |
| 3.8 | Projection rebuild procedure |

**Exit criteria (G3)**
- AC-07 and AC-08 pass; FS-03, FS-04, FS-06 and FS-08 pass.
- Delivering every event twice and in shuffled order gives identical projections.
- An altered audit record is detected.
- One correlation ID returns the full history of a transaction.

### Phase 4: Workflow, recovery and reconciliation

**Goal:** every transaction reaches a definite, explainable end. **Requirements:** FR-04.6, FR-04.7, FR-08 (rules), FR-09, FR-12 (statements), FR-14.

| Task | Deliverable |
|---|---|
| 4.1 | Compensation, expiry and cancellation |
| 4.2 | Risk Service with rules, features, review queue; no ML yet |
| 4.3 | Fallback policy and circuit breaker |
| 4.4 | Manual review path with holds |
| 4.5 | Maker-checker; reversals, adjustments, large deposits |
| 4.6 | Reconciliation Service with checks R1 to R10 |
| 4.7 | Discrepancy injection tests, each type |
| 4.8 | Statements and trial balance |
| 4.9 | Backups, restore job, runbook RB-06 |
| 4.10 | Full crash matrix; CC-07 to CC-10 |

**Exit criteria (G4)**
- AC-09, AC-11 and AC-15 pass in Compose (Kubernetes parts of FS-09 follow in Phase 9).
- Reconciliation reports nothing during live load, and everything that was injected.
- A restore drill meets NFR-REC-01.
- UC-05 to UC-09 pass end to end.

### Phase 5: Web applications

**Goal:** complete interfaces for every role. **Requirements:** FR-11, FR-18.

| Task | Deliverable |
|---|---|
| 5.1 | Design system: colours, type, spacing, components, all states; light and dark |
| 5.2 | Generated API client, authentication, money and date handling |
| 5.3 | Customer app, with idempotent send-money flow |
| 5.4 | Admin app: users, accounts, limits, approvals, audit |
| 5.5 | Operations app: Finance, Risk, Monitoring sections |
| 5.6 | Playwright journeys, accessibility checks, security headers |

**Exit criteria (G5)**
- UC-01 to UC-11 can be completed through the interface.
- Double click, page reload and network loss during sending create one transfer.
- WCAG 2.2 AA automated checks pass, plus a manual keyboard test.
- Each role sees only its own views, and direct API calls are refused too.

### Phase 6: Synthetic data, workload and analytics

**Goal:** realistic data and measurable activity. **Requirements:** FR-12, FR-15, FR-16.

| Task | Deliverable |
|---|---|
| 6.1 | Generator with profiles, fraud scenarios, seed and manifest |
| 6.2 | Offline dataset with a description of its distributions and limits |
| 6.3 | Live seeding through the API: 10,000 users, 20,000 accounts |
| 6.4 | k6 profiles, including retry storm and hot account |
| 6.5 | Rollups, analytics API, data-quality checks, backfill |
| 6.6 | Financial and operational reports; Grafana dashboards |

**Exit criteria (G6)**
- The same seed gives identical file hashes.
- After full seeding and one hour of mixed load, all invariants and reconciliation pass.
- Aggregates equal a direct count, also after replay.

### Phase 7: ML risk engine

**Goal:** an honestly evaluated model, safely served. **Requirements:** FR-08.3, FR-17.

| Task | Deliverable |
|---|---|
| 7.1 | `risk-features` package; equality test between training and serving |
| 7.2 | Split, leakage tests, rules-only baseline |
| 7.3 | Logistic regression, tree, random forest, gradient boosting |
| 7.4 | NumPy network: forward, loss, backpropagation, gradient check, PyTorch comparison |
| 7.5 | Evaluation report, calibration, thresholds, gate |
| 7.6 | MLflow registry, ONNX export, shadow mode, activation, rollback |
| 7.7 | Explanations and drift monitoring in the Risk section |

**Exit criteria (G7)**
- AC-12 and AC-13 pass; training is reproducible.
- The gate decides promotion. "Rules stay in charge" is an acceptable, reported result.
- Stopping the model leaves transfers working with rules only.

### Phase 8: Performance, chaos and security

**Goal:** evidence. **Requirements:** all NFRs.

| Task | Deliverable |
|---|---|
| 8.1 | Load, stress, spike, soak, retry-storm and hot-account reports |
| 8.2 | Tuning, with before and after measurements |
| 8.3 | Chaos experiments under load, FS-01 to FS-08 and FS-10 |
| 8.4 | Security review: permission matrix, ZAP, dependencies, secrets, manual tests of T-01 to T-15 |
| 8.5 | Alert tests: each fault raises the right alert |
| 8.6 | All runbooks written, and each one carried out once |

**Exit criteria (G8)**
- AC-14 and AC-16 pass; NFR-PERF targets are met, or measured limits and their causes are published.
- No invariant violation in any run; no unresolved critical or high finding.

### Phase 9: Kubernetes, delivery and demonstration

**Goal:** a release that anyone can deploy and check. **Requirements:** NFR-PORT-01, AC-17 to AC-19.

| Task | Deliverable |
|---|---|
| 9.1 | Helm charts: probes, resources, HPA, disruption budgets, network policies, service accounts |
| 9.2 | kind environments: staging and production-like; three-broker Kafka profile |
| 9.3 | `main.yml`, `release.yml`, `nightly.yml`; signing; approval |
| 9.4 | Rolling update under load, scaling test, failed release and rollback |
| 9.5 | FS-09 and broker failure in Kubernetes |
| 9.6 | README with evidence links, demonstration script, recorded demonstration |
| 9.7 | Extension: Terraform modules, only if a cloud account and budget are approved |

**Exit criteria (G9)**
- All 19 demonstration items pass from a clean checkout by following the README.
- Every claim links to evidence (AC-19). Version 1.0.0 is tagged.

---

## 5. Coverage by engineering field

Each cell shows what that field delivers in that phase.

| Field | P1 | P2 | P3 | P4 | P5–P6 | P7 | P8 | P9 |
|---|---|---|---|---|---|---|---|---|
| **Backend** | Kit, Identity, Account | Ledger, Transaction, saga | Notification, Reporting | Risk rules, Reconciliation | Analytics API | Scoring | Tuning | – |
| **Database** | Roles, migrations | Constraints, locks | Projections | Views, backup | Rollups | – | Query tuning | Migration jobs |
| **Distributed systems** | Basic events | Idempotent commands | Retry, DLQ, replay | Compensation, fallback | Late events | – | Chaos | Broker failure |
| **Frontend** | – | – | – | – | Three apps | Risk views | Performance check | Static delivery |
| **Data engineering** | – | – | Schemas | – | Generator, analytics | Feature pipeline | – | – |
| **Machine learning** | – | – | – | Features for rules | Labelled dataset | Models, network, registry | Latency | Rollback demo |
| **Security** | Authentication, RBAC, scans | Database privileges | Topic permissions | Maker-checker | Browser protection | Model integrity | Full review | Network policy, signing |
| **Testing** | Unit, integration, permissions | Concurrency, property, crash | Contract, duplicates | Recovery, injection | E2E, accessibility | Gradients, leakage | Load, soak, chaos | Smoke, rollback |
| **DevOps** | Compose, CI | Benchmark job | Schema check | Backup job | Web build | Training job | Nightly tests | Helm, kind, release |
| **Observability** | Logs, traces, base metrics | Ledger and saga metrics | Lag, outbox | Reconciliation alerts | Dashboards | Drift | Alert tests, SLO | Cluster metrics |
| **Documentation** | Setup guide | Ledger guide | Event catalogue | Runbooks RB-01, 02, 06 | User guide | Model report | Reports, all runbooks | README, demo |

---

## 6. Final demonstration checklist

| # | Brief's item | Shown by | Ready after |
|---|---|---|---|
| 1 | Create users and accounts | Customer app | 1 (API), 5 (UI) |
| 2 | Successful internal transfer | UC-03 | 2 |
| 3 | Double-entry posting | Journal view with both sides | 2, 5 |
| 4 | Duplicate requests | CC-03, live | 2 |
| 5 | Concurrent transfers | CC-01 and CC-02, live | 2 |
| 6 | Kafka events | Topic view, notification arrives | 3 |
| 7 | Stop a consumer, recover | FS-04 | 3 |
| 8 | Outbox and Inbox | Kill the relay after commit; duplicate an event | 3 |
| 9 | Saga compensation | Analyst rejects a review; hold is released | 4 |
| 10 | Reconciliation discrepancy | Injected in a throwaway database | 4 |
| 11 | Synthetic workloads | Simulator run | 6 |
| 12 | Fraud detection and evaluation | Risk section, model report | 7 |
| 13 | Forward and backpropagation | Worked example, gradient check, loss curves | 7 |
| 14 | Load tests | k6 report and live dashboard | 8 |
| 15 | Terminate a service | FS-01 under load, invariants pass | 4, 8 |
| 16 | Distributed traces | Tempo trace from gateway to notification | 3 |
| 17 | Grafana metrics | Overview and SLO dashboards | 6, 8 |
| 18 | Kubernetes scaling | HPA under load | 9 |
| 19 | CI/CD and rollback | Deliberately broken release | 9 |

---

## 7. Definition of done

A feature is done when:

1. Its acceptance criteria are automated and pass.
2. Failure paths are tested: timeout, repeat, concurrent use, crash where relevant.
3. The invariant checker passes afterwards.
4. API or event contracts are updated and compatible.
5. Permission and ownership tests cover it.
6. It has logs, metrics and traces, and an alert if it can fail silently.
7. Migrations are backward compatible.
8. Documents changed with the code; a new decision has an ADR.
9. All CI checks pass, and the change was reviewed.

---

## 8. Risks

| ID | Risk | L | I | Response |
|---|---|---|---|---|
| R-01 | The scope is very large | H | H | Gates, fixed cut order, release usable after Phase 4 |
| R-02 | 500 transfers per second not reached on one computer | M | M | Measure in Phase 2; Blueprint 16.2; publish the real value |
| R-03 | Memory limit with all components running | M | M | Profiles, container limits, slim images; cloud runner if needed |
| R-04 | Hidden concurrency defect | M | H | Database constraints, property tests, crash matrix, repeated runs |
| R-05 | Custom identity and saga code | M | H | Small scope, standard algorithms, extra review, replaceable design |
| R-06 | Library not ready for the chosen Python version | M | L | Verified in Phase 0; move one version down |
| R-07 | Synthetic data makes the model look too good | H | M | Subtle scenarios, unseen accounts, claims policy |
| R-08 | Flaky distributed tests | H | M | Wait for conditions rather than sleep, isolated data, fix policy |
| R-09 | Documents and code drift apart | M | M | Contracts tested in CI, definition of done |
| R-10 | Other Docker projects and kind clusters on the same machine use memory and ports | H | M | Stop them before `full`, Kubernetes and load-test runs; make all host ports configurable; record what was running in every benchmark |
| R-11 | Cloud cost | L | M | Cloud is optional; estimate and approval before any resource |

---

## 9. Decisions to confirm

These defaults are written into the documents. Changing them now is cheap; after Phase 2 it is not.

| # | Decision | Default chosen | Alternative |
|---|---|---|---|
| 1 | Transfers | Asynchronous: `202`, then status updates | Wait for completion; simpler client, weaker under failure |
| 2 | Currency | USD only, schema ready for more | Another base currency, such as PKR |
| 3 | Reversals | Two finance operators, full amount, 30 days | Customer-initiated refund request |
| 4 | Review | Funds held up to 24 hours | No hold; money could be spent meanwhile |
| 5 | Risk outage | Small transfers to known recipients continue, others wait | Hold everything |
| 6 | Web apps | Three applications, five role views | One application with role-based menus |
| 7 | Deployment | Local: Compose and kind | Cloud from the start, at a cost |

---

## 10. First tasks

After approval, in this order:

1. Initialise Git, add the repository skeleton and the baseline CI workflow.
2. Run the toolchain check and pin versions (0.5).
3. Write OpenAPI and event schemas for Identity, Account and Ledger (0.4).
4. Build `dtps-kit` with `Money`, IDs, settings, logging and errors, test first (1.1).
5. Bring up the Compose `core` profile with separate database roles (1.2).
