"""Audit events, stored in the same transaction as the action they describe (FR-13)."""

from typing import Any, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

from dtps_kit.auth import Principal
from dtps_kit.events import Event, publish
from dtps_kit.ids import encode, new_id

PREFIXES = {"user": "usr", "account": "acc", "transaction": "txn", "journal": "jrn", "approval": "apr"}


async def record(
    connection: AsyncConnection,
    producer: str,
    actor: Principal | None,
    action: str,
    target_type: str | None = None,
    target_id: UUID | None = None,
    outcome: Literal["SUCCESS", "DENIED", "FAILURE"] = "SUCCESS",
    reason: str | None = None,
    source_ip: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    known = actor is not None and (actor.user_id or actor.service)
    identifier = new_id()
    data = {
        "actor_type": actor.kind if actor and known else "ANONYMOUS",
        "actor_id": encode("usr", actor.user_id) if actor and actor.user_id else actor and actor.service,
        "actor_roles": sorted(actor.roles) if actor else [],
        "action": action,
        "target_type": target_type,
        "target_id": encode(PREFIXES[target_type], target_id)
        if target_id and target_type in PREFIXES
        else target_id and str(target_id),
        "outcome": outcome,
        "reason": reason,
        "source_ip": source_ip,
        "details": details or {},
    }
    await publish(
        connection,
        Event("audit.recorded", producer, "audit", identifier, 0, data, None, key=target_id or identifier),
    )
