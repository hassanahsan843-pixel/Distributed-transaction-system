"""The workflow of a transaction (Blueprint 6.6).

Every step is: call another service with no database transaction open, then save the result together with the new
status and its event. A crash between the two repeats the call, which each service recognises by the transaction ID.
Posting is the pivot. After it was attempted, only a definite answer of the ledger decides (BR-18).
"""

import asyncio
import contextlib
import logging
import os
import random
import socket
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from dtps_kit.context import set_correlation_id
from dtps_kit.db import BACKGROUND, PATIENCE, Database, execute, fetch_all, fetch_one
from dtps_kit.failpoints import failpoint
from dtps_kit.http import Refused, ServiceClient, UnknownOutcome
from dtps_kit.ids import decode, encode
from dtps_kit.money import Money
from dtps_kit.tracing import continued
from prometheus_client import Counter, Gauge, Histogram
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from transaction_service.domain import (
    FALLBACK_AMOUNT,
    FALLBACK_DAILY,
    GIVE_UP_AFTER,
    HOLD_SECONDS,
    REVIEW_HOLD_SECONDS,
    REVIEW_WITHIN,
    SYSTEM_ACCOUNTS,
)
from transaction_service.store import (
    LostRace,
    assessed,
    change_status,
    debits_system,
    release_limits,
    reserve_limit,
)

log = logging.getLogger(__name__)
STEPS = Counter("saga_steps_total", "Steps by result", ["step", "result"])
STEP_TIME = Histogram(
    "saga_step_seconds", "Time of a step", ["step"], buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5)
)
TOTAL_TIME = Histogram(
    "transaction_completion_seconds",
    "Time from acceptance to completion",
    ["type"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 10, 30, 60),
)
RECOVERED = Counter("saga_recovered_total", "Workflows taken over after a lease ran out")
CRITICAL = Counter("saga_already_captured_total", "Compensation found posted money. Always a defect")
ACTIVE = Gauge("saga_active", "Workflows in progress in this process")
FALLBACKS = Counter("risk_fallback_total", "Transfers decided without the Risk Service", ["decision"])
for _decision in ("APPROVE", "REVIEW"):
    FALLBACKS.labels(_decision)  # start at zero, otherwise the first one would not count as an increase
LEASE = 30.0

Next = Literal["VALIDATE", "RISK", "RESERVE", "AWAIT_REVIEW", "POST", "FINALISE", "COMPENSATE", "DONE"]


@dataclass
class Saga:
    transaction: Any
    step: str
    version: int
    attempts: int
    context: Mapping[str, Any]
    lease_ends: float


class NotNow(Exception):
    """No definite answer. The step is repeated later."""


class Clients:
    """The services that the workflow calls. Timeouts and attempts: C4 section 5.1."""

    def __init__(self, account: ServiceClient, ledger: ServiceClient, risk: ServiceClient) -> None:
        self._account, self._ledger, self._risk = account, ledger, risk

    @staticmethod
    async def _ask(call: Awaitable[Any]) -> Any:
        try:
            return await call
        except UnknownOutcome as error:
            raise NotNow(str(error)) from error
        except Refused as error:
            # A refusal by status code is a mistake in configuration or code, never a decision about money
            log.exception("another service refused a command", extra={"status": error.status, "code": error.code})
            raise NotNow(str(error)) from error

    async def validate(
        self, kind: str, by: UUID, source: UUID | None, destination: UUID | None, money: Money
    ) -> dict[str, Any]:
        body = {
            "transaction_type": kind,
            "initiated_by": encode("usr", by),
            "source_account_id": encode("acc", source) if source and source not in SYSTEM_ACCOUNTS else None,
            "destination_account_id": encode("acc", destination)
            if destination and destination not in SYSTEM_ACCOUNTS
            else None,
            "amount": str(money),
            "currency": money.currency,
        }
        path = "/internal/v1/accounts/validate-transfer"
        return dict(await self._ask(self._account.call("POST", path, "account:validate", body, within=1, attempts=3)))

    async def assess(self, row: Any) -> dict[str, Any]:
        body = {
            "transaction_id": encode("txn", row.id),
            "source_account_id": encode("acc", row.source_account_id),
            "destination_account_id": encode("acc", row.destination_account_id),
            "amount": str(Money(row.amount, row.currency)),
            "currency": row.currency,
            "created_at": row.created_at.isoformat(),
        }
        call = self._risk.call("POST", "/internal/v1/assessments", "risk:assess", body, within=0.5, attempts=2)
        return dict(await self._ask(call))

    async def hold(self, row: Any, seconds: int) -> str:
        body = {
            "transaction_id": encode("txn", row.id),
            "transaction_type": row.type,
            "account_id": encode("acc", row.source_account_id),
            "amount": str(Money(row.amount, row.currency)),
            "currency": row.currency,
            "ttl_seconds": seconds,
        }
        answer = await self._ask(self._ledger.call("POST", "/internal/v1/holds", "ledger:hold", body, attempts=3))
        return str(answer["result"])

    async def release(self, row: Any) -> str:
        body = {
            "account_id": encode("acc", row.source_account_id),
            "amount": str(Money(row.amount, row.currency)),
            "currency": row.currency,
        }
        path = f"/internal/v1/holds/{encode('txn', row.id)}/release"
        try:
            answer = await self._ledger.call("POST", path, "ledger:hold", body, attempts=3)
        except UnknownOutcome as error:
            raise NotNow(str(error)) from error
        except Refused as error:
            if error.status == 404:
                return "RELEASED"  # the ledger does not know the account, so nothing can be held on it
            raise NotNow(str(error)) from error
        return str(answer["result"])

    async def post(self, row: Any, reverses_journal: UUID | None) -> dict[str, Any]:
        body = {
            "transaction_id": encode("txn", row.id),
            "journal_type": row.type,
            "debit_account_id": encode("acc", row.source_account_id),
            "credit_account_id": encode("acc", row.destination_account_id),
            "amount": str(Money(row.amount, row.currency)),
            "currency": row.currency,
            "reverses_journal_id": encode("jrn", reverses_journal) if reverses_journal else None,
            "correlation_id": str(row.correlation_id),
            "description": row.description,
        }
        return dict(
            await self._ask(self._ledger.call("POST", "/internal/v1/journals", "ledger:post", body, attempts=3))
        )


class Orchestrator:
    """Runs one workflow from its saved step as far as it goes."""

    def __init__(self, db: Database, clients: Clients) -> None:
        self._db, self._clients = db, clients
        self._steps: dict[str, Callable[[Saga], Awaitable[None]]] = {
            "START": self._start,
            "VALIDATE": self._validate,
            "RISK": self._risk,
            "RESERVE": self._reserve,
            "POST": self._post,
            "FINALISE": self._finalise,
            "COMPENSATE": self._compensate,
        }

    async def run(self, saga: Saga, stop: asyncio.Event) -> None:
        while saga.step in self._steps and saga.lease_ends - time.monotonic() > 10 and not stop.is_set():
            step = saga.step
            started = time.perf_counter()
            try:
                await self._steps[step](saga)
                result = "ok"
            except NotNow as reason:
                result = "retry"
                if not await self._too_late(saga, step):
                    await self.postpone(saga, str(reason))
                    return
            except LostRace:
                STEPS.labels(step, "lost_race").inc()
                return  # another worker or a cancellation was faster, and its result counts
            finally:
                STEP_TIME.labels(step).observe(time.perf_counter() - started)
            STEPS.labels(step, result).inc()
            failpoint(f"saga.after_{step.lower()}")
        if saga.step in self._steps:
            await self.postpone(saga, None)

    # Saving

    async def _advance(
        self,
        connection: AsyncConnection,
        saga: Saga,
        step: Next,
        status: str = "RUNNING",
        post_attempted: bool = False,
    ) -> None:
        """Saves the next step if this worker still owns the workflow."""
        saved = await fetch_one(
            connection,
            """UPDATE saga_instances
                  SET step = :step, status = :status, attempts = 0, last_error = NULL, updated_at = now(),
                      post_attempted = post_attempted OR :attempted, version = version + 1,
                      locked_until = CASE WHEN :done THEN NULL ELSE now() + make_interval(secs => :lease) END
                WHERE transaction_id = :id AND version = :version RETURNING version""",
            step=step,
            status=status,
            attempted=post_attempted,
            done=step in {"DONE", "AWAIT_REVIEW"},
            lease=LEASE,
            id=saga.transaction.id,
            version=saga.version,
        )
        if saved is None:
            raise LostRace("the lease was taken over")

    async def _save(
        self, saga: Saga, step: Next, work: Callable[[AsyncConnection], Awaitable[Any]], **saving: Any
    ) -> None:
        """One database transaction: the change of the transaction row first, then the workflow."""

        async def unit(connection: AsyncConnection) -> Any:
            row = await work(connection)
            await self._advance(connection, saga, step, **saving)
            return row

        started = time.monotonic()
        row = await self._db.run(unit)
        saga.transaction = row or saga.transaction
        saga.step, saga.attempts, saga.version = step, 0, saga.version + 1
        saga.lease_ends = started + LEASE

    async def _refuse(
        self, saga: Saga, status: Literal["REJECTED", "FAILED"], reason: str, hold_possible: bool
    ) -> None:
        """Ends the transaction. The limit is given back at once, a possible hold in the next step."""

        async def work(connection: AsyncConnection) -> Any:
            row = await change_status(connection, await self._begun(connection, saga), status, reason)
            await release_limits(connection, row.id)
            return row

        if hold_possible:
            await self._save(saga, "COMPENSATE", work, status="COMPENSATING")
        else:
            await self._save(saga, "DONE", work, status="COMPENSATED")

    async def _too_late(self, saga: Saga, step: str) -> bool:
        """Before the posting, a workflow may give up. Afterwards it repeats without limit."""
        if step not in {"VALIDATE", "RESERVE"} or datetime.now(UTC) - saga.transaction.created_at < GIVE_UP_AFTER:
            return False
        await self._refuse(saga, "FAILED", "DEPENDENCY_UNAVAILABLE", hold_possible=step == "RESERVE")
        return True

    async def postpone(self, saga: Saga, reason: str | None) -> None:
        delay = random.uniform(0, min(60, 0.5 * 2 ** min(saga.attempts, 10))) if reason else 0  # noqa: S311
        async with self._db.transaction() as connection:
            await execute(
                connection,
                """UPDATE saga_instances
                      SET attempts = attempts + :failed, last_error = :reason, locked_until = NULL, locked_by = NULL,
                          next_attempt_at = now() + make_interval(secs => :delay), version = version + 1,
                          updated_at = now()
                    WHERE transaction_id = :id AND version = :version""",
                failed=1 if reason else 0,
                reason=reason and reason[:500],
                delay=delay,
                id=saga.transaction.id,
                version=saga.version,
            )

    # Steps

    @staticmethod
    async def _begun(connection: AsyncConnection, saga: Saga) -> Any:
        """A transaction that was only accepted so far begins in the same unit of work as its next status."""
        row = saga.transaction
        return await change_status(connection, row, "VALIDATING") if row.status == "PENDING" else row

    async def _start(self, saga: Saga) -> None:
        """Usually the first check answers at once, and its result is saved together with the start."""
        try:
            await self._validate(saga)
        except NotNow:
            await self._save(saga, "VALIDATE", lambda c: self._begun(c, saga))
            raise

    async def _validate(self, saga: Saga) -> None:
        row = saga.transaction
        money = Money(row.amount, row.currency)
        answer = await self._clients.validate(
            row.type, row.initiated_by, row.source_account_id, row.destination_account_id, money
        )
        failpoint("saga.before_save_validate")
        if answer["result"] != "VALID":
            await self._refuse(saga, "REJECTED", answer["result"], hold_possible=False)
            return
        owners: dict[str, Any] = {
            name: decode("usr", answer[name]) if answer[name] else None
            for name in ("source_owner_id", "destination_owner_id")
        }

        async def work(connection: AsyncConnection) -> Any:
            changed = await change_status(connection, await self._begun(connection, saga), "RISK_CHECK", **owners)
            if row.type == "TRANSFER" and not await reserve_limit(
                connection, "DAILY", row, Decimal(answer["daily_limit"])
            ):
                raise LimitExceeded
            return changed

        try:
            await self._save(saga, "RISK", work)
        except LimitExceeded:
            await self._refuse(saga, "REJECTED", "LIMIT_EXCEEDED", hold_possible=False)

    async def _risk(self, saga: Saga) -> None:
        row = saga.transaction
        if row.type != "TRANSFER":  # started by staff, with a second person where it matters
            await self._save(saga, "RESERVE", lambda c: change_status(c, row, "PROCESSING", risk_mode="SKIPPED"))
            return
        try:
            answer = await self._clients.assess(row)
        except NotNow:
            # Silence is neither an approval nor a refusal (BR-19)
            await self._decide_alone(saga)
            return
        failpoint("saga.before_save_risk")
        found = {"risk_mode": answer["mode"], "risk_decision": answer["result"], "risk_score": answer["score"]}
        match answer["result"]:
            case "APPROVE":
                await self._save(saga, "RESERVE", lambda c: change_status(c, row, "PROCESSING", **found))
            case "REVIEW":
                await self._save(saga, "RESERVE", lambda c: assessed(c, row, **found))
            case _:

                async def refuse(connection: AsyncConnection) -> Any:
                    changed = await change_status(connection, row, "REJECTED", "RISK_REJECTED", **found)
                    await release_limits(connection, row.id)
                    return changed

                await self._save(saga, "DONE", refuse, status="COMPENSATED")

    async def _decide_alone(self, saga: Saga) -> None:
        """The policy without the Risk Service (FR-08.6): small, to a known recipient, and little of it each day."""
        row = saga.transaction

        async def approve(connection: AsyncConnection) -> Any:
            known = await fetch_one(
                connection,
                """SELECT 1 AS one FROM transactions WHERE source_account_id = :source AND type = 'TRANSFER'
                      AND destination_account_id = :destination AND status = 'COMPLETED' LIMIT 1""",
                source=row.source_account_id,
                destination=row.destination_account_id,
            )
            if row.amount > FALLBACK_AMOUNT or known is None:
                raise LimitExceeded
            changed = await change_status(connection, row, "PROCESSING", risk_mode="FALLBACK", risk_decision="APPROVE")
            if not await reserve_limit(connection, "RISK_FALLBACK", row, FALLBACK_DAILY):
                raise LimitExceeded
            return changed

        try:
            await self._save(saga, "RESERVE", approve)
            decision = "APPROVE"
        except LimitExceeded:
            await self._save(saga, "RESERVE", lambda c: assessed(c, row, risk_mode="FALLBACK", risk_decision="REVIEW"))
            decision = "REVIEW"
        FALLBACKS.labels(decision).inc()

    async def _reserve(self, saga: Saga) -> None:
        row = saga.transaction
        review = row.status == "RISK_CHECK"
        # A system account has no balance to protect, so its money is not reserved
        result = (
            "ACTIVE"
            if debits_system(row)
            else await self._clients.hold(row, REVIEW_HOLD_SECONDS if review else HOLD_SECONDS)
        )
        failpoint("saga.before_save_reserve")
        if review and result == "ACTIVE":
            until = datetime.now(UTC) + REVIEW_WITHIN
            await self._save(
                saga,
                "AWAIT_REVIEW",
                lambda c: change_status(c, row, "UNDER_REVIEW", expires_at=until),
                status="WAITING",
            )
            return
        match result:
            case "ACTIVE":
                await self._save(saga, "POST", _nothing, post_attempted=True)
            case "INSUFFICIENT_FUNDS" | "ACCOUNT_NOT_ACTIVE":
                await self._refuse(saga, "REJECTED", result, hold_possible=True)
            case "HOLD_CLOSED":
                await self._refuse(saga, "FAILED", "HOLD_EXPIRED", hold_possible=True)
            case _:
                await self._ledger_disagrees(saga, result)

    async def _post(self, saga: Saga) -> None:
        reverses = await self._reversed_journal(saga.transaction)
        failpoint("saga.before_post")
        answer = await self._clients.post(saga.transaction, reverses)
        failpoint("saga.after_ledger_post")
        match answer["result"]:
            case "POSTED":
                values: dict[str, Any] = {
                    "journal_id": decode("jrn", answer["journal_id"]),
                    "posted_at": datetime.fromisoformat(answer["posted_at"]),
                }
                if saga.transaction.reverses_transaction_id:  # the original has to be locked first
                    await self._save(saga, "FINALISE", lambda c: change_status(c, saga.transaction, "POSTED", **values))
                    return

                async def complete(connection: AsyncConnection) -> Any:
                    row = await change_status(connection, saga.transaction, "POSTED", **values)
                    return await change_status(connection, row, "COMPLETED", completed_at=datetime.now(UTC))

                await self._save(saga, "DONE", complete, status="COMPLETED")
                self._completed(saga)
            case "INSUFFICIENT_FUNDS" | "ACCOUNT_NOT_ACTIVE" | "DESTINATION_UNAVAILABLE" as reason:
                await self._refuse(saga, "REJECTED", reason, hold_possible=True)
            case "HOLD_NOT_ACTIVE":
                await self._refuse(saga, "FAILED", "HOLD_EXPIRED", hold_possible=True)
            case other:
                await self._ledger_disagrees(saga, other)

    async def _ledger_disagrees(self, saga: Saga, result: str) -> None:
        log.error("the ledger refused a command", extra={"transaction_id": saga.transaction.id, "result": result})
        await self._refuse(saga, "FAILED", "LEDGER_REJECTED", hold_possible=True)

    async def _reversed_journal(self, row: Any) -> UUID | None:
        if row.reverses_transaction_id is None:
            return None
        async with self._db.transaction() as connection:
            original = await fetch_one(
                connection, "SELECT journal_id FROM transactions WHERE id = :id", id=row.reverses_transaction_id
            )
        return original.journal_id if original else None

    async def _finalise(self, saga: Saga) -> None:
        row = saga.transaction

        async def work(connection: AsyncConnection) -> Any:
            if row.reverses_transaction_id:
                original = await fetch_one(
                    connection, "SELECT * FROM transactions WHERE id = :id FOR UPDATE", id=row.reverses_transaction_id
                )
                await change_status(connection, original, "REVERSED")
            return await change_status(connection, row, "COMPLETED", completed_at=datetime.now(UTC))

        await self._save(saga, "DONE", work, status="COMPLETED")
        self._completed(saga)

    @staticmethod
    def _completed(saga: Saga) -> None:
        row = saga.transaction
        TOTAL_TIME.labels(row.type).observe((datetime.now(UTC) - row.created_at).total_seconds())

    async def _compensate(self, saga: Saga) -> None:
        result = await self._clients.release(saga.transaction)
        failpoint("saga.before_save_compensate")
        if result == "ALREADY_CAPTURED":
            CRITICAL.inc()
            log.critical("refused transaction has a journal", extra={"transaction_id": saga.transaction.id})
        await self._save(saga, "DONE", _nothing, status="COMPENSATED")


class LimitExceeded(Exception):
    """Leaves the unit of work, so that the reservation is rolled back."""


async def _nothing(_: AsyncConnection) -> None:
    return None


class Worker:
    """Claims due workflows and runs many at once. Several workers can share one database."""

    def __init__(self, db: Database, orchestrator: Orchestrator, concurrency: int, poll: float = 0.2) -> None:
        self._db, self._orchestrator = db, orchestrator
        self._concurrency, self._poll = concurrency, poll
        self._name = f"{socket.gethostname()}:{os.getpid()}:{id(self):x}"
        self.wake = asyncio.Event()

    async def claim(self, limit: int) -> list[Saga]:
        started = time.monotonic()

        async def work(connection: AsyncConnection) -> list[tuple[Row[Any], Row[Any]]]:
            claimed = await fetch_all(
                connection,
                """WITH due AS (
                       SELECT id, locked_until FROM saga_instances
                        WHERE status IN ('RUNNING','COMPENSATING') AND next_attempt_at <= now()
                          AND (locked_until IS NULL OR locked_until < now())
                        ORDER BY next_attempt_at LIMIT :limit FOR UPDATE SKIP LOCKED)
                   UPDATE saga_instances s
                      SET locked_by = :name, locked_until = now() + make_interval(secs => :lease),
                          version = s.version + 1, updated_at = now()
                     FROM due WHERE s.id = due.id
                RETURNING s.transaction_id, s.step, s.version, s.attempts, s.context, due.locked_until AS lost""",
                limit=limit,
                name=self._name,
                lease=LEASE,
            )
            if not claimed:
                return []
            rows = await fetch_all(
                connection,
                "SELECT * FROM transactions WHERE id = ANY(:ids)",
                ids=[c.transaction_id for c in claimed],
            )
            by_id = {r.id: r for r in rows}
            return [(c, by_id[c.transaction_id]) for c in claimed]

        found = await self._db.run(work)
        RECOVERED.inc(sum(c.lost is not None for c, _ in found))
        return [Saga(t, c.step, c.version, c.attempts, c.context, started + LEASE) for c, t in found]

    async def _run(self, saga: Saga, stop: asyncio.Event) -> None:
        set_correlation_id(saga.transaction.correlation_id)
        try:
            with ACTIVE.track_inprogress(), continued("saga", saga.context.get("trace", {})):
                await self._orchestrator.run(saga, stop)
        except Exception:
            log.exception("workflow stopped", extra={"transaction_id": saga.transaction.id, "step": saga.step})
            # Repeating a step is safe at every point. Without this, the lease would first have to run out
            with contextlib.suppress(Exception):
                await self._orchestrator.postpone(saga, "unexpected error")

    async def run(self, stop: asyncio.Event) -> None:
        PATIENCE.set(BACKGROUND)  # Also inside the API, where it is a task of its own
        running: set[asyncio.Task[None]] = set()
        stopping = asyncio.create_task(stop.wait())
        try:
            while not stop.is_set():
                self.wake.clear()
                free = self._concurrency - len(running)
                claimed: list[Saga] = []
                if free:
                    try:
                        claimed = await self.claim(free)
                    except Exception:
                        log.exception("no workflow could be claimed")
                        await asyncio.sleep(1)
                for saga in claimed:
                    running.add(asyncio.create_task(self._run(saga, stop)))
                if claimed and len(running) < self._concurrency:
                    continue
                waking = asyncio.create_task(self.wake.wait())
                # When all places are taken, only a finished workflow makes room
                await asyncio.wait(
                    {stopping, waking, *running} if free else {stopping, *running},
                    timeout=self._poll,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                waking.cancel()
                running = {task for task in running if not task.done()}
        finally:
            stopping.cancel()
            if running:
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(20):
                        await asyncio.gather(*running, return_exceptions=True)
