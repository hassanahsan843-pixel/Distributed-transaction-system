"""Risk and discrepancy facts, data-quality results, and marks that do not block each other."""

from dtps_kit.migrations import run_sql

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    run_sql(__file__)
