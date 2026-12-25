# RB-01: records of money do not agree

**Alerts:** `LedgerInvariantBroken`, `ReconciliationStale`

Never correct a balance, a journal or a transaction with SQL. A wrong booking is corrected by a new one: a reversal (UC-07) or an adjustment that a second person approves.

## Impact

A critical discrepancy means that a balance, a journal or a transaction is wrong, or that money was posted for a transfer that failed. Other customers are not affected until the cause is known, so assume that they could be.

## First checks

1. **Operations → Reconciliation** as FINANCE: which type, which account or transaction, since when?
2. Is it one case or many? Many at once point to a release or a restore.
3. `ReconciliationStale` only: does the process run? `docker compose ps reconciliation reconciliation-background`, then its log. A run with status `FAILED` could not finish and says nothing about the money.

| Type | Meaning |
|---|---|
| `BALANCE_MISMATCH`, `HOLD_MISMATCH` | The stored balance differs from the sum of entries or holds. The entries are the truth |
| `VERSION_GAP` | An entry noted a wrong balance after it. Follows from a wrong stored balance if the account moved money before the correction |
| `UNBALANCED_JOURNAL`, `TRIAL_BALANCE` | Debits and credits differ. The database refuses this, so someone went around it |
| `MISSING_JOURNAL` | A transaction says that money moved, and the ledger does not know it |
| `STUCK_TRANSACTION` | See [RB-02](RB-02-STUCK-TRANSACTIONS.md) |

The entries of an account, newest first:

```sql
-- ledger
SELECT e.journal_id, j.transaction_id, j.journal_type, e.side, e.amount, j.posted_at
  FROM journal_entries e JOIN journal_transactions j ON j.id = e.journal_id
 ORDER BY e.id DESC LIMIT 20;
```

## Actions

1. More than one critical case, or new ones keep coming: stop new transfers with `docker compose stop transaction`. Balances stay readable, and accepted transfers still finish.
2. Set the case to `INVESTIGATING` with a note, so that nobody works on it twice.
3. Follow the transaction in **Administration → Audit log** by its identifier. The audit log shows every step and who asked for it.
4. Find the cause before you correct anything. If data was changed from outside, treat it as a security incident and keep the server as it is.
5. Correct the money with a reversal or an adjustment. A stored balance that differs from its entries is a defect of the program, or somebody changed it: remove the cause first.
   Then `docker compose run --rm --no-deps ledger recalculate` calculates such balances from the entries again. It can run
   while people send money, and it writes to the audit log. The curve in the customer application is right again after the
   next transfer of this account. If it says `NOT corrected`, the account has spent money that it never had: that needs an
   adjustment that a second person approves.
6. A `VERSION_GAP` stays, because nobody can change an entry. Once the balance is right, set it to `ACCEPTED` with the reason.
   The comparison passes again, and still reports every other or new difference.
7. Close other cases as `RESOLVED`, or `ACCEPTED` with the reason.

## Verification

- **Compare now** gives a run with status `PASSED`.
- `GET /api/v1/ledger/trial-balance` shows `balanced: true`.
- `docker compose start transaction`, if you stopped it.

## Follow-up

Write a test that fails without the correction. Tell the customers whose balance was shown wrongly.
