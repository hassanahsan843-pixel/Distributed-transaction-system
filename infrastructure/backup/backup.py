"""Backups of the PostgreSQL server in object storage, and their restore (Blueprint 17.1, runbook RB-06).

    backup.py run                      uploads WAL all the time and makes a base backup each day
    backup.py base                     makes a base backup now
    backup.py list                     shows the base backups
    backup.py restore [--at TIME] DIR  prepares a data directory. PostgreSQL replays the WAL when it starts there

Layout of the bucket: SYSTEM/base/START/{base.tar.gz,pg_wal.tar.gz,backup_manifest,done.json} and SYSTEM/wal/SEGMENT.gz.
SYSTEM is the identifier of the PostgreSQL cluster, so copies of different clusters never mix.
"""

import argparse
import contextlib
import gzip
import http.server
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config

BUCKET = "dtps-backups"
ARCHIVE = Path("/archive")
EVERY, KEPT = timedelta(days=1), timedelta(days=14)
SWITCH = 45  # seconds
SECRETS = Path("/run/secrets/dtps")
STATE = {"backup_last_success_timestamp": 0.0, "backup_wal_last_upload_timestamp": 0.0, "backup_wal_waiting": 0.0}


def say(message: str) -> None:
    print(f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ} {message}", flush=True)


def client() -> Any:
    return boto3.client(
        "s3",
        endpoint_url=os.environ.get("DTPS_S3_ENDPOINT", "http://storage:8333"),
        aws_access_key_id="backup",
        aws_secret_access_key=(SECRETS / "dtps_s3_secret_key").read_text("utf-8"),
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 3}, connect_timeout=3, read_timeout=60),
    )


def keys(s3: Any, prefix: str = "") -> Iterator[str]:
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix):
        yield from (item["Key"] for item in page.get("Contents", []))


def server_environment() -> dict[str, str]:
    password = (SECRETS / "password").read_text("utf-8")
    return os.environ | {"PGHOST": "postgres", "PGUSER": "backup", "PGPASSWORD": password}


def system() -> tuple[str, int]:
    """The identifier of the cluster and its timeline, which grows with every restore."""
    command = ["psql", "-XAt", "-d", "replication=1", "-c", "IDENTIFY_SYSTEM"]
    done = subprocess.run(command, env=server_environment(), check=True, capture_output=True, text=True, timeout=30)
    name, timeline, *_ = done.stdout.split("|")
    return name, int(timeline)


def finished(s3: Any) -> list[dict[str, Any]]:
    """Complete base backups, oldest first. Without `done.json` a backup was interrupted and does not count."""
    found = [k for k in keys(s3) if k.endswith("/done.json")]
    done = [
        json.loads(s3.get_object(Bucket=BUCKET, Key=k)["Body"].read()) | {"prefix": k[: -len("done.json")]}
        for k in found
    ]
    return sorted(done, key=lambda b: str(b["finished_at"]))


def make_base(s3: Any, name: str) -> None:
    started = datetime.now(UTC)
    prefix = f"{name}/base/{started:%Y%m%dT%H%M%SZ}/"
    with tempfile.TemporaryDirectory(dir="/work") as folder:
        # The WAL written meanwhile is part of the backup, so it can be restored without the archive
        command = ["pg_basebackup", "-D", folder, "-Ft", "-X", "stream", "--compress=client-gzip:3", "-c", "fast"]
        subprocess.run([*command, "--manifest-checksums=SHA256"], env=server_environment(), check=True, timeout=7200)
        # Reads back what was written. A backup that cannot be read is not a backup
        subprocess.run(["pg_verifybackup", "-n", folder], check=True, stdout=subprocess.DEVNULL, timeout=7200)
        manifest = json.loads((Path(folder) / "backup_manifest").read_text("utf-8"))
        wal = manifest["WAL-Ranges"][0]
        for file in sorted(Path(folder).iterdir()):
            s3.upload_file(str(file), BUCKET, prefix + file.name)
        about = {
            "system": name,
            "started_at": started.isoformat(),
            "finished_at": datetime.now(UTC).isoformat(),
            "timeline": wal["Timeline"],
            "start_lsn": wal["Start-LSN"],
            "bytes": sum(f.stat().st_size for f in Path(folder).iterdir()),
        }
        s3.put_object(Bucket=BUCKET, Key=prefix + "done.json", Body=json.dumps(about).encode())
    say(f"base backup {prefix} finished, {about['bytes']} bytes")


def segment(lsn: str, size: int = 16 * 1024 * 1024) -> str:
    """The name of the WAL segment without its timeline."""
    high, low = (int(part, 16) for part in lsn.split("/"))
    return f"{high:08X}{low // size:08X}"


def upload_wal(s3: Any, name: str) -> int:
    """A segment is deleted here only after the storage has confirmed it."""
    waiting = sorted(f for f in ARCHIVE.iterdir() if not f.name.startswith("."))
    for file in waiting:
        content = gzip.compress(file.read_bytes(), 3)
        s3.put_object(Bucket=BUCKET, Key=f"{name}/wal/{file.name}.gz", Body=content)
        file.unlink()
        STATE["backup_wal_last_upload_timestamp"] = time.time()
    STATE["backup_wal_waiting"] = float(sum(1 for f in ARCHIVE.iterdir() if not f.name.startswith(".")))
    return len(waiting)


def ask(statement: str) -> str:
    command = ["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-d", "postgres", "-c", statement]
    done = subprocess.run(command, env=server_environment(), check=True, capture_output=True, text=True, timeout=30)
    return done.stdout.strip()


def close_segments() -> None:
    """Hands over the WAL of the last transactions, also when it does not fill a segment.

    `archive_timeout` alone is not enough. In a measurement, a busy server kept a segment for more than three minutes.
    Only a transaction that wrote something gets a number, so an idle server produces no segments.
    """
    known = ""
    while True:
        try:
            newest = ask("SELECT pg_snapshot_xmax(pg_current_snapshot())")
            if newest != known:
                ask("SELECT pg_switch_wal()")
                known = newest
        except (subprocess.SubprocessError, OSError) as error:
            say(f"no segment was closed: {type(error).__name__}")
            time.sleep(5)
            continue
        time.sleep(SWITCH)


def prune(s3: Any, name: str) -> None:
    """Keeps every base backup of the last 14 days, always the newest one, and the WAL from the oldest kept on."""
    mine = [b for b in finished(s3) if b["system"] == name]
    limit = (datetime.now(UTC) - KEPT).isoformat()
    old = [b for b in mine[:-1] if b["finished_at"] < limit]
    if not old:
        return
    first = segment(mine[len(old)]["start_lsn"])
    for backup in old:
        for key in keys(s3, backup["prefix"]):
            s3.delete_object(Bucket=BUCKET, Key=key)
    for key in keys(s3, f"{name}/wal/"):
        file = key.rsplit("/", 1)[1].removesuffix(".gz")
        if not file.endswith(".history") and file[8:24] < first:
            s3.delete_object(Bucket=BUCKET, Key=key)
    say(f"deleted {len(old)} old base backups")


class Metrics(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = "".join(f"# TYPE {k} gauge\n{k} {v}\n" for k, v in STATE.items()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: Any) -> None:
        pass


def run() -> None:
    server = http.server.ThreadingHTTPServer(("0.0.0.0", 8000), Metrics)  # noqa: S104
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=close_segments, daemon=True).start()
    s3, name, timeline, look = client(), "", 0, 0.0
    while True:
        try:
            if not name:
                (name, timeline), look = system(), 0.0
            count = upload_wal(s3, name)
            if count:
                say(f"uploaded {count} WAL files")
            if time.monotonic() >= look:
                # After a restore, the older backups belong to a history that was given up. A new one is due at once
                mine = [b for b in finished(s3) if (b["system"], b["timeline"]) == (name, timeline)]
                last = max((b["finished_at"] for b in mine), default="")
                if not last or datetime.now(UTC) - datetime.fromisoformat(last) > EVERY:
                    make_base(s3, name)
                    prune(s3, name)
                    last = datetime.now(UTC).isoformat()
                STATE["backup_last_success_timestamp"] = datetime.fromisoformat(last).timestamp()
                look = time.monotonic() + 300
        except Exception as error:
            # Tried again. The alert `BackupStale` tells people when it does not recover
            say(f"failed: {type(error).__name__}")
            name = ""
            time.sleep(10)
        time.sleep(5)


def restore(target: Path, at: str | None) -> None:
    s3 = client()
    wanted = datetime.fromisoformat(at).astimezone(UTC) if at else None
    usable = [b for b in finished(s3) if wanted is None or datetime.fromisoformat(b["finished_at"]) <= wanted]
    if not usable:
        sys.exit("there is no base backup from before this time")
    if target.exists() and any(target.iterdir()):
        sys.exit(f"{target} is not empty, and a restore never overwrites data")
    backup = usable[-1]
    say(f"restoring {backup['prefix']}")
    with tempfile.TemporaryDirectory(dir=target.parent.parent) as folder:
        for key in keys(s3, backup["prefix"]):
            s3.download_file(BUCKET, key, f"{folder}/{key.rsplit('/', 1)[1]}")
        Path(folder, "done.json").unlink()
        subprocess.run(["pg_verifybackup", "-n", folder], check=True, stdout=subprocess.DEVNULL)
        target.mkdir(parents=True, exist_ok=True)
        target.chmod(0o700)
        for file, place in (("base.tar.gz", target), ("pg_wal.tar.gz", target / "pg_wal")):
            with tarfile.open(f"{folder}/{file}") as content:
                content.extractall(place, filter="data")
    wal = target.parent.parent / "restored_wal"
    shutil.rmtree(wal, ignore_errors=True)
    wal.mkdir()
    first, count = segment(backup["start_lsn"]), 0
    for key in keys(s3, f"{backup['system']}/wal/"):
        file = key.rsplit("/", 1)[1]
        if ".history" in file or file[8:24] >= first:
            s3.download_file(BUCKET, key, str(wal / file))
            count += 1
    say(f"loaded {count} WAL files")
    # One command for each file. It fails at the end of the archive, which tells PostgreSQL to stop there
    settings = [f"restore_command = 'gunzip -c {wal}/%f.gz > %p'", "recovery_target_action = 'promote'"]
    if wanted:
        settings.append(f"recovery_target_time = '{wanted.isoformat()}'")
    with (target / "postgresql.auto.conf").open("a", encoding="utf-8") as file_:
        file_.write("\n".join(["", *settings, ""]))
    (target / "recovery.signal").touch()
    say("ready. PostgreSQL replays the WAL at its start")


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "base", "list"):
        commands.add_parser(name)
    restoring = commands.add_parser("restore")
    restoring.add_argument("--at")
    restoring.add_argument("target", type=Path)
    given = parser.parse_args()
    if given.command == "run":
        # Docker and Kubernetes stop it this way. A crash message would look like a problem with the backups
        with contextlib.suppress(KeyboardInterrupt):
            run()
        say("stopped")
    elif given.command == "base":
        make_base(client(), system()[0])
    elif given.command == "list":
        for backup in finished(client()):
            print(f"{backup['finished_at']}  {backup['bytes']:>12} bytes  {backup['prefix']}")
    else:
        restore(given.target, given.at)


if __name__ == "__main__":
    main()
