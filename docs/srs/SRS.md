# Software Requirements Specification (SRS)

**Project:** Distributed Transaction & Real-Time Processing System (DTPS)
**Document:** 01 of 03 | **Version:** 1.0 | **Date:** 2026-12-23 | **Status:** Draft for approval

| Related document | Path |
|---|---|
| C4 Architecture | [C4-ARCHITECTURE.md](../architecture/C4-ARCHITECTURE.md) |
| Technical Blueprint | [TECHNICAL-BLUEPRINT.md](../implementation/TECHNICAL-BLUEPRINT.md) |
| Implementation Plan | [IMPLEMENTATION-PLAN.md](../implementation/IMPLEMENTATION-PLAN.md) |

**How to read this document.** "Must" is mandatory, "should" is expected unless a recorded reason exists, "may" is optional. Every requirement has a stable ID; tests, code reviews and the final demonstration refer to those IDs. If the documents disagree, the SRS decides *what* the system does and the Blueprint decides *how*.

## Contents

1. [Introduction](#1-introduction)
2. [Users, roles and permissions](#2-users-roles-and-permissions)
3. [Business rules](#3-business-rules)
4. [Transaction lifecycle](#4-transaction-lifecycle)
5. [Functional requirements](#5-functional-requirements)
6. [Non-functional requirements](#6-non-functional-requirements)
7. [Use cases](#7-use-cases)
8. [Failure behaviour requirements](#8-failure-behaviour-requirements)
9. [Security requirements and threat model](#9-security-requirements-and-threat-model)
10. [Constraints and assumptions](#10-constraints-and-assumptions)
11. [Scope boundaries](#11-scope-boundaries)
12. [Acceptance criteria](#12-acceptance-criteria)
13. [Traceability](#13-traceability)

---

## 1. Introduction

### 1.1 Purpose

DTPS is a distributed platform that moves money between accounts held on the platform. It accepts transfer requests, checks them, records them in a double-entry ledger, tells other services what happened, detects suspicious activity, survives component failures, and exposes its internal state to operators in near real time.

### 1.2 Problem statement

Transaction systems built from several communicating services are prone to duplicate payments, inconsistent balances, delayed processing, data corruption, and partial failures that leave money in an unclear state. DTPS must keep financial records correct while using asynchronous processing, tolerating failures and scaling out.

### 1.3 Business objectives

| ID | Objective | Measured by |
|---|---|---|
| OBJ-1 | Financial correctness under concurrency, retries and failures | AC-01 to AC-06 |
| OBJ-2 | Reliable communication between independent services | AC-07 to AC-10 |
| OBJ-3 | Detect and explain inconsistencies and suspicious behaviour | AC-11 to AC-13 |
| OBJ-4 | Observable, repeatable operation and deployment | AC-14 to AC-18 |
| OBJ-5 | Every published claim backed by reproducible evidence | AC-19, section 11.3 |

### 1.4 Scope summary

In scope: identity, accounts, internal transfers, simulated deposits, double-entry ledger, risk scoring, reconciliation, notifications, reporting, audit, three web applications, synthetic data and workload simulation, ML training and serving, observability, containerised deployment. Out of scope: real money, real bank connections, regulatory compliance certification. Section 11 has the full boundary.

### 1.5 Intended users

Customers, administrators, finance operators, risk analysts, auditors, monitoring operators and internal system services (section 2). The document's readers are developers, testers, reviewers and evaluators.

### 1.6 Definitions

| Term | Meaning |
|---|---|
| Account | A customer-facing financial account owned by a user |
| Ledger account | The accounting record behind an account, or an internal system account such as cash clearing |
| Journal | One balanced financial posting: a header plus two or more entries |
| Journal entry | One debit or credit line in a journal |
| Posted balance | Sum of posted entries, signed by the ledger account's normal side |
| Held balance | Sum of active holds |
| Available balance | Posted balance minus held balance |
| Hold (reservation) | Amount set aside for a transaction that has not posted yet |
| Idempotency key | Client-generated value that identifies one intended operation |
| Outbox / Inbox | Tables that make event publishing and event consumption safe to retry |
| Saga | A persisted multi-step workflow across services, with compensations |
| Compensation | A new business operation that undoes the effect of an earlier step |
| Pivot step | The saga step after which the workflow can only go forward. Here: ledger posting |
| Projection | Data derived from an authoritative source that can be rebuilt from it |
| DLQ | Dead-letter queue: where events go when they cannot be processed |
| Maker-checker | One person requests a sensitive action, a different person approves it |

---

## 2. Users, roles and permissions

### 2.1 Actors

| Actor | Role code | Responsibilities |
|---|---|---|
| Customer | `CUSTOMER` | Open accounts, transfer funds, view own balances, history, statements and notifications |
| Administrator | `ADMIN` | Manage users, roles, accounts, limits and system configuration |
| Finance operator | `FINANCE` | Inspect the ledger, run reconciliation, request and approve reversals, deposits and adjustments |
| Risk analyst | `RISK` | Work the review queue, view scores and model performance |
| Auditor | `AUDITOR` | Read-only access to audit records, transactions and ledger entries |
| Monitoring operator | `OPERATOR` | View service health, metrics, event lag and DLQs; replay DLQ events |
| System service | `SERVICE` | Internal calls, event processing, scheduled jobs. Never a human login |

### 2.2 Permission matrix

`own` = only the caller's own resources. `all` = every resource. `–` = denied. Default is deny.

| Action | CUSTOMER | ADMIN | FINANCE | RISK | AUDITOR | OPERATOR |
|---|---|---|---|---|---|---|
| Register, manage own profile | own | own | own | own | own | own |
| Create account | own | all | – | – | – | – |
| View account and balance | own | all | all | all | all | – |
| Suspend / reactivate account | – | all | – | – | – | – |
| Close account | own | all | – | – | – | – |
| Change transfer limits | – | request / approve | – | – | – | – |
| Create transfer | own source | – | – | – | – | – |
| View transactions | own | all | all | all | all | – |
| Cancel transaction | own | all | – | – | – | – |
| Create simulated deposit | – | – | request / approve | – | – | – |
| Request reversal or adjustment | – | – | request / approve | – | – | – |
| View ledger entries | own statement only | – | all | – | all | – |
| Run reconciliation, manage discrepancies | – | – | all | – | read | – |
| Decide risk reviews | – | – | – | all | – | – |
| View model performance | – | – | – | all | read | – |
| View audit log | – | all | – | – | all | – |
| Manage users and roles | – | all | – | – | – | – |
| View analytics | – | all | all | – | – | all |
| View system health, replay DLQ | – | health only | – | – | – | all |

### 2.3 Mandatory restrictions

1. No role, including `ADMIN`, may set or edit a balance. Balances change only through ledger postings and holds.
2. No role may edit or delete a journal, journal entry or audit record.
3. The maker and checker of a request must be different users, even if one user holds both permissions.
4. A user must not change their own role, limits or account status.
5. Staff roles must not initiate customer transfers.
6. Reading another customer's resource returns `404`, so its existence is not disclosed.

---

## 3. Business rules

| ID | Rule |
|---|---|
| BR-01 | A customer account cannot spend or reserve more than its available balance. Available balance is never negative. |
| BR-02 | Every journal has at least two entries and total debits equal total credits, in one currency. |
| BR-03 | A transaction can be posted to the ledger at most once. |
| BR-04 | A reversal is a new transaction with its own journal, linked to the original. The original journal is unchanged. |
| BR-05 | An account that is not `ACTIVE` cannot initiate a transfer. |
| BR-06 | Money uses fixed-precision decimals everywhere, and decimal strings in JSON. Floating point is prohibited. |
| BR-07 | Posted journals and entries cannot be updated or deleted. |
| BR-08 | Source and destination accounts must differ. |
| BR-09 | Source, destination and transaction currency must be the same. |
| BR-10 | Amounts are greater than zero and have no more decimal places than the currency allows (USD: 2). Excess precision is rejected, never rounded. |
| BR-11 | A transfer must be within the account's per-transfer limit (default 10,000.00 USD) and daily outgoing limit (default 25,000.00 USD, UTC calendar day). The daily limit must hold under concurrency. Transactions that end `REJECTED`, `FAILED`, `CANCELLED` or `EXPIRED` give the amount back. Reversals do not. |
| BR-12 | Transaction status changes only along the transitions in section 4.3. |
| BR-13 | A completed `TRANSFER`, `DEPOSIT` or `ADJUSTMENT` can be reversed in full, once, within 30 days, by maker-checker. If the account to be debited lacks available funds, the reversal is rejected and the original stays `COMPLETED`. A `REVERSAL` cannot itself be reversed. |
| BR-14 | Reversals, adjustments, deposits above 10,000.00 USD, and limit increases above the default need maker-checker approval. Requests expire after 72 hours. |
| BR-15 | Only the owner of the source account may initiate a transfer from it. |
| BR-16 | A `SUSPENDED` account receives no new customer transfers. Approved reversals and adjustments may still credit or debit it. |
| BR-17 | Only designated system ledger accounts may carry a balance on the opposite side of their normal side. |
| BR-18 | Once a ledger posting has been attempted, only the ledger's definite answer decides the outcome. A timeout is never treated as failure. |
| BR-19 | If risk assessment is unavailable, the fallback policy in FR-08.6 applies. A timeout is never an implicit approval. |
| BR-20 | An account can be closed only when posted and held balances are both zero. Closure is final. |
| BR-21 | Reconciliation reports discrepancies and never changes financial records. |
| BR-22 | Customers cannot create money. Funds enter only by deposits made by finance operators or the simulated payment provider's service identity. |
| BR-23 | An idempotency key belongs to one user and one operation permanently. It is never reused for a different payload, even after the cached response has been purged. |

---

## 4. Transaction lifecycle

### 4.1 Stages

| # | Stage | What happens | Status |
|---|---|---|---|
| 1 | Initiated | Request authenticated, format checked, idempotency key claimed, transaction and workflow stored. Client gets `202 Accepted` | `PENDING` |
| 2 | Validated | Ownership, account status, currency and limits checked | `VALIDATING` |
| 3 | Risk checked | Rules and model evaluate the transfer: approve, review or reject | `RISK_CHECK` |
| 3a | Manual review | Funds are reserved, then an analyst decides within 24 hours | `UNDER_REVIEW` |
| 4 | Funds reserved | Available balance reduced by an atomic hold in the ledger | `PROCESSING` |
| 5 | Posted | Balanced journal written and hold captured in one ledger database transaction | `POSTED` |
| 6 | Event published | Event stored with the state change (Outbox), then delivered to Kafka | `POSTED` |
| 7 | Completed | Workflow finalised. Notifications and reports follow asynchronously and never block this | `COMPLETED` |

### 4.2 Status meanings

| Status | Terminal | Meaning |
|---|---|---|
| `PENDING` | No | Accepted, not started |
| `VALIDATING` | No | Business checks running |
| `RISK_CHECK` | No | Awaiting risk decision |
| `UNDER_REVIEW` | No | Funds reserved, awaiting an analyst |
| `PROCESSING` | No | Reserving or posting |
| `POSTED` | No | Ledger has recorded it; money has moved |
| `COMPLETED` | Yes* | Finished successfully. *May change only to `REVERSED` |
| `REVERSED` | Yes | A linked reversal has completed |
| `REJECTED` | Yes | A business rule or risk decision refused it |
| `FAILED` | Yes | It could not be completed for a technical reason; no money moved |
| `CANCELLED` | Yes | Cancelled by the customer or an administrator before processing |
| `EXPIRED` | Yes | Not started, or not reviewed, in time |

`UNDER_REVIEW` is an addition to the original project brief. The brief requires human review of uncertain cases but had no state for a transaction that is waiting for one.

### 4.3 Allowed transitions

| From | To |
|---|---|
| `PENDING` | `VALIDATING`, `CANCELLED`, `EXPIRED` |
| `VALIDATING` | `RISK_CHECK`, `REJECTED`, `FAILED` |
| `RISK_CHECK` | `PROCESSING`, `UNDER_REVIEW`, `REJECTED`, `FAILED` |
| `UNDER_REVIEW` | `PROCESSING`, `REJECTED`, `CANCELLED`, `EXPIRED` |
| `PROCESSING` | `POSTED`, `REJECTED`, `FAILED` |
| `POSTED` | `COMPLETED` |
| `COMPLETED` | `REVERSED` |
| `REVERSED`, `REJECTED`, `FAILED`, `CANCELLED`, `EXPIRED` | none |

Every other transition must be refused by both the application and the database.

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> VALIDATING
    PENDING --> CANCELLED
    PENDING --> EXPIRED
    VALIDATING --> RISK_CHECK
    VALIDATING --> REJECTED
    VALIDATING --> FAILED
    RISK_CHECK --> PROCESSING
    RISK_CHECK --> UNDER_REVIEW
    RISK_CHECK --> REJECTED
    RISK_CHECK --> FAILED
    UNDER_REVIEW --> PROCESSING
    UNDER_REVIEW --> REJECTED
    UNDER_REVIEW --> CANCELLED
    UNDER_REVIEW --> EXPIRED
    PROCESSING --> POSTED
    PROCESSING --> REJECTED
    PROCESSING --> FAILED
    POSTED --> COMPLETED
    COMPLETED --> REVERSED
```

### 4.4 Transaction types

| Type | Initiated by | Debit | Credit |
|---|---|---|---|
| `TRANSFER` | Customer | Source customer account | Destination customer account |
| `DEPOSIT` | Finance operator or payment simulator | System cash clearing | Customer account |
| `REVERSAL` | Finance operator, approved | Mirror of the original | Mirror of the original |
| `ADJUSTMENT` | Finance operator, approved | As approved | As approved |

Customer balances are liabilities of the platform, so a **debit reduces** a customer balance and a **credit increases** it. Cash clearing is an asset, where a debit increases the balance.

`DEPOSIT`, `REVERSAL` and `ADJUSTMENT` follow the same lifecycle. They skip customer limits and risk scoring, and the workflow records that it skipped them. No hold is placed on a system account.

### 4.5 Reason codes

| Status | Reason codes |
|---|---|
| `REJECTED` | `INSUFFICIENT_FUNDS`, `ACCOUNT_NOT_ACTIVE`, `DESTINATION_UNAVAILABLE`, `CURRENCY_MISMATCH`, `LIMIT_EXCEEDED`, `RISK_REJECTED`, `REVIEW_REJECTED` |
| `FAILED` | `DEPENDENCY_UNAVAILABLE`, `HOLD_EXPIRED`, `LEDGER_REJECTED` |
| `EXPIRED` | `NOT_STARTED_IN_TIME`, `REVIEW_TIMEOUT` |
| `CANCELLED` | `CANCELLED_BY_CUSTOMER`, `CANCELLED_BY_ADMIN` |

---

## 5. Functional requirements

Priority: **P0** the platform is not valid without it, **P1** core release, **P2** advanced extension.

### FR-01 Identity (P0)

**Description.** Register and authenticate users, manage sessions, enforce roles.

| Sub-ID | Requirement |
|---|---|
| FR-01.1 | Register with email, full name and password. Email is unique, case-insensitive. |
| FR-01.2 | Verify the email address with a single-use, time-limited token before accounts can be opened. |
| FR-01.3 | Log in and receive a short-lived access token and a rotating refresh token. |
| FR-01.4 | Renew tokens. Reuse of an already rotated refresh token revokes the whole session. |
| FR-01.5 | Log out of one session or all sessions. |
| FR-01.6 | Reset a password with a single-use token that expires in 30 minutes. A reset revokes all sessions. |
| FR-01.7 | Enforce the permission matrix in section 2.2 in every service, not only at the gateway. |
| FR-01.8 | Suspend and reactivate users. Suspension revokes sessions. |
| FR-01.9 | Record all authentication events in the audit trail. |
| FR-01.10 (P2) | Multi-factor authentication with TOTP. |

- **Input:** credentials, tokens, profile data.
- **Processing rules:** passwords are 12 to 128 characters and checked against a list of common passwords; stored with Argon2id.
- **Output:** user profile, token pair.
- **Errors:** invalid credentials (same message for unknown email and wrong password), unverified email, suspended user, too many attempts. Registration with an existing email returns the same response as a new one and informs the owner by email.
- **Acceptance:** (1) a wrong password and an unknown email are indistinguishable by response; (2) a reused refresh token ends the session; (3) a suspended user cannot obtain or renew a token, and existing access stops on money-moving and staff endpoints immediately and elsewhere within 10 minutes; (4) no endpoint is reachable without its required permission.

### FR-02 Accounts (P0)

**Description.** Create and manage financial accounts.

| Sub-ID | Requirement |
|---|---|
| FR-02.1 | A verified customer may open up to 10 accounts of type `CHECKING`, `SAVINGS` or `BUSINESS`. |
| FR-02.2 | A new account is `PENDING_ACTIVATION` until its ledger account exists, then `ACTIVE`. |
| FR-02.3 | Status transitions: `PENDING_ACTIVATION`→`ACTIVE`; `ACTIVE`↔`SUSPENDED`; `ACTIVE`→`CLOSED`. |
| FR-02.4 | Administrators suspend and reactivate accounts, with a mandatory reason. |
| FR-02.5 | Each account has per-transfer and daily limits. |
| FR-02.6 | Status and limit history is kept and viewable. |
| FR-02.7 | A customer can look up a recipient by account number and sees only a masked name and account ID. |

- **Input:** owner, type, currency, status change, limit change.
- **Processing rules:** BR-14, BR-16, BR-20.
- **Output:** account record with status, limits and number.
- **Errors:** unverified owner, unsupported currency, too many accounts, non-zero balance on closure, invalid status transition.
- **Acceptance:** (1) a new account becomes `ACTIVE` with a zero balance without manual steps; (2) an account with any posted or held balance cannot be closed, including when a credit arrives at the same moment; (3) lookup is rate limited and never returns balance or full name.

### FR-03 Balances (P0)

**Description.** Show posted, held and available balances.

| Sub-ID | Requirement |
|---|---|
| FR-03.1 | Return posted, held and available balance plus an `as_of` timestamp and version. |
| FR-03.2 | The balance endpoint reads the authoritative ledger, not a delayed copy. |
| FR-03.3 | Balance history over time is served from reporting and labelled with its freshness. |

- **Input:** account ID. **Processing rules:** available = posted − held. **Output:** decimal strings and currency.
- **Errors:** not found or not owned (`404`); ledger unavailable (`503`, never a guessed value).
- **Acceptance:** (1) after a client sees a transfer as `POSTED`, the next balance read includes it; (2) during review, available is reduced and posted is unchanged.

### FR-04 Transactions (P0)

**Description.** Transfer funds between accounts and manage the transaction lifecycle.

| Sub-ID | Requirement |
|---|---|
| FR-04.1 | Accept a transfer with source, destination, amount, currency and optional description (max 140 characters). |
| FR-04.2 | Return `202 Accepted` with the transaction ID once durably stored. |
| FR-04.3 | Process it through the lifecycle in section 4 and enforce all business rules. |
| FR-04.4 | Let clients read status, reason code and status history. |
| FR-04.5 | List and filter transactions by account, status, type, date and amount with cursor pagination. |
| FR-04.6 | Allow cancellation only in `PENDING` or `UNDER_REVIEW`. |
| FR-04.7 | Support full reversal under BR-13 and BR-14. |
| FR-04.8 | Support simulated deposits under BR-22. |

- **Input:** transfer request and `Idempotency-Key` header.
- **Processing rules:** BR-01 to BR-19.
- **Output:** transaction resource.
- **Errors:** synchronous: malformed request, missing key, unknown or unowned source, source equal to destination, rate limited. Asynchronous: the reason codes in section 4.5.
- **Acceptance:** (1) a valid transfer reduces the source and increases the destination by exactly the amount; (2) insufficient funds produces `REJECTED` and no journal; (3) an illegal transition is refused by application and database; (4) cancel racing with the start of processing yields exactly one winner; (5) two reversal attempts on one transaction yield at most one reversal journal.

### FR-05 Ledger (P0)

**Description.** Record every financial movement in an immutable double-entry journal.

| Sub-ID | Requirement |
|---|---|
| FR-05.1 | Write each posting as one journal with balanced entries in one database transaction. |
| FR-05.2 | The database itself must refuse an unbalanced, single-entry or mixed-currency journal. |
| FR-05.3 | The database itself must refuse updates and deletes of journals and entries. |
| FR-05.4 | Update balances in the same database transaction as the entries. |
| FR-05.5 | Place, capture, release and expire holds. |
| FR-05.6 | Every journal references its transaction, type and correlation ID. |
| FR-05.7 | Produce account statements with opening balance, entries, running balance and closing balance. |
| FR-05.8 | Rebuild any balance from entries alone. |

- **Input:** hold and posting commands from authorised services only.
- **Processing rules:** BR-01, BR-02, BR-03, BR-04, BR-06, BR-07, BR-17.
- **Output:** journal ID and resulting balances.
- **Errors:** insufficient funds, account not open for posting, hold missing or inactive, duplicate command (returns the original result), command conflicting with an earlier one.
- **Acceptance:** (1) direct SQL attempts to commit an unbalanced journal fail; (2) direct SQL updates and deletes with the application role fail; (3) for every account the stored balance equals the sum of entries after any test run.

### FR-06 Idempotency (P0)

**Description.** Prevent duplicate execution when a request is repeated.

| Sub-ID | Requirement |
|---|---|
| FR-06.1 | Require `Idempotency-Key` (16 to 128 printable ASCII characters) on every endpoint that creates a financial effect. |
| FR-06.2 | Same key and same payload returns the original response with header `Idempotency-Replayed: true`. |
| FR-06.3 | Same key and different payload is rejected with `422 IDEMPOTENCY_KEY_REUSED`. |
| FR-06.4 | Concurrent requests with the same key create one transaction. |
| FR-06.5 | Every internal financial command is idempotent on its own business identity. |
| FR-06.6 | Payload comparison uses a normalised form, so `100.0` and `100.00` are the same amount. |

- **Input:** key, authenticated user, operation, payload. **Processing rules:** BR-03, BR-23. **Output:** the stored original response, which reflects the state at acceptance; clients read current state from the transaction resource.
- **Errors:** missing or malformed key (`400`), key reused with a different payload (`422`). A request refused by format validation does not consume the key.
- **Acceptance:** (1) first request creates a transaction; (2) a repeat returns the original result; (3) a changed payload is rejected; (4) 1,000 concurrent requests with one key create exactly one transaction and one journal; (5) the same key from two different users does not collide.

### FR-07 Event processing (P0)

**Description.** Publish and consume domain events reliably.

| Sub-ID | Requirement |
|---|---|
| FR-07.1 | Store each event in the same database transaction as the state change it describes. |
| FR-07.2 | Publish with at-least-once delivery, keeping order per aggregate. |
| FR-07.3 | Consumers apply each event's database effect at most once. |
| FR-07.4 | Every event has a versioned schema, checked for compatibility in CI. |
| FR-07.5 | Transient failures are retried with backoff. Events that cannot be processed go to a DLQ with the reason. |
| FR-07.6 | Operators can inspect and replay DLQ events. Replay is audited. |
| FR-07.7 | Read models can be rebuilt by replay. |

- **Input:** domain state changes. **Processing rules:** consumers tolerate duplicates and out-of-order arrival. **Output:** events on topics.
- **Errors:** broker unavailable (events accumulate, nothing is lost), invalid schema (DLQ).
- **Acceptance:** (1) a crash between commit and publish still results in delivery; (2) delivering every event twice changes no result; (3) a stopped consumer catches up from its last offset; (4) an unprocessable event does not block those behind it.

### FR-08 Risk (P1)

**Description.** Identify suspicious transactions and route uncertain ones to people.

| Sub-ID | Requirement |
|---|---|
| FR-08.1 | Return a decision `APPROVE`, `REVIEW` or `REJECT`, a score from 0 to 1, the reasons, and rule-set and model versions. |
| FR-08.2 | Rules cover: unusually large amount, high frequency, sudden activity on a dormant account, unusual time, repeated failures, new recipient, rapid pass-through of funds, deviation from account history. |
| FR-08.3 | Combine rules with an ML model score. Rules alone must be sufficient to operate. |
| FR-08.4 | Analysts can approve, reject or escalate a review with a mandatory comment. An escalated case must be decided by a different analyst. |
| FR-08.5 | Store every assessment, with its feature values, for audit and retraining. |
| FR-08.6 | **Fallback when risk is unavailable** (after a 500 ms timeout, 2 attempts, or an open circuit breaker): approve only if the amount is at most 100.00 USD, **and** the source has a prior completed transfer to that destination, **and** fallback approvals from that source today total at most 300.00 USD including this one. Otherwise send to `UNDER_REVIEW`. Mark the transaction `risk_mode = FALLBACK` and rescore it later. |

- **Input:** transaction context. **Processing rules:** the model can never post, edit or bypass the ledger. **Output:** assessment. **Errors:** service unavailable → FR-08.6; model unavailable → rules only, flagged.
- **Acceptance:** (1) each rule has a test that triggers it; (2) with the risk service stopped, small transfers to known recipients complete, others wait for review, and none is approved outside the policy; (3) the same input and versions produce the same decision.

### FR-09 Reconciliation (P0)

**Description.** Verify that financial records agree with each other.

| Sub-ID | Requirement |
|---|---|
| FR-09.1 | Recalculate balances from entries and compare with stored balances. |
| FR-09.2 | Compare active holds with held balances. |
| FR-09.3 | Verify every journal balances, and that total debits equal total credits per currency. |
| FR-09.4 | Compare transactions with journals: missing journal, unexpected journal, amount mismatch, duplicate posting. |
| FR-09.5 | Detect transactions stuck in a non-terminal state and holds left on finished transactions. |
| FR-09.6 | Run on a schedule and on demand. Runs are repeatable and do not duplicate discrepancies. |
| FR-09.7 | Track discrepancies through `OPEN`, `INVESTIGATING`, `RESOLVED`, `ACCEPTED`, with notes. |

- **Input:** scope and cut-off time. **Processing rules:** BR-21; in-flight work inside a grace period is not reported. **Output:** run record and classified discrepancies. **Errors:** source unavailable → run marked `FAILED`, never `PASSED`.
- **Acceptance:** (1) each deliberately introduced discrepancy type is detected and correctly classified; (2) a run during live traffic reports no false discrepancies; (3) reconciliation database credentials cannot write to the ledger.

### FR-10 Notifications (P1)

**Description.** Tell customers and staff about relevant events.

- **FR-10.1** Email (simulated provider) and in-app notifications for completed, rejected, failed, cancelled, expired and reversed transactions, incoming funds, review holds and security events. **FR-10.2** Channel preferences, except mandatory security messages. **FR-10.3** Retry failed deliveries with backoff, record every attempt.
- **Input:** domain events. **Processing rules:** notification failure never affects a transaction. **Output:** delivery record. **Errors:** provider unavailable → retry, then `FAILED` and visible to operators.
- **Acceptance:** (1) duplicate events do not create a second notification record; (2) provider outage does not delay transfers, and messages go out after recovery. *Known limit:* a crash between the provider accepting an email and the platform recording it can cause one repeated email.

### FR-11 Administration (P1)

**Description.** Manage users, accounts and operational controls.

- **FR-11.1** Search users, accounts and transactions. **FR-11.2** Suspend and reactivate users and accounts. **FR-11.3** Change limits, with approval where BR-14 requires. **FR-11.4** Assign staff roles. **FR-11.5** Review and decide maker-checker requests.
- **Input:** administrator action and reason. **Processing rules:** section 2.3. **Output:** changed resource and audit record. **Errors:** self-approval, expired request, stale version (`409`).
- **Acceptance:** (1) every action needs a reason and appears in the audit trail; (2) a maker cannot approve their own request through UI or API.

### FR-12 Reporting (P1)

**Description.** Financial and operational reports.

- **FR-12.1** Account statements as PDF and CSV. **FR-12.2** Daily financial summary, trial balance, transaction volume, failure and risk reports. **FR-12.3** Generate large reports asynchronously and give a time-limited download link. **FR-12.4** Show the data freshness time on every report.
- **Input:** report type, period, filters. **Processing rules:** statements and trial balance come from ledger data; operational reports come from the read model. **Output:** file or JSON. **Errors:** invalid period, generation failed.
- **Acceptance:** (1) statement closing balance equals the ledger balance at the period end; (2) a customer cannot download another customer's statement.

### FR-13 Audit (P0)

**Description.** Traceable, append-only record of important actions.

- **FR-13.1** Record actor, role, action, target, outcome, reason, time, source IP, correlation ID. **FR-13.2** Cover authentication, administration, approvals, reviews, reversals, reconciliation, DLQ replay and every transaction status change. **FR-13.3** Records are append-only and chained by hash so alteration is detectable. **FR-13.4** Search and export for auditors.
- **Input:** audit events from all services. **Processing rules:** no secrets, passwords or tokens. **Output:** searchable records. **Errors:** audit store unavailable → events wait in the outbox and Kafka.
- **Acceptance:** (1) one correlation ID retrieves the full history of a transaction; (2) altering one record is reported by the chain verification.

### FR-14 Recovery (P0)

**Description.** Recover safely from service and infrastructure failures.

- **FR-14.1** Resume incomplete workflows after a crash without operator action. **FR-14.2** Compensate workflows that cannot complete. **FR-14.3** Back up and restore databases to a point in time. **FR-14.4** Rebuild read models. **FR-14.5** Alert on workflows that make no progress for 2 minutes.
- **Input:** persisted workflow, outbox and offsets. **Processing rules:** BR-18. **Output:** a definite outcome for every transaction. **Errors:** see section 8.
- **Acceptance:** all ten scenarios in section 8 pass with zero invariant violations.

### FR-15 Synthetic data and simulation (P1)

- **FR-15.1** Generate at least 10,000 users, 20,000 accounts and transaction histories from a fixed seed. **FR-15.2** Model salary, bills, small frequent, large infrequent, dormant, high-frequency, failed and suspicious behaviour, with fraud labels. **FR-15.3** Drive constant, ramp, spike, burst, soak and retry-storm loads. **FR-15.4** Inject the failures in Blueprint section 9.4.
- **Input:** seed and profile. **Processing rules:** accounts are funded with real deposits through the platform; no direct writes to balances. Fault injection must be impossible to enable in the production-like environment. **Output:** datasets, load, run manifest. **Errors:** invalid profile, target unreachable.
- **Acceptance:** (1) the same seed gives identical datasets; (2) the generated data shows the configured distributions; (3) the platform passes reconciliation after the full dataset is loaded.

### FR-16 Analytics (P1)

- **FR-16.1** Calculate transactions per minute, volume, average value, failure percentage, processing latency, account activity, risk-score distribution, consumer lag and discrepancy count. **FR-16.2** Handle late, duplicate and out-of-order events. **FR-16.3** Support backfill and data-quality checks.
- **Input:** domain events. **Processing rules:** group by event time, UTC. **Output:** aggregates and dashboards. **Errors:** quality check failed → aggregate flagged, not silently shown.
- **Acceptance:** (1) aggregates match a direct count over the source events; (2) replaying all events gives the same aggregates.

### FR-17 Model lifecycle (P1)

- **FR-17.1** Train and compare logistic regression, decision tree, random forest, gradient boosting and a feed-forward neural network. **FR-17.2** Implement forward and backpropagation explicitly for the neural network and verify the gradients numerically. **FR-17.3** Report precision, recall, F1, ROC-AUC, PR-AUC, confusion matrix, false positive and negative rates, calibration and inference latency. **FR-17.4** Version data, features and models. **FR-17.5** Monitor drift and support rollback. **FR-17.6** Explain each score.
- **Input:** labelled synthetic data. **Processing rules:** split by time and by account so no future or shared information leaks. **Output:** registered model and evaluation report. **Errors:** evaluation gate failed → model is not promoted.
- **Acceptance:** (1) training is reproducible from recorded versions and seed; (2) the promoted model beats the rules-only baseline on PR-AUC on the held-out set, or rules stay in charge; (3) rollback takes one operation.

### FR-18 Web applications (P1)

- **FR-18.1 Customer:** registration, accounts, balance history, send money, status tracking, history, statements, notifications, profile. **FR-18.2 Admin:** users, accounts, limits, transactions, approvals, audit. **FR-18.3 Operations — Finance:** ledger search, journals, reconciliation, discrepancies, reports, reversals. **FR-18.4 Operations — Risk:** review queue, score, indicators, decisions, model performance. **FR-18.5 Operations — Monitoring:** transactions per second, latency, errors, consumer lag, database connections, availability, failed jobs.
- **Input:** user actions. **Processing rules:** the server enforces permissions; hiding a control is not a security measure. The client generates one idempotency key per intended transfer and reuses it for every retry. **Output:** views. **Errors:** every screen has loading, empty, error and stale states.
- **Acceptance:** (1) double-clicking Send, or reloading during submission, creates one transfer; (2) WCAG 2.2 AA automated checks pass; (3) each role sees only its own views.

---

## 6. Non-functional requirements

These are engineering targets for a declared test environment, not production claims. Measured results replace estimates in the benchmark report.

| ID | Category | Requirement | Verified by |
|---|---|---|---|
| NFR-PERF-01 | Performance | Sustain 500 accepted transfers per second for 10 minutes | k6 load test |
| NFR-PERF-02 | Performance | Transfer acceptance endpoint p95 below 300 ms and p99 below 800 ms at that load | k6 load test |
| NFR-PERF-03 | Performance | Accepted to `COMPLETED` p95 below 2 s at that load, excluding manual review | Trace and event timing |
| NFR-PERF-04 | Performance | Balance read p95 below 150 ms | k6 load test |
| NFR-PERF-05 | Performance | Risk assessment p95 below 100 ms, model inference p95 below 20 ms | Service metrics |
| NFR-SCAL-01 | Scalability | Stateless services scale horizontally with no code change; throughput gain measured at 1, 2 and 4 replicas | Scaling test |
| NFR-SCAL-02 | Scalability | Overload is refused with `429` or `503` and recovers without a restart | Stress and spike tests |
| NFR-AVAIL-01 | Availability | Transfer acceptance succeeds for 99.9% of valid requests in a 30-day window or the length of the test | SLO dashboard |
| NFR-AVAIL-02 | Availability | Failure of Risk, Notification, Reporting, Reconciliation, Redis or Kafka does not stop transfer acceptance | Chaos tests |
| NFR-REL-01 | Reliability | No committed financial record is lost when any application process crashes | Crash tests |
| NFR-REL-02 | Reliability | Interrupted workflows resume within 60 s of the service being available | Recovery tests |
| NFR-CONS-01 | Consistency | Zero invariant violations (BR-01, BR-02, BR-03) in any test | Invariant checker |
| NFR-CONS-02 | Consistency | Read models are at most 5 s behind at p95 under normal load | Freshness metric |
| NFR-SEC-01 | Security | No unresolved critical or high finding at release | Scans and review |
| NFR-SEC-02 | Security | TLS on all external traffic; secrets never stored in the repository or images | Scans, review |
| NFR-MAINT-01 | Maintainability | At least 85% line coverage overall, 95% branch coverage in financial domain modules | CI |
| NFR-MAINT-02 | Maintainability | Every API and event documented by a machine-checked contract | CI |
| NFR-OBS-01 | Observability | Every transaction traceable across services by one correlation ID | Trace test |
| NFR-OBS-02 | Observability | Injected failures raise the right alert within 5 minutes | Chaos tests |
| NFR-PORT-01 | Portability | Full platform starts locally with one command, and deploys to any conformant Kubernetes cluster | CI, demo |
| NFR-REC-01 | Recoverability | Loss of a database server: RPO at most 5 minutes, RTO at most 30 minutes | Restore drill |
| NFR-REC-02 | Recoverability | Loss of an application process: RPO 0 | Crash tests |
| NFR-DATA-01 | Retention | Ledger, transactions and audit: kept for the life of the project. Events in Kafka: 7 days. Logs: 14 days. Cached idempotency responses: 90 days, while the key itself is permanent | Configuration review |
| NFR-UX-01 | Accessibility | WCAG 2.2 level AA on all primary flows | Automated and manual checks |

---

## 7. Use cases

Each use case lists its normal flow, alternatives (A) and failures (F).

### UC-01 User registration
**Actor:** visitor. **Precondition:** none.
1. Visitor submits name, email and password. 2. System validates and stores the user as unverified. 3. System sends a verification link. 4. User opens it. 5. User becomes `ACTIVE`.
- **A1** Link expired: user requests a new one; the old link is invalid.
- **A2** Email already registered: same response shown; the owner is notified by email.
- **F1** Email provider down: registration succeeds; the message is retried.

**Result:** verified user with role `CUSTOMER`.

### UC-02 Account creation
**Actor:** customer. **Precondition:** verified user.
1. Customer selects type and currency. 2. Account is created as `PENDING_ACTIVATION`. 3. Ledger opens the ledger account. 4. Account becomes `ACTIVE`.
- **A1** Repeated submission with the same key: same account returned.
- **F1** Kafka or Ledger down: the account stays pending and activates after recovery.

**Result:** active account with zero balance.

### UC-03 Internal fund transfer
**Actor:** customer. **Precondition:** active funded source account.
1. Customer finds the recipient and enters an amount. 2. System accepts and returns the transaction ID. 3. System validates, assesses risk, reserves and posts. 4. Status becomes `COMPLETED`. 5. Both parties are notified.
- **A1** Risk returns `REVIEW`: go to UC-06.
- **A2** Customer cancels while `PENDING`: `CANCELLED`, no money moved.
- **F1** Validation fails: `REJECTED` with a reason. **F2** Service crash: go to UC-08.

**Result:** one balanced journal; source −x, destination +x.

### UC-04 Duplicate transfer submission
**Actor:** customer or client software. **Precondition:** a transfer was submitted with key K.
1. The same request arrives again with K. 2. System finds K with the same payload. 3. System returns the original response.
- **A1** Requests arrive simultaneously: one creates the transaction, the rest wait briefly and receive its response.
- **F1** Different payload: `422`, nothing executed.

**Result:** one transaction, one journal.

### UC-05 Insufficient funds
**Actor:** customer. **Precondition:** available balance below the amount.
1. Transfer accepted. 2. Validation and risk pass. 3. The ledger refuses the reservation atomically. 4. Daily limit usage is given back. 5. Status `REJECTED`, reason `INSUFFICIENT_FUNDS`.
- **A1** Two transfers of 80 from a balance of 100 at the same time: exactly one succeeds.

**Result:** no journal, balance unchanged.

### UC-06 Suspicious transaction
**Actor:** system, then risk analyst.
1. Risk returns `REVIEW`. 2. Funds are reserved. 3. Status `UNDER_REVIEW`; the case enters the queue. 4. Analyst views score, reasons and history. 5. Analyst approves; posting continues.
- **A1** Analyst rejects: reservation released, `REJECTED`.
- **A2** Analyst escalates: a different analyst decides.
- **A3** 24 hours pass: released, `EXPIRED`.
- **A4** Customer cancels: released, `CANCELLED`; the case closes.
- **F1** Decision arrives after expiry or cancellation: it has no effect and is recorded.

**Result:** posted, or reservation fully released.

### UC-07 Transaction reversal
**Actor:** two finance operators. **Precondition:** original is `COMPLETED`, within 30 days.
1. Maker requests reversal with a reason. 2. A different operator approves. 3. A `REVERSAL` transaction is created and processed. 4. A mirror journal is posted. 5. The original becomes `REVERSED`.
- **A1** Checker rejects or 72 hours pass: nothing changes.
- **F1** Recipient has insufficient available funds: reversal `REJECTED`; original stays `COMPLETED`.
- **F2** Already reversed, or a reversal is in progress: `409`.

**Result:** linked original and reversal journals, both preserved.

### UC-08 Service outage during processing
**Actor:** system. **Precondition:** a transaction is in progress.
1. A process stops. 2. Its work lease expires. 3. Another worker claims the workflow. 4. It repeats the last step with the same identity. 5. The called service returns the earlier result or executes once. 6. Processing continues.
- **A1** The ledger posted but the reply was lost: the repeat returns the existing journal.
- **F1** The dependency stays down before posting: after 10 minutes, compensate and mark `FAILED`.
- **F2** The dependency stays down after posting was attempted: keep retrying and alert; never mark failed.

**Result:** one definite outcome and no duplicate effect.

### UC-09 Reconciliation mismatch
**Actor:** scheduler, then finance operator.
1. A run compares records. 2. It finds a difference and classifies it. 3. An alert is raised. 4. Operator investigates and records notes. 5. If needed, an approved adjustment corrects it. 6. The next run confirms and the discrepancy is resolved.
- **A1** The difference is in-flight work: excluded by the grace period.
- **F1** The run cannot read a source: `FAILED` and alerted.

**Result:** explained discrepancy; historical entries untouched.

### UC-10 Account suspension
**Actor:** administrator.
1. Administrator suspends an account with a reason. 2. Account becomes `SUSPENDED`. 3. The change reaches the Transaction and Ledger services. 4. New transfers are refused. 5. The owner is notified.
- **A1** A transfer is in flight: it completes if it is posted before the ledger applies the suspension (target: within 5 s), otherwise it is rejected.
- **F1** Kafka down: new transfers are still refused, because validation asks the Account Service directly.

**Result:** no new outgoing transfers; full audit record.

### UC-11 Transaction history retrieval
**Actor:** customer or authorised staff.
1. User opens history and applies filters. 2. System returns a page and a cursor. 3. User opens one transaction and sees its status history.
- **A1** No results: explicit empty state.
- **F1** Another customer's transaction: `404`.

**Result:** complete, permission-filtered history.

---

## 8. Failure behaviour requirements

"Invariants" means BR-01, BR-02, BR-03 and BR-07. Each scenario is verified by the invariant checker and a reconciliation run.

| ID | Scenario | Expected behaviour | Must not change | Recovery | Evidence |
|---|---|---|---|---|---|
| FS-01 | Transaction Service crashes before posting | Transaction pauses, then resumes | Balances; reservation stays until resumed or released | Lease expiry, another worker claims it | `saga_recovered_total`, trace shows a second attempt |
| FS-02 | Crash after posting, before the reply is recorded | Repeat returns the existing journal | Exactly one journal | Idempotent posting command | `ledger_command_replayed_total` |
| FS-03 | Kafka unavailable | Transfers still complete; notifications and reports are delayed | All financial data | Outbox publishes on return | `outbox_pending`, alert `OutboxBacklog` |
| FS-04 | Consumer crashes before acknowledging | Event redelivered, effect applied once | Consumer state | Inbox check | `inbox_duplicates_total` |
| FS-05 | Database connection lost | Current database transaction rolls back; request retried or refused with `503` | Committed data | Pool reconnects; workflow resumes | `db_errors_total` |
| FS-06 | Duplicate event delivered | Ignored | Consumer state | Inbox and version check | `inbox_duplicates_total` |
| FS-07 | Risk Service times out | Fallback policy FR-08.6 | No transfer approved outside the policy | Circuit breaker closes; later rescoring | `risk_fallback_total`, alert |
| FS-08 | Notification Service or provider fails | Transfers unaffected | Transaction status | Retry with backoff | `notification_failures_total` |
| FS-09 | Kubernetes restarts a pod | In-flight requests drain or are safely retried by the client | All committed data | Readiness probe, graceful shutdown | Pod events, error rate inside SLO |
| FS-10 | Database restored from backup | Intake paused, all databases restored to one time, reconciled, then reopened | Everything up to the recovery point | Runbook RB-06 | Restore report, reconciliation run |

---

## 9. Security requirements and threat model

### 9.1 Security requirements

| ID | Requirement |
|---|---|
| SEC-01 | Every request is authenticated except registration, login, token renewal, verification, password reset, public keys and health. |
| SEC-02 | Each service checks permission and object ownership itself. |
| SEC-03 | Services authenticate to each other. The network location of a caller is never proof of identity. |
| SEC-04 | All input is validated against a schema that rejects unknown fields (prevents mass assignment). |
| SEC-05 | Responses contain only documented fields. Errors never expose stack traces, SQL or internal hostnames. |
| SEC-06 | All SQL is parameterised. |
| SEC-07 | Browser protections: content security policy, output encoding, secure `HttpOnly` cookies, CSRF defence on cookie-authenticated endpoints. |
| SEC-08 | Rate limits by IP address and user, with stricter limits on login, lookup and transfers. |
| SEC-09 | Secrets come from a secret store or environment, are rotated, and are never logged. |
| SEC-10 | Each service has its own database role with the least privilege it needs. |
| SEC-11 | Images, dependencies, code and infrastructure definitions are scanned in CI. |
| SEC-12 | Containers run as non-root with a read-only file system and no added capabilities. |
| SEC-13 | Network policies deny by default. |
| SEC-14 | Page size, body size, execution time and concurrency are bounded. |

### 9.2 STRIDE threat model

Likelihood and impact: L low, M medium, H high. Residual is after mitigation.

| ID | Threat | Example | L | I | Mitigation | Residual |
|---|---|---|---|---|---|---|
| T-01 | Spoofing | Stolen or guessed credentials | H | H | Argon2id, rate limits, common-password check, short tokens, refresh reuse detection, MFA (P2) | M until MFA |
| T-02 | Spoofing | A pod impersonates another service | L | H | Signed service tokens with audience, network policies | L |
| T-03 | Tampering | Transfer request changed in transit | L | H | TLS, server-side validation, payload hash bound to the key | L |
| T-04 | Tampering | Operator edits the ledger with SQL | L | H | Append-only triggers, no update grants, reconciliation, restricted owner role, hash-chained audit | L–M: the database owner can still bypass triggers |
| T-05 | Tampering | Forged or altered event | L | H | Broker authentication and per-service topic permissions, schema checks | L |
| T-06 | Repudiation | Customer denies a transfer | M | M | Audit with session, IP, time and correlation ID | L |
| T-07 | Information disclosure | Customer guesses another transaction ID | H | H | Ownership check on every object, `404`, unguessable IDs | L |
| T-08 | Information disclosure | Sensitive data in logs or traces | M | H | Field allow-list, redaction tests | L |
| T-09 | Information disclosure | Recipient lookup used to enumerate customers | M | M | Masked names, strict rate limit, audit | L–M |
| T-10 | Denial of service | API flood or expensive queries | H | M | Rate limits, bounded pages, timeouts, load shedding | M |
| T-11 | Denial of service | Poison event blocks a partition | M | M | Bounded retry, DLQ | L |
| T-12 | Elevation of privilege | Customer calls an admin API | M | H | Deny by default, permission tests for every route | L |
| T-13 | Elevation of privilege | One employee approves their own reversal | M | H | Maker-checker enforced in the database | L |
| T-14 | Tampering | Malicious dependency or image | M | H | Locked hashes, scanning, signed images, minimal base | M |
| T-15 | Tampering | Poisoned or swapped model file | L | M | Checksum check, registry permissions, model cannot post money | L |

---

## 10. Constraints and assumptions

| ID | Item |
|---|---|
| CON-01 | **Currency:** USD only in the core. Every amount stores its currency so others can be added. |
| CON-02 | **Transfers** are internal between platform accounts. |
| CON-03 | **External providers** (payment and email) are simulated. |
| CON-04 | **Data** is synthetic. No real personal or financial data may be loaded. |
| CON-05 | **Volume:** 10,000 users, 20,000 accounts, 500 transfers per second as the first benchmark. |
| CON-06 | **Deployment:** Docker Compose for development; kind for Kubernetes. Cloud deployment is an extension. |
| CON-07 | **Reference machine:** 12 logical CPUs, 32 GB memory, about 16 GB available to Docker. Not every profile fits at once, so the stack is split into profiles. |
| CON-08 | **Time** is UTC, stored in microseconds, with synchronised host clocks. Correctness never depends on clock comparison between services. |
| CON-09 | Only open-source or free components are required for the core. |
| ASM-01 | Clients can generate and store a random idempotency key per intended transfer. |
| ASM-02 | Database storage honours flush requests (`fsync`). |
| ASM-03 | Evaluators have Docker and enough resources to run the core profile. |

---

## 11. Scope boundaries

### 11.1 Core and extension

| Area | Core | Extension |
|---|---|---|
| Transactions | Internal transfers, simulated deposits | External payments, withdrawals, scheduled and recurring transfers |
| Ledger | Double-entry journal, holds, full reversal | Fees, partial reversal, multi-currency, settlement |
| Communication | REST and Kafka | Multi-region event design |
| Database | PostgreSQL per service | Read replicas, partitioning, sharding experiments |
| Consistency | ACID, idempotency, outbox, inbox | Advanced coordination |
| Workflow | Orchestrated saga | Cross-region workflows |
| Risk | Rules engine, baseline models, neural network built for learning | Automated retraining, A/B evaluation, clustering, time-series models |
| Data | Generator, streaming aggregates | Flink, Spark or a column store |
| Frontend | Three applications, five role views | Full operational portal |
| Testing | Unit to chaos | Large-scale fault experiments |
| Deployment | Docker, kind, CI/CD | Cloud with Terraform, multi-cloud |
| Observability | Metrics, logs, traces, alerts | Automated remediation |

### 11.2 Explicitly out of scope

Real money movement, card data, KYC and AML compliance, tax, interest, lending, mobile applications.

### 11.3 Claims policy

The project must not claim: equivalence to a production bank, exactly-once processing across services, regulatory compliance, fraud-detection performance on real-world data, scalability without a benchmark, or fault tolerance without a recorded recovery test. Every number in the README links to a report that states the commit, hardware, configuration and method.

---

## 12. Acceptance criteria

| ID | Criterion | Demo items covered (brief, part 15) |
|---|---|---|
| AC-01 | No unbalanced journal can be committed, by application or direct SQL | Ledger posting |
| AC-02 | A transfer moves exactly the amount, once | Create accounts; internal transfer |
| AC-03 | 1,000 concurrent requests with one key have one financial effect | Idempotency |
| AC-04 | Concurrent transfers never overspend or exceed the daily limit | Balance protection |
| AC-05 | Property-based tests find no invariant violation in at least 10,000 generated operation sequences | Balance protection |
| AC-06 | After every test suite, all balances equal the sum of entries | Ledger posting |
| AC-07 | A stopped consumer resumes with no loss and no duplicate effect | Kafka; consumer recovery |
| AC-08 | A crash between commit and publish loses no event; a duplicate has no effect | Outbox and Inbox |
| AC-09 | A saga that cannot complete releases reserved funds and limits | Saga compensation |
| AC-10 | Every posted transaction can be followed through its status, events, audit records and trace | Distributed traces |
| AC-11 | Each injected discrepancy type is detected and classified | Reconciliation |
| AC-12 | Model evaluation report is reproducible, and the gate decides promotion | Fraud detection evaluation |
| AC-13 | Neural network gradients match numerical gradients within 1e-6 relative error in double precision | Forward and backpropagation |
| AC-14 | Load, stress, spike and soak reports are published with method and results | Synthetic workloads; load tests |
| AC-15 | All ten failure scenarios pass | Terminate a service |
| AC-16 | Dashboards show live metrics and alerts fire on injected faults | Grafana metrics |
| AC-17 | The platform deploys to Kubernetes, scales and survives a rolling update within SLO | Deploy and scale |
| AC-18 | A failed release is detected and rolled back by the pipeline | CI/CD and rollback |
| AC-19 | Every README claim links to evidence | All |

---

## 13. Traceability

| Requirement | Use cases | Architecture | Blueprint | Plan phase | Acceptance |
|---|---|---|---|---|---|
| FR-01 Identity | UC-01 | Identity Service | 3.2, 4.3 | 1 | SEC tests |
| FR-02 Accounts | UC-02, UC-10 | Account Service | 3.3, 4.3 | 1 | AC-02 |
| FR-03 Balances | UC-03 | Ledger Service | 3.5, 6.4 | 2 | AC-06 |
| FR-04 Transactions | UC-03, UC-05, UC-07, UC-11 | Transaction Service | 3.4, 6.2, 6.6 | 2, 4 | AC-02, AC-04 |
| FR-05 Ledger | UC-03, UC-07 | Ledger Service | 3.5, 6.4, 6.5 | 2 | AC-01, AC-05, AC-06 |
| FR-06 Idempotency | UC-04 | Transaction, Ledger | 6.1 | 2 | AC-03 |
| FR-07 Events | UC-08 | Kafka, all services | 5, 6.7, 6.8 | 3 | AC-07, AC-08 |
| FR-08 Risk | UC-06 | Risk Service | 6.10, 10 | 4, 7 | AC-12 |
| FR-09 Reconciliation | UC-09 | Reconciliation Service | 6.9 | 4 | AC-11 |
| FR-10 Notifications | UC-01, UC-03 | Notification Service | 3.8 | 3 | FS-08 |
| FR-11 Administration | UC-07, UC-10 | Identity, Account, Transaction | 4.3 | 1, 4, 5 | SEC tests |
| FR-12 Reporting | UC-11 | Reporting Service | 3.9, 8 | 4, 6 | AC-06 |
| FR-13 Audit | All | Reporting Service (audit module) | 3.9 | 3 | AC-10 |
| FR-14 Recovery | UC-08 | All | 6.6, 6.11 | 4, 8 | AC-09, AC-15 |
| FR-15 Simulation | – | Simulator | 9 | 6 | AC-14 |
| FR-16 Analytics | – | Reporting Service | 8 | 6 | AC-14 |
| FR-17 Model lifecycle | UC-06 | Risk Service, ML pipeline | 10 | 7 | AC-12, AC-13 |
| FR-18 Web applications | All | Three web applications | 11 | 5 | Accessibility and E2E tests |
