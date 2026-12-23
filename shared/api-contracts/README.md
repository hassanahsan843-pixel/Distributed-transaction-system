# API contracts

OpenAPI 3.1 files, one per service, with shared parts in `common.yaml`. Rules are in Blueprint section 4.

| File | Phase |
|---|---|
| `identity.yaml`, `account.yaml` | 1 |
| `transaction.yaml`, `ledger.yaml` | 2 |
| `notification.yaml`, `reporting.yaml` (history, audit, dead letters) | 3 |
| Risk, reconciliation and the reports | Written at the start of the phase that builds them |

- The contract is changed first, then the code. From Phase 1, CI compares each running service with its file.
- `x-permission` names the permission an operation needs. The permission matrix test is generated from it.
- `x-internal: true` marks operations the gateway must never expose.
- An internal command answers `200` with a `result` when it has a definite business answer. Timeouts and `5xx` mean the outcome is unknown.
