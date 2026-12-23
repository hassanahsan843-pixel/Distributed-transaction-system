"""Creates random secrets for the local Compose stack, so that the repository contains none.

Each service has its own folder and sees only that one. Files that exist are kept.
"""

import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

SERVICE_USER = 10001
POSTGRES_USER = 70
DATABASES = ("identity", "account", "ledger", "transaction", "notification", "reporting", "risk", "reconciliation")
CLIENTS = ("account", "ledger", "transaction", "risk", "reconciliation", "notification", "reporting")

BUCKETS = {"reporting": ("dtps-reports", "dtps-audit"), "backup": ("dtps-backups",)}


def _credentials(name: str, keys: dict[str, str]) -> list[dict[str, str]]:
    return [{"accessKey": name, "secretKey": keys[name]}]


def _keep(path: Path, create: str, mode: int = 0o400, owner: int = SERVICE_USER) -> str:
    """Write the file unless it exists. Returns what the file contains."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        os.chown(path.parent, owner, owner)
        path.parent.chmod(0o700 if mode == 0o400 else 0o755)
        temporary = path.with_suffix(".new")
        temporary.write_text(create, "utf-8")
        os.chown(temporary, owner, owner)
        temporary.chmod(mode)
        temporary.replace(path)
    return path.read_text("utf-8")


def _signing_key() -> str:
    form = serialization.PrivateFormat.PKCS8
    key = Ed25519PrivateKey.generate()
    return key.private_bytes(serialization.Encoding.PEM, form, serialization.NoEncryption()).decode()


def create(root: Path) -> None:
    # The PostgreSQL image reads this file as its own user, so it is readable in a folder that only it mounts
    admin = _keep(root / "postgres/password", secrets.token_hex(24), 0o444, 0)
    _keep(root / "bootstrap/admin_url", f"postgresql://postgres:{admin}@postgres:5432/postgres")
    passwords = {}
    for name in DATABASES:
        owner, app = (_keep(root / f"vault/{name}_{role}", secrets.token_hex(24)) for role in ("owner", "app"))
        passwords[name] = {"owner": owner, "app": app}
        urls = {r: f"postgresql+psycopg://{name}_{r}:{p}@postgres:5432/{name}_db" for r, p in passwords[name].items()}
        _keep(root / f"{name}/dtps_database_url", urls["app"])
        # Only the migration job gets the owner role
        _keep(root / f"{name}-setup/dtps_database_url", urls["app"])
        _keep(root / f"{name}-setup/dtps_migration_url", urls["owner"])
    passwords["backup"] = {"replication": _keep(root / "vault/backup", secrets.token_hex(24))}
    for source in ("ledger", "transaction"):
        for folder in ("reconciliation", "reconciliation-setup"):
            url = f"reconciliation_app:{passwords['reconciliation']['app']}@postgres:5432/{source}_db"
            _keep(root / f"{folder}/dtps_{source}_database_url", f"postgresql+psycopg://{url}")
    list_of_passwords = root / "bootstrap/passwords.json"
    if list_of_passwords.exists() and json.loads(list_of_passwords.read_text("utf-8")) != passwords:
        list_of_passwords.unlink()  # a service was added
    _keep(list_of_passwords, json.dumps(passwords))

    # The storage image reads this file as its own user, like PostgreSQL above
    keys = {n: _keep(root / f"vault/s3_{n}", secrets.token_urlsafe(32)) for n in ("admin", *BUCKETS)}
    identities = [{"name": "admin", "credentials": _credentials("admin", keys), "actions": ["Admin"]}] + [
        {
            "name": name,
            "credentials": _credentials(name, keys),
            "actions": [f"{action}:{bucket}" for bucket in buckets for action in ("Read", "Write", "List")],
        }
        for name, buckets in BUCKETS.items()
    ]
    _keep(root / "storage/s3.json", json.dumps({"identities": identities}), 0o444, 0)
    _keep(root / "storage-setup/dtps_s3_secret_key", keys["admin"])
    for folder in ("reporting", "reporting-setup"):
        _keep(root / f"{folder}/dtps_s3_secret_key", keys["reporting"])
    _keep(root / "backup/dtps_s3_secret_key", keys["backup"], owner=POSTGRES_USER)
    _keep(root / "backup/password", passwords["backup"]["replication"], owner=POSTGRES_USER)

    hashes = {}
    for name in CLIENTS:
        secret = _keep(root / f"{name}/dtps_client_secret", secrets.token_urlsafe(32))
        hashes[f"{name}-service"] = hashlib.sha256(secret.encode()).hexdigest()
    key = _keep(root / "identity/dtps_signing_key", _signing_key())
    _keep(root / "identity-setup/dtps_signing_key", key)
    _keep(root / "identity-setup/dtps_client_hashes", json.dumps(hashes))
    _keep(root / "identity-setup/dtps_admin_password", secrets.token_urlsafe(18))


if __name__ == "__main__":
    create(Path(sys.argv[1]))
    for folder in sys.argv[2:]:  # volumes that PostgreSQL must be able to write to
        os.chown(folder, POSTGRES_USER, POSTGRES_USER)
