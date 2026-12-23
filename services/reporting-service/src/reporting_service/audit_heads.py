"""Keeps the heads of the audit chains outside the database, once a day.

Somebody who controls the database could rewrite a chain and its head, and it would look correct again. They cannot
change the copies as well, because the storage has other credentials.
"""

import json
from datetime import UTC, datetime
from typing import Final

from dtps_kit.db import Database, fetch_all, fetch_one

from reporting_service.audit_log import Broken
from reporting_service.documents import Files

BUCKET: Final = "dtps-audit"


async def export(database: Database, files: Files) -> int:
    """Never replaces the copy of a day."""
    now = datetime.now(UTC)
    key = f"heads/{now:%Y-%m-%d}.json"
    if key in await files.keys(BUCKET, key):
        return 0
    async with database.transaction() as connection:
        heads = await fetch_all(connection, "SELECT * FROM audit.chain_heads ORDER BY chain_id")
    if not heads:
        return 0
    found = [{"chain": h.chain_id, "seq": h.last_seq, "hash": bytes(h.last_hash).hex()} for h in heads]
    content = json.dumps({"exported_at": now.isoformat(), "heads": found}).encode()
    await files.put(BUCKET, key, content, "application/json")
    return 1


async def compare(database: Database, files: Files) -> tuple[int, list[Broken]]:
    """Number of copies, and every head that the database no longer contains."""
    broken = []
    keys = await files.keys(BUCKET, "heads/")
    for key in keys:
        heads = json.loads(await files.get(BUCKET, key))["heads"]
        async with database.transaction() as connection:
            for head in heads:
                row = await fetch_one(
                    connection,
                    "SELECT hash FROM audit.audit_logs WHERE chain_id = :chain AND seq = :seq",
                    chain=head["chain"],
                    seq=head["seq"],
                )
                if row is None or bytes(row.hash).hex() != head["hash"]:
                    broken.append(Broken(head["chain"], head["seq"], f"differs from the copy {key}"))
    return len(keys), broken
