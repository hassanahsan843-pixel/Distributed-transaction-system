"""Creates random secrets for the local Compose stack, so that the repository contains none.

Each service has its own folder and sees only that one. Files that exist are kept.

    python -m dtps_kit.local_secrets ROOT [VOLUME ...]            creates what is missing
    python -m dtps_kit.local_secrets rotate ROOT WHAT [--leaked]   see scripts/rotate.sh and RB-10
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


# The administrator of the database is changed by hand, see RB-10. The first administrator changes the own password
STAYS = {"postgres/password", "bootstrap/admin_url", "identity-setup/dtps_admin_password"}
SIGNING = ("identity/dtps_signing_key", "identity-setup/dtps_signing_key")
PREVIOUS = "identity/dtps_previous_public_key"


def rotate_signing_key(root: Path, leaked: bool) -> None:
    """Tokens of the old key stay valid until they end, except when somebody else may have the key."""
    old = serialization.load_pem_private_key((root / SIGNING[0]).read_bytes(), password=None)
    public = old.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    for name in (PREVIOUS, *SIGNING):
        (root / name).unlink(missing_ok=True)
    if not leaked:
        _keep(root / PREVIOUS, public.decode())
    key = _signing_key()
    for name in SIGNING:
        _keep(root / name, key)


def rotate_passwords(root: Path) -> None:
    """New passwords of all roles, services and storage users. The next start of the stack tells the servers."""
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        if path.relative_to(root).as_posix() not in {*STAYS, *SIGNING, PREVIOUS}:
            path.unlink()
    create(root)


def main(arguments: list[str]) -> None:
    match arguments:
        case ["rotate", root, "signing-key", *rest] if rest in ([], ["--leaked"]):
            rotate_signing_key(Path(root), leaked=bool(rest))
        case ["rotate", root, "passwords"]:
            rotate_passwords(Path(root))
        case ["rotate", *_]:
            sys.exit("rotate ROOT signing-key [--leaked] | rotate ROOT passwords")
        case [root, *volumes]:
            create(Path(root))
            for folder in volumes:  # volumes that PostgreSQL must be able to write to
                os.chown(folder, POSTGRES_USER, POSTGRES_USER)


if __name__ == "__main__":
    main(sys.argv[1:])
