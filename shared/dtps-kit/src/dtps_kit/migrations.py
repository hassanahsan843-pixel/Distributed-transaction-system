"""Runs a SQL file as an Alembic migration."""

from pathlib import Path

from alembic import op


def run_sql(migration: str) -> None:
    """Run the `.sql` file next to the migration. The driver accepts several statements without parameters."""
    connection = op.get_bind().connection.driver_connection
    if connection is None:
        raise RuntimeError("no database connection")
    connection.execute(Path(migration).with_suffix(".sql").read_text("utf-8"))
