"""An index for the emails that somebody waits for."""

from dtps_kit.migrations import run_sql

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    run_sql(__file__)
