# Acceptance

The 19 acceptance criteria of the [specification](srs/SRS.md) and what proves each of them. The tests run for every change on a new machine of GitHub (`pr.yml`), unless another workflow is named. `tools/spec-check` fails if a criterion, a file or a test on this page does not exist.

| # | State | Evidence |
|---|---|---|
| AC-01 | Met | `test_unbalanced_journal_is_refused` and `test_ledger_is_append_only` in `tools/spec-check/test_database_design.py`, `test_direct_sql_cannot_break_the_ledger` in `services/ledger-service/tests/test_postings.py` |
| AC-02 | Met | `test_transfer_moves_the_exact_amount_once` in `services/ledger-service/tests/test_postings.py`, `test_transfer_repeat_refusal_and_reversal` in `tests/e2e/test_transfers.py` |
| AC-03 | Met | `test_one_key_has_one_effect` in `tests/money/test_transfers.py`: 1,000 requests, one effect |
| AC-04 | Met | `test_concurrent_transfers_never_overspend` and `test_daily_limit_holds_under_concurrency` in `tests/money/test_transfers.py` |
| AC-05 | Open | `test_ledger_equals_the_model` in `tests/money/test_model.py`: 150 sequences for every change, 10,000 in the workflow `Nightly`, whose first run on GitHub has not ended yet. On the local computer 10,000 [passed](performance-reports/2026-12-23-first-measurement.md) |
| AC-06 | Met | `tools/invariant-checker/invariants.py`, called by the tests in `tests/money` and after every load, fault and drill |
| AC-07 | Met | FS-04 in [the faults](performance-reports/2026-12-25-faults.md): 1,027 events came twice and counted once |
| AC-08 | Met | FS-03 and FS-06 in [the faults](performance-reports/2026-12-25-faults.md), `tests/recovery/test_events.py` |
| AC-09 | Met | `test_gives_up_before_posting_but_never_after` in `tests/money/test_crashes.py`, `test_review_of_a_large_transfer` in `tests/e2e/test_control.py` |
| AC-10 | Met | `test_transfer_reaches_messages_history_and_audit` in `tests/e2e/test_events.py`, `test_one_trace_covers_account_kafka_and_ledger` in `tests/e2e/test_foundation.py` |
| AC-11 | Met | `test_injected_discrepancy_is_found` in `tests/money/test_reconciliation.py`, and RB-01 in [the faults](performance-reports/2026-12-25-faults.md) |
| AC-12 | Met | [The risk model](performance-reports/2026-12-25-risk-model.md): two machines trained the same model byte for byte. The data is invented |
| AC-13 | Met | `test_gradients_equal_numerical_ones` in `ml/tests/test_network.py` |
| AC-14 | Open | [Throughput](performance-reports/2026-12-25-throughput.md) and [load shapes](performance-reports/2026-12-25-load-shapes.md). The load of three hours is not in them yet |
| AC-15 | Met | [The faults](performance-reports/2026-12-25-faults.md) FS-01 to FS-08 and FS-10, and `pods` in [Kubernetes](performance-reports/2026-12-25-kubernetes.md) for FS-09 |
| AC-16 | Met | `test_dashboards_are_there_and_every_question_is_valid` in `tests/e2e/test_analytics.py`, `test_faults_raise_alerts_that_reach_a_person` in `tests/recovery/test_alerts.py` |
| AC-17 | Open | [Kubernetes](performance-reports/2026-12-25-kubernetes.md) |
| AC-18 | Open | The test `rollback` in [Kubernetes](performance-reports/2026-12-25-kubernetes.md). The workflow `Release` has never run, because it needs a tag |
| AC-19 | Met | This page, and the links in the README, which `tools/spec-check` follows |

**Not met, and not hidden:** 500 transfers per second (NFR-PERF-01). One machine completes about 40, and [the report](performance-reports/2026-12-25-throughput.md) says why.
