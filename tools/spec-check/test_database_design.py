"""Builds the reference SQL from the Blueprint on real PostgreSQL and tries to break its rules.

When the services exist, their migrations take over and these tests move to them.
"""

import os
import re
import uuid
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path

import psycopg
import pytest
from psycopg import errors, sql
from testcontainers.community.postgres import PostgresContainer

ROOT = Path(__file__).resolve().parents[2]
BLUEPRINT = (ROOT / "docs/implementation/TECHNICAL-BLUEPRINT.md").read_text(encoding="utf-8")
IMAGES = (ROOT / "infrastructure/docker/images.env").read_text(encoding="utf-8")
DATABASES = [
    "identity_db", "account_db", "transaction_db", "ledger_db",
    "risk_db", "reconciliation_db", "notification_db", "reporting_db",
]  # fmt: skip
CASH = "00000000-0000-7000-8000-000000000001"

pytestmark = pytest.mark.docker
Connection = psycopg.Connection[tuple[object, ...]]


def reference_sql(database: str) -> str:
    parts = []
    for block in re.findall(r"```sql\n(.*?)```", BLUEPRINT, re.S):
        names = [n.split("(")[0].strip() for n in block.splitlines()[0].removeprefix("-- db:").split(",")]
        if database in names or names == ["all"]:
            parts.append(block)
    return "\n".join(parts)


@pytest.fixture(scope="module")
def server() -> Iterator[str]:
    """Use the server named by DTPS_TEST_POSTGRES_URL, or start a temporary one."""
    given = os.environ.get("DTPS_TEST_POSTGRES_URL")
    if given:
        yield prepare(given)
        return
    image = re.search(r"^POSTGRES_IMAGE=(.+)$", IMAGES, re.M)
    assert image
    with PostgresContainer(image[1], driver=None) as container:
        yield prepare(container.get_connection_url())


def prepare(url: str) -> str:
    """Create the reference databases under a unique prefix, so that runs never collide."""
    prefix = f"spec_{uuid.uuid4().hex[:8]}_"
    base = f"{url.rsplit('/', 1)[0]}/{prefix}"
    with psycopg.connect(url, autocommit=True) as admin:
        for role in sorted(set(re.findall(r"\b\w+_(?:app|reader)\b", "".join(map(reference_sql, DATABASES))))):
            # Roles belong to the whole server, so tests that run beside this one may create them too
            with suppress(errors.DuplicateObject, errors.UniqueViolation):
                admin.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
        for name in DATABASES:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(prefix + name)))
    for name in DATABASES:
        with psycopg.connect(base + name) as connection:
            connection.execute(reference_sql(name).encode())
    return base


@pytest.fixture
def ledger(server: str) -> Iterator[Connection]:
    with psycopg.connect(server + "ledger_db", autocommit=True) as connection:
        yield connection


@pytest.fixture
def transactions(server: str) -> Iterator[Connection]:
    with psycopg.connect(server + "transaction_db", autocommit=True) as connection:
        yield connection


def new_account(db: Connection, posted: int = 0) -> uuid.UUID:
    account = uuid.uuid4()
    db.execute(
        "INSERT INTO ledger_accounts (id, kind, code, owner_id, normal_side, currency)"
        " VALUES (%s, 'CUSTOMER', %s, %s, 'CREDIT', 'USD')",
        (account, str(account), uuid.uuid4()),
    )
    db.execute(
        "INSERT INTO balance_projections (ledger_account_id, posted) VALUES (%s, %s)",
        (account, posted),
    )
    return account


def add_header(db: Connection) -> uuid.UUID:
    journal = uuid.uuid4()
    db.execute(
        "INSERT INTO journal_transactions (id, transaction_id, journal_type, currency, correlation_id)"
        " VALUES (%s, %s, 'DEPOSIT', 'USD', %s)",
        (journal, uuid.uuid4(), uuid.uuid4()),
    )
    return journal


def add_line(db: Connection, journal: uuid.UUID, line: int, account: object, side: str, amount: int) -> None:
    db.execute(
        "INSERT INTO journal_entries (journal_id, line_no, ledger_account_id, side, amount, currency)"
        " VALUES (%s, %s, %s, %s, %s, 'USD')",
        (journal, line, account, side, amount),
    )


def deposit(db: Connection, debit: int = 100, credit: int = 100) -> uuid.UUID:
    account = new_account(db)
    with db.transaction():
        journal = add_header(db)
        add_line(db, journal, 1, CASH, "DEBIT", debit)
        add_line(db, journal, 2, account, "CREDIT", credit)
    return journal


def test_balanced_journal_is_accepted(ledger: Connection) -> None:
    deposit(ledger)


def test_unbalanced_journal_is_refused(ledger: Connection) -> None:
    with pytest.raises(errors.CheckViolation, match="unbalanced"):
        deposit(ledger, credit=99)


def test_journal_without_entries_is_refused(ledger: Connection) -> None:
    with pytest.raises(errors.CheckViolation, match="unbalanced"):
        add_header(ledger)


def test_closed_journal_accepts_no_more_entries(ledger: Connection) -> None:
    journal = deposit(ledger)
    with pytest.raises(errors.CheckViolation, match="closed"):
        add_line(ledger, journal, 3, CASH, "DEBIT", 5)


def test_early_constraint_check_cannot_be_abused(ledger: Connection) -> None:
    account = new_account(ledger)
    with pytest.raises(errors.CheckViolation, match="unbalanced"), ledger.transaction():  # noqa: PT012
        journal = add_header(ledger)
        add_line(ledger, journal, 1, CASH, "DEBIT", 1)
        add_line(ledger, journal, 2, account, "CREDIT", 1)
        ledger.execute("SET CONSTRAINTS ALL IMMEDIATE")
        add_line(ledger, journal, 3, account, "CREDIT", 7)


@pytest.mark.parametrize("role", [None, "ledger_app"])
@pytest.mark.parametrize(
    "statement",
    ["UPDATE journal_entries SET amount = 1", "DELETE FROM journal_entries", "TRUNCATE journal_entries"],
)
def test_ledger_is_append_only(ledger: Connection, role: str | None, statement: str) -> None:
    deposit(ledger)
    if role:
        ledger.execute("SET ROLE ledger_app")
    with pytest.raises(errors.InsufficientPrivilege):
        ledger.execute(statement.encode())


def test_available_balance_cannot_be_negative(ledger: Connection) -> None:
    account = new_account(ledger, posted=100)
    with pytest.raises(errors.CheckViolation, match="no_overspend"):
        ledger.execute("UPDATE balance_projections SET held = 101 WHERE ledger_account_id = %s", (account,))


def test_reconciliation_role_can_only_read_its_views(ledger: Connection) -> None:
    ledger.execute("SET ROLE recon_reader")
    ledger.execute("SELECT count(*) FROM recon_v1.entries")
    for statement in ("SELECT count(*) FROM journal_entries", "UPDATE recon_v1.balances SET posted = 1"):
        with pytest.raises(errors.InsufficientPrivilege):
            ledger.execute(statement.encode())


def new_transaction(db: Connection, reverses: uuid.UUID | None = None) -> uuid.UUID:
    identifier = uuid.uuid4()
    db.execute(
        "INSERT INTO transactions (id, type, source_account_id, destination_account_id, amount, currency,"
        " initiated_by, correlation_id, expires_at, reverses_transaction_id)"
        " VALUES (%s, %s, %s, %s, 5, 'USD', %s, %s, now(), %s)",
        (
            identifier,
            "REVERSAL" if reverses else "TRANSFER",
            *(uuid.uuid4() for _ in range(4)),
            reverses,
        ),
    )
    return identifier


def move(db: Connection, transaction: uuid.UUID, status: str) -> None:
    db.execute(
        "UPDATE transactions SET status = %s, version = version + 1,"
        " journal_id = CASE WHEN %s = 'POSTED' THEN gen_random_uuid() ELSE journal_id END WHERE id = %s",
        (status, status, transaction),
    )


def test_legal_path_and_history(transactions: Connection) -> None:
    path = ["VALIDATING", "RISK_CHECK", "PROCESSING", "POSTED", "COMPLETED"]
    transaction = new_transaction(transactions)
    for status in path:
        move(transactions, transaction, status)
    rows = transactions.execute(
        "SELECT to_status FROM transaction_status_history WHERE transaction_id = %s ORDER BY id",
        (transaction,),
    ).fetchall()
    assert [row[0] for row in rows] == ["PENDING", *path]
    with pytest.raises(errors.CheckViolation, match="illegal transition"):
        move(transactions, transaction, "PENDING")


def test_skipping_states_is_refused(transactions: Connection) -> None:
    with pytest.raises(errors.CheckViolation, match="illegal transition"):
        move(transactions, new_transaction(transactions), "PROCESSING")


def test_transaction_terms_are_immutable(transactions: Connection) -> None:
    transaction = new_transaction(transactions)
    with pytest.raises(errors.CheckViolation, match="immutable"):
        transactions.execute("UPDATE transactions SET amount = 6, version = version + 1 WHERE id = %s", (transaction,))


def test_only_one_live_reversal(transactions: Connection) -> None:
    original = new_transaction(transactions)
    new_transaction(transactions, reverses=original)
    with pytest.raises(errors.UniqueViolation, match="one_reversal"):
        new_transaction(transactions, reverses=original)


def test_maker_cannot_be_checker(transactions: Connection) -> None:
    person = uuid.uuid4()
    with pytest.raises(errors.CheckViolation):
        transactions.execute(
            "INSERT INTO approval_requests (id, kind, payload, reason, requested_by, decided_by, expires_at)"
            " VALUES (%s, 'DEPOSIT', '{}', 'test', %s, %s, now())",
            (uuid.uuid4(), person, person),
        )
