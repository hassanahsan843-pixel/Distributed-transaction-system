"""HTTP routes of notifications. Contract: shared/api-contracts/notification.yaml."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from dtps_kit.auth import Principal, requires
from dtps_kit.ids import TransactionId, decode
from dtps_kit.service import Resources, resources_of
from dtps_kit.web import Body, Limit, Page, page, uuid_cursor
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from notification_service.application import Notifications
from notification_service.domain import render

router = APIRouter(prefix="/api/v1")


class Notification(BaseModel):
    id: UUID
    template: str
    title: str
    text: str
    transaction_id: TransactionId | None
    read: bool
    created_at: datetime

    @classmethod
    def of(cls, row: Any) -> Self:
        content, transaction = render(row.template, row.data), row.data.get("transaction_id")
        return cls(
            id=row.id,
            template=row.template,
            title=content.title,
            text=content.text,
            transaction_id=decode("txn", transaction) if transaction else None,
            read=row.status == "READ",
            created_at=row.created_at,
        )


class Preference(Body):
    category: Literal["TRANSACTIONS", "INCOMING_FUNDS"]
    channel: Literal["EMAIL", "IN_APP"]
    enabled: bool


class Preferences(Body):
    items: Annotated[list[Preference], Field(max_length=4)]

    @classmethod
    def of(cls, known: dict[tuple[str, str], bool]) -> Self:
        return cls.model_validate(
            {"items": [{"category": c, "channel": n, "enabled": e} for (c, n), e in known.items()]}
        )


def use_cases(resources: Annotated[Resources, Depends(resources_of)]) -> Notifications:
    return resources.extra["notifications"]  # type: ignore[no-any-return]


Cases = Annotated[Notifications, Depends(use_cases)]
Myself = Annotated[Principal, Depends(requires("self"))]


@router.get("/notifications")
async def list_notifications(
    me: Myself,
    cases: Cases,
    before: Annotated[UUID | None, Depends(uuid_cursor)],
    unread: bool | None = None,
    limit: Limit = 50,
) -> Page[Notification]:
    return page(await cases.list(me.uid, unread, before, limit), limit, Notification.of)


@router.post("/notifications/{notification_id}/read")
async def read(notification_id: UUID, me: Myself, cases: Cases) -> Notification:
    return Notification.of(await cases.read(me.uid, notification_id))


@router.get("/notification-preferences")
async def preferences(me: Myself, cases: Cases) -> Preferences:
    return Preferences.of(await cases.preferences(me.uid))


@router.put("/notification-preferences")
async def set_preferences(body: Preferences, me: Myself, cases: Cases) -> Preferences:
    await cases.set_preferences(me.uid, {(p.category, p.channel): p.enabled for p in body.items})
    return Preferences.of(await cases.preferences(me.uid))
