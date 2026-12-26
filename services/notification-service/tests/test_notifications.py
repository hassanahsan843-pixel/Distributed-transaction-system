"""Who is told what, delivery with an unreliable mail server, and preferences (FR-10, FS-08)."""

import asyncio
import json
import smtplib
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
import pytest
from dtps_kit.events import timestamp
from dtps_kit.ids import encode, new_id
from notification_service.application import PermanentFailure
from notification_service.domain import TEMPLATES, messages, render, retry_after
from notification_service.main import service
from notification_service.messaging import EVENTS, SECURITY, SUBSCRIPTION
from support import Running, running, signed_in

SCHEMAS = Path(__file__).resolve().parents[3] / "shared/event-schemas"
ANA, BEN = new_id(), new_id()


def example(name: str, version: int = 1, **data: Any) -> dict[str, Any]:
    found: dict[str, Any] = json.loads((SCHEMAS / name / "v1.json").read_text("utf-8"))["examples"][0]
    return found | {
        "event_id": encode("evt", new_id()),
        "occurred_at": timestamp(datetime.now(UTC)),
        "aggregate_version": version,
        "data": found["data"] | data,
    }


def transfer(name: str, **data: Any) -> dict[str, Any]:
    owners: dict[str, Any] = {"source_owner_id": encode("usr", ANA), "destination_owner_id": encode("usr", BEN)}
    return example(f"transaction.{name}", **owners | data)


class FakeMailer:
    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []
        self.failure: Exception | None = None

    async def send(self, message: EmailMessage) -> None:
        if self.failure:
            raise self.failure
        self.sent.append(message)


class Identity(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.down = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("identity is down")
        path = request.url.path
        if path.endswith("/service-token"):
            return httpx.Response(200, json={"access_token": "t", "expires_in": 300})
        if path.endswith("/action-tokens"):
            return httpx.Response(201, json={"token": "one-time-token", "expires_at": "2026-12-23T10:00:00Z"})
        user = path.split("/")[-2]
        if user not in {encode("usr", ANA), encode("usr", BEN)}:
            return httpx.Response(404, json={"code": "NOT_FOUND"})
        return httpx.Response(200, json={"email": f"{user[-6:]}@example.com", "full_name": "Ana Lopez"})


class App:
    def __init__(self, running: Running, mailer: FakeMailer, identity: Identity) -> None:
        self.running, self.mailer, self.identity = running, mailer, identity
        self.cases = running.resources.extra["notifications"]

    async def get(self, path: str, user: uuid.UUID = ANA, **params: Any) -> Any:
        response = await self.running.http.get(
            f"/api/v1/{path}", params=params, headers=signed_in("CUSTOMER", user=user)
        )
        assert response.status_code == 200, response.text
        return response.json()

    async def due_now(self) -> None:
        await self.running.change("UPDATE notifications SET next_attempt_at = now()")


@pytest.fixture
async def app(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[App]:
    mailer, identity = FakeMailer(), Identity()
    monkeypatch.setattr("notification_service.main.SmtpMailer", lambda *_: mailer)
    async with running(service, transport=identity) as started:
        yield App(started, mailer, identity)


def test_every_event_has_a_message_that_can_be_written() -> None:
    """Contract test: the examples of the producers work here."""
    assert set(EVENTS) == set(SUBSCRIPTION.handlers)
    assert set(SECURITY.handlers) == {name for name in EVENTS if name.split(".")[0] in {"user", "session"}}
    assert not set(SECURITY.topics) & set(SUBSCRIPTION.topics)
    used = set()
    for name in EVENTS:
        found = messages(name, example(name)["data"])
        used |= {m.template for m in found}
        for message in found:
            render(message.template, {**message.data, "link": "x"})
    logout = example("session.revoked", reason="LOGOUT")
    assert messages("session.revoked", logout["data"]) == []
    assert used <= set(TEMPLATES)


def test_recipient_does_not_hear_of_failed_attempts() -> None:
    def told(name: str, **data: Any) -> set[tuple[str, str]]:
        return {(m.user_id, m.template) for m in messages(f"transaction.{name}", transfer(name, **data)["data"])}

    ana, ben = encode("usr", ANA), encode("usr", BEN)
    assert told("completed") == {(ana, "transfer_completed"), (ben, "funds_received")}
    assert told("completed", destination_owner_id=ana) == {(ana, "transfer_completed")}
    assert told("completed", type="DEPOSIT", source_owner_id=None) == {(ben, "funds_received")}
    assert told("completed", type="REVERSAL") == set(), "transaction.reversed already says it"
    assert told("reversed") == {(ana, "transaction_reversed"), (ben, "transaction_reversed")}
    for name in ("rejected", "failed", "cancelled", "expired", "under_review"):
        assert {user for user, _ in told(name)} == {ana}, name


def test_waiting_time_grows_to_half_an_hour() -> None:
    assert [retry_after(n) for n in range(1, 9)] == [15, 30, 60, 120, 240, 480, 960, 1800]


@pytest.mark.docker
async def test_event_becomes_one_email_and_one_message(app: App) -> None:
    done = transfer("completed", amount="25.50")
    assert await app.running.receive(done, done) == ["processed", "duplicate"]
    await app.cases.deliver()
    await app.cases.deliver()
    assert len(app.mailer.sent) == 2
    mail = next(m for m in app.mailer.sent if str(m["To"]).startswith(encode("usr", ANA)[-6:]))
    assert mail["Subject"] == "DTPS: Transfer completed"
    assert "Your transfer of 25.50 USD is complete." in mail.get_content()

    (message,) = (await app.get("notifications"))["items"]
    assert (message["title"], message["read"]) == ("Transfer completed", False)
    assert message["transaction_id"] == done["data"]["transaction_id"]
    path = f"/api/v1/notifications/{message['id']}/read"
    assert (await app.running.http.post(path, headers=signed_in("CUSTOMER", user=BEN))).status_code == 404
    read = await app.running.http.post(path, headers=signed_in("CUSTOMER", user=ANA))
    assert read.json()["read"]
    assert (await app.get("notifications", unread=True))["items"] == []
    assert len((await app.get("notifications", unread=False))["items"]) == 1


@pytest.mark.docker
async def test_preferences_apply_except_to_security(app: App) -> None:
    assert all(p["enabled"] for p in (await app.get("notification-preferences"))["items"])
    off = {"items": [{"category": "TRANSACTIONS", "channel": "EMAIL", "enabled": False}]}
    headers = signed_in("CUSTOMER", user=ANA)
    changed = await app.running.http.put("/api/v1/notification-preferences", json=off, headers=headers)
    assert [p["enabled"] for p in changed.json()["items"]] == [False, True, True, True]
    security = {"items": [{"category": "SECURITY", "channel": "EMAIL", "enabled": False}]}
    refused = await app.running.http.put("/api/v1/notification-preferences", json=security, headers=headers)
    assert refused.status_code == 422

    revoked = example("session.revoked", user_id=encode("usr", ANA), reason="PASSWORD_RESET")
    await app.running.receive(transfer("rejected", reason_code="INSUFFICIENT_FUNDS"), revoked)
    await app.cases.deliver()
    assert [m["Subject"] for m in app.mailer.sent] == ["DTPS: You were signed out"]
    assert {m["template"] for m in (await app.get("notifications"))["items"]} == {"transfer_rejected", "sessions_ended"}


@pytest.mark.docker
async def test_old_events_send_no_email(app: App) -> None:
    """A new consumer reads the topics from the start."""
    old = transfer("cancelled", reason_code="CANCELLED_BY_CUSTOMER")
    old["occurred_at"] = timestamp(datetime.now(UTC) - timedelta(hours=25))
    await app.running.receive(old)
    assert await app.cases.deliver() == 0
    assert len((await app.get("notifications"))["items"]) == 1


@pytest.mark.docker
async def test_an_email_with_a_link_does_not_wait_behind_others(app: App) -> None:
    await app.running.receive(*(transfer("completed") for _ in range(30)))
    await app.running.receive(example("user.action_token_requested", user_id=encode("usr", ANA)))
    assert await app.cases.deliver(links=True) == 1
    assert [m["Subject"] for m in app.mailer.sent] == ["DTPS: Confirm your address"]
    assert await app.cases.deliver(limit=100) == 60


@pytest.mark.docker
async def test_link_is_only_in_the_email(app: App) -> None:
    wanted = example("user.action_token_requested", user_id=encode("usr", ANA), purpose="VERIFY_EMAIL")
    await app.running.receive(wanted)
    await app.cases.deliver()
    assert "http://localhost:8080/verify-email#token=one-time-token" in app.mailer.sent[0].get_content()
    stored = await app.running.rows(
        "SELECT CAST(n.* AS text) || coalesce(CAST(d.* AS text), '') AS content "
        "FROM notifications n JOIN delivery_attempts d ON d.notification_id = n.id"
    )
    assert "token" not in "".join(r.content for r in stored)
    assert (await app.get("notifications"))["items"] == []


@pytest.mark.docker
async def test_mail_server_and_identity_fail_and_come_back(app: App) -> None:
    """FS-08"""
    await app.running.receive(transfer("rejected", reason_code="LIMIT_EXCEEDED"))
    app.mailer.failure = ConnectionRefusedError()
    await app.cases.deliver()
    assert await app.cases.deliver() == 0, "the next attempt waits"
    await app.due_now()
    app.mailer.failure, app.identity.down = None, True
    await app.cases.deliver()
    app.identity.down = False
    await app.due_now()
    await app.cases.deliver()
    assert len(app.mailer.sent) == 1
    attempts = await app.running.rows("SELECT outcome, detail FROM delivery_attempts ORDER BY id")
    assert [(a.outcome, a.detail) for a in attempts] == [
        ("TRANSIENT_ERROR", "ConnectionRefusedError"),
        ("TRANSIENT_ERROR", "UnknownOutcome"),
        ("SENT", None),
    ]


@pytest.mark.docker
async def test_gives_up_and_reports_it(app: App) -> None:
    gone = encode("usr", new_id())
    await app.running.receive(
        transfer("rejected", reason_code="LIMIT_EXCEEDED"),
        transfer("rejected", reason_code="LIMIT_EXCEEDED", source_owner_id=gone),
    )
    app.mailer.failure = smtplib.SMTPServerDisconnected()
    for _ in range(9):
        await app.due_now()
        await app.cases.deliver()
    failed = await app.running.events("notification.delivery_failed")
    assert sorted(e["data"]["attempts"] for e in failed) == [1, 8], "an unknown user is hopeless at once"
    app.mailer.failure = PermanentFailure()
    await app.running.receive(transfer("cancelled", reason_code="CANCELLED_BY_CUSTOMER"))
    await app.cases.deliver()
    assert len(await app.running.events("notification.delivery_failed")) == 3


@pytest.mark.docker
async def test_two_senders_share_the_work(app: App) -> None:
    await app.running.receive(*(transfer("cancelled", reason_code="CANCELLED_BY_CUSTOMER") for _ in range(30)))
    assert sum(await asyncio.gather(*(app.cases.deliver(10) for _ in range(4)))) == 30
    assert len({m["Message-ID"] for m in app.mailer.sent}) == len(app.mailer.sent) == 30
