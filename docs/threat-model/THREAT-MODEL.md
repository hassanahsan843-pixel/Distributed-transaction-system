# Threat model

**Status:** living document. **Based on:** [SRS section 9](../srs/SRS.md#9-security-requirements-and-threat-model), [C4 section 6](../architecture/C4-ARCHITECTURE.md#6-trust-boundaries).

The SRS holds the approved list of threats. This document adds where each one applies, when its mitigation is built, and how it is proved. Update it when an endpoint, data store, dependency or trust boundary is added.

## 1. What we protect

| Asset | Worst outcome |
|---|---|
| Journals and balances | Money created, lost or moved without authority |
| Credentials, sessions, signing keys | Account takeover, forged tokens |
| Customer data and transaction history | Disclosure |
| Audit log | Actions can no longer be proved |
| Availability of transfers | Customers cannot move money |
| Build pipeline and images | Malicious code reaches every service |

## 2. Attackers considered

| Attacker | Ability |
|---|---|
| Anonymous internet user | Sends any request to the public edge |
| Customer | Has a valid account, tries to reach other data or roles |
| Dishonest employee | Has staff permissions, tries to act alone or hide actions |
| Compromised service | Holds the credentials of one service |
| Supply-chain attacker | Controls a dependency, image or CI action |

Out of scope: physical access, a malicious host administrator, and attacks on the cryptographic algorithms themselves.

## 3. Threats, delivery and proof

| ID | Type | Where | Residual risk | Built in phase | Proof |
|---|---|---|---|---|---|
| T-01 | Spoofing | Identity Service | M until MFA | 1 | Login rate-limit test; refresh reuse test; password list test |
| T-02 | Spoofing | All internal endpoints | L | 1, 9 | Call every internal route without a token, with a wrong audience and with a wrong scope; network policy test |
| T-03 | Tampering | Gateway, Transaction Service | L | 1, 2 | TLS configuration scan; changed payload with the same key returns 422 |
| T-04 | Tampering | Ledger database | L–M: the database owner can still bypass triggers | 2, 3 | Direct SQL attacks (`tools/spec-check`); reconciliation finds injected changes |
| T-05 | Tampering | Kafka | L | 3 | A service without permission cannot write to a foreign topic; invalid events go to the DLQ |
| T-06 | Repudiation | Audit module | L | 3 | Audit completeness test for each action; chain verification |
| T-07 | Information disclosure | All public APIs | L | 1 onward | Generated ownership test: each route with another customer's resource returns 404 |
| T-08 | Information disclosure | Logs, traces, events | L | 1 onward | Marked secret values are searched for in all telemetry; events have no personal data (`tools/spec-check`) |
| T-09 | Information disclosure | Account lookup | L–M | 1 | Rate-limit test; response field test |
| T-10 | Denial of service | Gateway, all services | M | 1, 8 | Oversized body and page tests; spike and stress tests |
| T-11 | Denial of service | Consumers | L | 3 | Poison event test: later events are still processed |
| T-12 | Elevation of privilege | All APIs | L | 1 onward | Permission matrix generated from `x-permission` |
| T-13 | Elevation of privilege | Approvals | L | 1, 4 | Direct SQL self-approval refused (`tools/spec-check`); API and UI tests |
| T-14 | Tampering | Build pipeline | M | 0 onward | Locked hashes, image digests, pinned actions, dependency audit, Trivy, signature check |
| T-15 | Tampering | Risk Service | L | 7 | Changed model file is refused at load |

Examples, likelihood, impact and mitigations are in the SRS table. The [security review](SECURITY-REVIEW.md) names the test behind each proof and its latest result.

## 4. Damage limits if one service is compromised

| Compromised service | Can do | Cannot do |
|---|---|---|
| Transaction | Post journals that customers did not request, within available balances | Overdraw an account, change history, create an unbalanced journal |
| Ledger | Insert balanced journals through its database role | Update or delete history; its changes would disagree with Transaction records and be reported |
| Identity | Issue any token: the most serious case | Write to the ledger database directly |
| Reporting | Read reports and audit data; add false audit records | Change earlier audit records unnoticed, move money |
| Risk | Approve or refuse transfers wrongly | Move money, exceed balances or limits |
| Notification | Send misleading messages, read contact data | Move money, read balances through the API |

**Follow-up:** the Transaction Service holds the only `ledger:post` permission. Reconciliation finds journals without a transaction, but a compromised Transaction Service would create both. Compensating controls are daily limits, risk monitoring and the audit trail. Requiring proof of the customer's request at the ledger is a possible extension.

## 5. Review

- At the end of every phase, and before a release.
- Accepted risks need a reason, an owner and a review date.

| Accepted risk | Reason | Review |
|---|---|---|
| Internal traffic is not encrypted in the local cluster | Single machine; network policy and service tokens apply | Before any shared or cloud network |
| No MFA in the core | P2 requirement | After Phase 5 |
| Database owner can bypass triggers | Inherent to PostgreSQL; detected by reconciliation. Confirmed in Phase 8 | With every new role in the database |
| Known weaknesses in images of others, see the [security review](SECURITY-REVIEW.md) | Not reachable in the way this system uses them | With each release, and when the maker corrects them |
| Whoever holds the storage key of Reporting can overwrite the copies of the audit chain | The chain in the database is separate, and a difference is found | Before storage outside of this computer: write-once buckets |
