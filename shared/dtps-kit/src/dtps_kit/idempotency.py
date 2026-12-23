"""Idempotent acceptance of requests that create something (Blueprint 6.1)."""

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from fastapi import Header
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from dtps_kit.errors import ApiError


def key_header(idempotency_key: str | None = Header(default=None)) -> str:
    if idempotency_key is None:
        raise ApiError(400, "IDEMPOTENCY_KEY_MISSING", "The Idempotency-Key header is required")
    if not re.fullmatch(r"[\x21-\x7E]{16,128}", idempotency_key):
        raise ApiError(400, "IDEMPOTENCY_KEY_INVALID", "The key must have 16 to 128 printable characters")
    return idempotency_key


def fingerprint(operation: str, payload: Mapping[str, Any]) -> bytes:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(f"{operation}\n{canonical}".encode()).digest()


async def claim(
    connection: AsyncConnection, user: UUID, key: str, digest: bytes, kind: str, resource: UUID, status: int
) -> bool:
    """True when this request is the first. A concurrent request with the same key waits here."""
    return bool(
        await connection.scalar(
            text("""INSERT INTO idempotency_keys
                           (user_id, idempotency_key, request_hash, resource_type, resource_id, response_status)
                    VALUES (:user, :key, :digest, :kind, :resource, :status)
                    ON CONFLICT (user_id, idempotency_key) DO NOTHING RETURNING 1"""),
            {"user": user, "key": key, "digest": digest, "kind": kind, "resource": resource, "status": status},
        )
    )


async def save_response(connection: AsyncConnection, user: UUID, key: str, body: str) -> None:
    await connection.execute(
        text("""UPDATE idempotency_keys SET response_body = CAST(:body AS jsonb)
                 WHERE user_id = :user AND idempotency_key = :key"""),
        {"user": user, "key": key, "body": body},
    )


async def replay(connection: AsyncConnection, user: UUID, key: str, digest: bytes) -> tuple[int, Any, UUID] | None:
    """The stored answer for a known key: status, body, resource. None when the key is new."""
    row = (
        await connection.execute(
            text("""SELECT request_hash, response_status, response_body, resource_id FROM idempotency_keys
                     WHERE user_id = :user AND idempotency_key = :key"""),
            {"user": user, "key": key},
        )
    ).one_or_none()
    if row is None:
        return None
    if bytes(row.request_hash) != digest:
        raise ApiError(422, "IDEMPOTENCY_KEY_REUSED", "Idempotency key was used for a different request")
    return row.response_status, row.response_body, row.resource_id
