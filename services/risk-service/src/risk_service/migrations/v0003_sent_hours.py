"""Sums for each hour, so that an assessment does not take longer with every transfer that a person sends."""

from dtps_kit.migrations import run_sql

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    run_sql(__file__)
