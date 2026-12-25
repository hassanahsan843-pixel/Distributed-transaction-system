"""Use cases: note who hears what, deliver emails, and show messages in the application."""

import asyncio
import json
import logging
import smtplib
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any, Protocol
from uuid import UUID

from dtps_kit.context import set_correlation_id
from dtps_kit.db import Database, execute, fetch_all, fetch_one
from dtps_kit.errors import not_found
from dtps_kit.events import Event, publish
from dtps_kit.http import Refused, ServiceClient, UnknownOutcome
from dtps_kit.ids import decode, encode, new_id
from prometheus_client import Counter
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from notification_service.domain import CHOICES, LINKS, MAX_ATTEMPTS, Message, render, retry_after

log = logging.getLogger(__name__)
SENT = Counter("notifications_sent_total", "Delivered messages", ["channel"])
FAILURES = Counter("notification_failures_total", "Failed attempts to send an email", ["outcome"])

EMAIL_WITHIN = timedelta(hours=24)


class PermanentFailure(Exception):
    """The address will never accept this message."""


class Mailer(Protocol):
    async def send(self, message: EmailMessage) -> None: ...


class SmtpMailer:
    def __init__(self, host: str, port: int, starttls: bool) -> None:
        self._host, self._port, self._starttls = host, port, starttls

    async def send(self, message: EmailMessage) -> None:
        await asyncio.to_thread(self._send, message)

    def _send(self, message: EmailMessage) -> None:
        try:
            with smtplib.SMTP(self._host, self._port, timeout=10) as server:
                if self._starttls:
                    server.starttls()
                server.send_message(message)
        except smtplib.SMTPRecipientsRefused as error:
            codes = [code for code, _ in error.recipients.values()]
            if codes and all(500 <= code < 600 for code in codes):
                raise PermanentFailure from error
            raise


async def remember(
    connection: AsyncConnection, event_id: UUID, messages: Sequence[Message], occurred: datetime
) -> None:
    """Part of the transaction that handles the event, so each event creates its messages exactly once.

    A consumer that reads the topics again, or for the first time, must not send emails about the past.
    """
    old = datetime.now(UTC) - occurred > EMAIL_WITHIN
    for message in messages:
        user = decode("usr", message.user_id)
        off = {
            row.channel
            for row in await fetch_all(
                connection,
                """SELECT channel FROM notification_preferences
                    WHERE user_id = :user AND category = :category AND NOT enabled""",
                user=user,
                category=message.category,
            )
        }
        for channel in message.channels:
            if channel in off or (old and channel == "EMAIL"):
                continue
            await execute(
                connection,
                """INSERT INTO notifications (id, event_id, user_id, channel, template, data, status, sent_at)
                   VALUES (:id, :event, :user, :channel, :template, CAST(:data AS jsonb),
                           CASE :channel WHEN 'IN_APP' THEN 'SENT' ELSE 'PENDING' END,
                           CASE :channel WHEN 'IN_APP' THEN now() END)
                   ON CONFLICT DO NOTHING""",
                id=new_id(),
                event=event_id,
                user=user,
                channel=channel,
                template=message.template,
                data=json.dumps(dict(message.data)),
            )


class Notifications:
    def __init__(self, db: Database, identity: ServiceClient, mailer: Mailer, sender: str, public_url: str) -> None:
        self._db, self._identity, self._mailer = db, identity, mailer
        self._sender, self._public_url = sender, public_url.rstrip("/")

    # Delivery. An email can arrive twice if the process dies right after sending. It then has the same Message-ID

    async def _claim(self, limit: int, links: bool) -> Sequence[Row[Any]]:
        """Takes due emails for two minutes. If this process dies, another one takes them afterwards."""
        async with self._db.transaction() as connection:
            return await fetch_all(
                connection,
                f"""UPDATE notifications SET attempts = attempts + 1, next_attempt_at = now() + interval '2 minutes'
                    WHERE id IN (SELECT id FROM notifications WHERE status = 'PENDING' AND next_attempt_at <= now()
                                    {"AND template IN ('verify_email','reset_password')" if links else ""}
                                  ORDER BY next_attempt_at LIMIT :limit FOR UPDATE SKIP LOCKED)
                RETURNING *""",  # noqa: S608  constant text
                limit=limit,
            )

    async def deliver(self, limit: int = 20, links: bool = False) -> int:
        """Sends due emails, all kinds or only those with a link. Returns how many were tried."""
        rows = await self._claim(limit, links)
        await asyncio.gather(*(self._deliver(row) for row in rows))
        return len(rows)

    async def _deliver(self, row: Row[Any]) -> None:
        set_correlation_id(row.id)
        try:
            await self._mailer.send(await self._compose(row))
            outcome, detail = "SENT", None
        except PermanentFailure:
            outcome, detail = "PERMANENT_ERROR", "refused"
        except (UnknownOutcome, Refused, OSError, smtplib.SMTPException) as error:
            outcome, detail = "TRANSIENT_ERROR", type(error).__name__  # the text could contain the address
        final = outcome == "PERMANENT_ERROR" or row.attempts >= MAX_ATTEMPTS
        async with self._db.transaction() as connection:
            await execute(
                connection,
                "INSERT INTO delivery_attempts (notification_id, outcome, detail) VALUES (:id, :outcome, :detail)",
                id=row.id,
                outcome=outcome,
                detail=detail,
            )
            await execute(
                connection,
                """UPDATE notifications SET status = :status, sent_at = CASE :status WHEN 'SENT' THEN now() END,
                          next_attempt_at = now() + make_interval(secs => :wait)
                    WHERE id = :id AND status = 'PENDING'""",
                id=row.id,
                status="SENT" if outcome == "SENT" else "FAILED" if final else "PENDING",
                wait=retry_after(row.attempts),
            )
            if outcome != "SENT" and final:
                user = encode("usr", row.user_id)
                data = {"notification_id": str(row.id), "user_id": user, "template": row.template}
                event = Event(
                    "notification.delivery_failed",
                    "notification-service",
                    "notification",
                    row.id,
                    1,
                    data | {"attempts": row.attempts},
                    None,
                )
                await publish(connection, event)
        if outcome == "SENT":
            SENT.labels("EMAIL").inc()
        else:
            FAILURES.labels(outcome).inc()
            log.warning("email was not sent", extra={"attempt": row.attempts, "error_type": detail, "status": outcome})

    async def _compose(self, row: Row[Any]) -> EmailMessage:
        user = encode("usr", row.user_id)
        try:
            contact = await self._identity.call("GET", f"/internal/v1/users/{user}/contact", "identity:contact")
            data: Mapping[str, Any] = row.data
            if row.template in LINKS:
                purpose, page = LINKS[row.template]
                path = f"/internal/v1/users/{user}/action-tokens"
                made = await self._identity.call("POST", path, "identity:action-token", {"purpose": purpose})
                # Browsers do not send the part after # to servers, so the token stays out of access logs
                data = {**data, "link": f"{self._public_url}/{page}#token={made['token']}"}
        except Refused as error:
            if error.status == 404:
                raise PermanentFailure from error
            raise
        content = render(row.template, data)
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = self._sender, contact["email"], f"DTPS: {content.title}"
        message["Message-ID"] = f"<{row.id}@dtps.local>"
        message.set_content(f"Hello {contact['full_name']},\n\n{content.text}\n\nYour DTPS team\n")
        return message

    # Messages and preferences of the signed-in person

    async def list(self, user: UUID, unread: bool | None, before: UUID | None, limit: int) -> Sequence[Row[Any]]:
        async with self._db.transaction() as connection:
            return await fetch_all(
                connection,
                """SELECT * FROM notifications WHERE user_id = :user AND channel = 'IN_APP'
                      AND (CAST(:before AS uuid) IS NULL OR id < :before)
                      AND (CAST(:unread AS boolean) IS NULL OR (status <> 'READ') = :unread)
                    ORDER BY id DESC LIMIT :limit""",
                user=user,
                before=before,
                unread=unread,
                limit=limit + 1,
            )

    async def read(self, user: UUID, identifier: UUID) -> Row[Any]:
        async with self._db.transaction() as connection:
            row = await fetch_one(
                connection,
                """UPDATE notifications SET status = 'READ'
                    WHERE id = :id AND user_id = :user AND channel = 'IN_APP' RETURNING *""",
                id=identifier,
                user=user,
            )
        if row is None:
            raise not_found()
        return row

    async def preferences(self, user: UUID) -> dict[tuple[str, str], bool]:
        async with self._db.transaction() as connection:
            rows = await fetch_all(
                connection, "SELECT * FROM notification_preferences WHERE user_id = :user", user=user
            )
        return dict.fromkeys(CHOICES, True) | {(r.category, r.channel): r.enabled for r in rows}

    async def set_preferences(self, user: UUID, wanted: Mapping[tuple[str, str], bool]) -> None:
        async with self._db.transaction() as connection:
            for (category, channel), enabled in sorted(wanted.items()):
                await execute(
                    connection,
                    """INSERT INTO notification_preferences (user_id, category, channel, enabled)
                       VALUES (:user, :category, :channel, :enabled)
                       ON CONFLICT (user_id, category, channel) DO UPDATE SET enabled = excluded.enabled""",
                    user=user,
                    category=category,
                    channel=channel,
                    enabled=enabled,
                )
