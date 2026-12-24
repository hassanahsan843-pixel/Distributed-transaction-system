"""Checks the financial invariants INV-1 to INV-9 of the Blueprint, section 12.1, directly in the databases.

With a third URL, also that the analytics know every transaction (FR-16, acceptance 1), but not with `--running`.

    python tools/invariant-checker/invariants.py LEDGER_URL [TRANSACTION_URL [REPORTING_URL]] [--running]

Prints every violation and exits with 1 if there is any. `--running` skips the checks that need a quiet system.
"""

import sys
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg.rows import namedtuple_row

LEDGER = {
    "INV-1 every journal balances and has at least two lines": """
        SELECT j.id, count(e.id) AS lines, sum(CASE e.side WHEN 'DEBIT' THEN e.amount ELSE -e.amount END) AS difference
          FROM journal_transactions j LEFT JOIN journal_entries e ON e.journal_id = j.id
         GROUP BY j.id HAVING count(e.id) < 2 OR count(DISTINCT e.currency) <> 1
             OR sum(CASE e.side WHEN 'DEBIT' THEN e.amount ELSE -e.amount END) <> 0""",
    "INV-2 total debits equal total credits": """
        SELECT currency, sum(CASE side WHEN 'DEBIT' THEN amount ELSE -amount END) AS difference
          FROM journal_entries GROUP BY currency
        HAVING sum(CASE side WHEN 'DEBIT' THEN amount ELSE -amount END) <> 0""",
    "INV-3 every balance is the sum of its entries and never negative": """
        SELECT a.id, b.posted, b.available, coalesce(e.total, 0) AS entries
          FROM ledger_accounts a LEFT JOIN balance_projections b ON b.ledger_account_id = a.id
          LEFT JOIN (SELECT ledger_account_id, sum(CASE side WHEN 'CREDIT' THEN amount ELSE -amount END) AS total
                       FROM journal_entries GROUP BY 1) e ON e.ledger_account_id = a.id
         WHERE a.kind = 'CUSTOMER' AND (b.posted IS DISTINCT FROM coalesce(e.total, 0) OR b.available < 0)""",
    "INV-3 the balance after each entry is the running total": """
        SELECT * FROM (
            SELECT e.id, e.balance_after, sum(CASE e.side WHEN 'CREDIT' THEN e.amount ELSE -e.amount END)
                   OVER (PARTITION BY e.ledger_account_id ORDER BY e.account_version) AS running
              FROM journal_entries e JOIN ledger_accounts a ON a.id = e.ledger_account_id AND a.kind = 'CUSTOMER') s
         WHERE balance_after IS DISTINCT FROM running""",
    "INV-4 held money is the sum of active holds": """
        SELECT b.ledger_account_id, b.held, coalesce(h.total, 0) AS holds FROM balance_projections b
          LEFT JOIN (SELECT ledger_account_id, sum(amount) AS total FROM holds WHERE status = 'ACTIVE' GROUP BY 1) h
            ON h.ledger_account_id = b.ledger_account_id
         WHERE b.held <> coalesce(h.total, 0)""",
    "INV-5 one journal per transaction and one reversal per journal": """
        SELECT transaction_id AS id, count(*) FROM journal_transactions GROUP BY 1 HAVING count(*) > 1
        UNION ALL
        SELECT reverses_journal_id, count(*) FROM journal_transactions
         WHERE reverses_journal_id IS NOT NULL GROUP BY 1 HAVING count(*) > 1""",
    "INV-5 a reversal is the exact mirror of its original": """
        SELECT r.id FROM journal_transactions r WHERE r.journal_type = 'REVERSAL' AND EXISTS (
            (SELECT ledger_account_id, side, amount FROM journal_entries WHERE journal_id = r.id
             EXCEPT SELECT ledger_account_id, CASE side WHEN 'DEBIT' THEN 'CREDIT' ELSE 'DEBIT' END, amount
                      FROM journal_entries WHERE journal_id = r.reverses_journal_id))""",
    "INV-8 customers together own what was paid in": """
        SELECT balances.total AS balances, paid.total AS paid_in
          FROM (SELECT coalesce(sum(posted), 0) AS total FROM balance_projections) balances,
               (SELECT coalesce(sum(CASE e.side WHEN 'DEBIT' THEN e.amount ELSE -e.amount END), 0) AS total
                  FROM journal_entries e JOIN ledger_accounts a ON a.id = e.ledger_account_id
                 WHERE a.kind = 'SYSTEM') paid
         WHERE balances.total <> paid.total""",
}
POSTED = ("POSTED", "COMPLETED", "REVERSED")
REFUSED = ("REJECTED", "FAILED", "CANCELLED", "EXPIRED")


@dataclass(frozen=True)
class Violation:
    invariant: str
    detail: str


def _rows(url: str, statement: str) -> list[Any]:
    with psycopg.connect(url, row_factory=namedtuple_row) as connection:
        connection.read_only = True
        return connection.execute(statement).fetchall()


def check_ledger(url: str) -> list[Violation]:
    found = []
    with psycopg.connect(url, row_factory=namedtuple_row) as connection:
        # One snapshot, so that live traffic cannot look like a difference
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        connection.read_only = True
        for invariant, statement in LEDGER.items():
            rows = connection.execute(statement).fetchall()
            found += [Violation(invariant, str(row)) for row in rows]
    return found


def check_transactions(ledger_url: str, transaction_url: str, quiet: bool = True) -> list[Violation]:
    """Compares two databases. Exact only when nothing is running, so `quiet` decides about the strict checks."""
    # The transactions are read first when money is moving: a journal may be new, but none may be missing
    transactions = {r.id: r for r in _rows(transaction_url, "SELECT * FROM transactions")}
    journals = {
        r.transaction_id: r
        for r in _rows(
            ledger_url,
            """SELECT j.transaction_id, j.id, j.journal_type, j.currency,
                      (array_agg(e.ledger_account_id) FILTER (WHERE e.side = 'DEBIT'))[1] AS debit,
                      (array_agg(e.ledger_account_id) FILTER (WHERE e.side = 'CREDIT'))[1] AS credit,
                      max(e.amount) AS amount
                 FROM journal_transactions j JOIN journal_entries e ON e.journal_id = j.id GROUP BY j.id""",
        )
    }
    found = []
    for t in transactions.values():
        journal = journals.get(t.id)
        if t.status in POSTED:
            expected = (t.journal_id, t.type, t.currency, t.source_account_id, t.destination_account_id, t.amount)
            if journal is None or expected != (
                journal.id,
                journal.journal_type,
                journal.currency,
                journal.debit,
                journal.credit,
                journal.amount,
            ):
                found.append(Violation("INV-6 a posted transaction has its journal", f"{t.id} {t.status} {journal}"))
        elif t.status in REFUSED and journal:
            found.append(Violation("INV-7 a refused transaction has no journal", f"{t.id} {t.status}"))
        elif quiet and journal:
            found.append(Violation("INV-6 a journal has a posted transaction", f"{t.id} {t.status}"))
    if not quiet:
        return found

    found += [
        Violation("INV-6 a journal has a transaction", str(j)) for i, j in journals.items() if i not in transactions
    ]
    for hold in _rows(ledger_url, "SELECT transaction_id, status FROM holds WHERE status = 'ACTIVE'"):
        t = transactions.get(hold.transaction_id)
        if t is None or t.status != "UNDER_REVIEW":
            found.append(Violation("INV-7 only a review keeps money held", f"{hold} {t and t.status}"))
    for statement, invariant in (
        (
            """SELECT r.transaction_id, r.kind FROM limit_reservations r JOIN transactions t ON t.id = r.transaction_id
                WHERE r.released_at IS NULL AND t.status IN ('REJECTED','FAILED','CANCELLED','EXPIRED')""",
            "INV-7 a refused transaction gives its limit back",
        ),
        (
            """SELECT u.kind, u.account_id, u.usage_date, u.used, coalesce(sum(r.amount), 0) AS reserved
                 FROM limit_usage u LEFT JOIN limit_reservations r ON r.kind = u.kind AND r.account_id = u.account_id
                      AND r.usage_date = u.usage_date AND r.released_at IS NULL
                GROUP BY u.kind, u.account_id, u.usage_date HAVING u.used <> coalesce(sum(r.amount), 0)""",
            "INV-7 used limits are the sum of their reservations",
        ),
        (
            """SELECT t.id, t.status, s.step, s.status AS saga, s.last_error FROM transactions t
                 JOIN saga_instances s ON s.transaction_id = t.id
                WHERE t.status IN ('PENDING','VALIDATING','RISK_CHECK','PROCESSING','POSTED')
                   OR s.status IN ('RUNNING','COMPENSATING')""",
            "INV-9 no transaction is unfinished",
        ),
        (
            """SELECT o.id, o.status, r.status AS reversal FROM transactions o
                 LEFT JOIN transactions r ON r.reverses_transaction_id = o.id AND r.status = 'COMPLETED'
                WHERE (o.status = 'REVERSED') <> (r.id IS NOT NULL)""",
            "INV-5 an original is reversed exactly when its reversal completed",
        ),
    ):
        found += [Violation(invariant, str(row)) for row in _rows(transaction_url, statement)]
    return found


def check_reporting(transaction_url: str, reporting_url: str) -> list[Violation]:
    """The read model has every transaction with its last state, and the totals equal a direct count at the source.

    Exact only when all events have arrived. Needs no knowledge of how the Reporting Service calculates.
    """
    columns = "id, created_at, type, status, amount, currency, source_account_id, destination_account_id, version"
    source = {tuple(r) for r in _rows(transaction_url, f"SELECT {columns} FROM transactions")}  # noqa: S608
    facts = columns.replace("id,", "transaction_id AS id,", 1)
    known = {tuple(r) for r in _rows(reporting_url, f"SELECT {facts} FROM fact_transactions")}  # noqa: S608
    found = [Violation("FR-16 the read model has every transaction", str(r)) for r in source - known]
    found += [Violation("FR-16 the read model has nothing else", str(r)) for r in known - source]
    count = {
        r.bucket: tuple(r)[1:]
        for r in _rows(
            transaction_url,
            """SELECT date_trunc('minute', created_at, 'UTC') AS bucket, count(*) AS created,
                      count(*) FILTER (WHERE status IN ('COMPLETED','REVERSED')) AS completed,
                      count(*) FILTER (WHERE status = 'REJECTED') AS rejected,
                      count(*) FILTER (WHERE status = 'FAILED') AS failed,
                      coalesce(sum(amount) FILTER (WHERE status IN ('COMPLETED','REVERSED')), 0) AS value
                 FROM transactions GROUP BY 1""",
        )
    }
    stored = {
        r.bucket: tuple(r)[1:]
        for r in _rows(
            reporting_url,
            """SELECT bucket, sum(created_count) AS created, sum(completed_count) AS completed,
                      sum(rejected_count) AS rejected, sum(failed_count) AS failed, sum(completed_value) AS value
                 FROM rollup_minute GROUP BY 1""",
        )
    }
    return found + [
        Violation("FR-16 aggregates equal a direct count", f"{at}: {count.get(at)} and {stored.get(at)}")
        for at in sorted(count.keys() | stored.keys())
        if count.get(at) != stored.get(at)
    ]


def main() -> None:
    urls = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not urls:
        sys.exit(__doc__)
    found = check_ledger(urls[0])
    if len(urls) > 1:
        found += check_transactions(urls[0], urls[1], quiet="--running" not in sys.argv)
    if len(urls) > 2 and "--running" not in sys.argv:
        found += check_reporting(urls[1], urls[2])
    for violation in found[:50]:
        print(f"VIOLATED {violation.invariant}: {violation.detail}")
    print(f"{len(found)} violations")
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
