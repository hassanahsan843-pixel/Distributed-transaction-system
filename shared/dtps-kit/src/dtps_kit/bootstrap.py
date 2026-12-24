"""Creates the databases and roles. Each service gets an owner role for migrations and a weaker runtime role.

Safe to repeat: a second run sets the passwords again and changes nothing else.
"""

import json
import os
from pathlib import Path

import psycopg
from psycopg import sql

# These migrations grant the runtime role exactly what it needs, so it gets no default rights
EXPLICIT_GRANTS = frozenset({"ledger", "transaction"})
# Reads the views of the schema `recon_v1` in those two databases (ADR-012)
READER = sql.Identifier("recon_reader")


def _role(connection: psycopg.Connection, name: str, password: str, rights: str = "") -> None:
    exists = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone()
    verb = "ALTER" if exists else "CREATE"
    statement = sql.SQL(verb + " ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE " + rights + " PASSWORD {}")
    connection.execute(statement.format(sql.Identifier(name), sql.Literal(password)))


def create_service_database(
    admin_url: str, service: str, owner_password: str, app_password: str, database: str | None = None
) -> None:
    owner, app = sql.Identifier(f"{service}_owner"), sql.Identifier(f"{service}_app")
    name = database or f"{service}_db"
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute("SELECT pg_advisory_lock(7)")  # two runs at once must not change the same role
        _role(admin, f"{service}_owner", owner_password)
        _role(admin, f"{service}_app", app_password)
        if not admin.execute("SELECT 1 FROM pg_roles WHERE rolname = 'recon_reader'").fetchone():
            admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(READER))
        if service == "reconciliation":
            admin.execute(sql.SQL("GRANT {} TO {}").format(READER, app))
        if not admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
            admin.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(name), owner))
        admin.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
        admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(name), app))
        if service in EXPLICIT_GRANTS:
            admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(name), READER))
    info = psycopg.conninfo.conninfo_to_dict(admin_url) | {"dbname": name}
    with psycopg.connect(psycopg.conninfo.make_conninfo("", **info), autocommit=True) as inside:
        inside.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(app))
        if service not in EXPLICIT_GRANTS:
            inside.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public"
                    " GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}"
                ).format(owner, app)
            )


def main() -> None:
    passwords = json.loads(Path(os.environ["DTPS_DATABASE_PASSWORDS"]).read_text("utf-8"))
    replication = passwords.pop("backup", {}).get("replication")
    if replication:
        with psycopg.connect(os.environ["DTPS_ADMIN_URL"], autocommit=True) as admin:
            _role(admin, "backup", replication, "REPLICATION")
            admin.execute("GRANT EXECUTE ON FUNCTION pg_switch_wal() TO backup")
    for service, given in passwords.items():
        create_service_database(os.environ["DTPS_ADMIN_URL"], service, given["owner"], given["app"])


if __name__ == "__main__":
    main()
