"""What a model saw and why, scores of a model on trial, and how far the present is from the training."""

from dtps_kit.migrations import run_sql

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    run_sql(__file__)
