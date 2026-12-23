"""Use cases: assess a transfer once, assess late what nobody assessed in time, and let people decide."""

import json
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from dtps_kit import audit
from dtps_kit.auth import Principal
from dtps_kit.db import Database, execute, fetch_all, fetch_one
from dtps_kit.errors import conflict, forbidden, not_found
from dtps_kit.events import Event, publish
from dtps_kit.ids import encode, new_id
from prometheus_client import Counter
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from risk_service.domain import FEATURE_VERSION, Features, Rule, evaluate, rules_version

PRODUCER = "risk-service"
DECISIONS = Counter("risk_decisions_total", "Assessments by result", ["kind", "decision"])
RULES_FIRED = Counter("risk_rules_fired_total", "Rules that matched a transfer", ["rule"])
REVIEWS = Counter("risk_review_decisions_total", "Decisions of analysts", ["decision"])
type Kind = Literal["INLINE", "RESCORE"]
_REVIEW = """SELECT r.*, CASE WHEN status IN ('OPEN','ESCALATED') AND expires_at <= now() THEN 'CLOSED' ELSE status END
                    AS shown_status FROM risk_reviews r"""


@dataclass(frozen=True)
class Transfer:
    id: UUID
    source: UUID
    destination: UUID
    amount: Decimal
    created_at: datetime


async def load_features(connection: AsyncConnection, transfer: Transfer) -> Features:
    """Only what happened before the transfer counts, so a later assessment sees the same past."""
    row = (
        await execute(
            connection,
            """SELECT count(*) FILTER (WHERE outgoing AND recent) AS outgoing_1h,
                      count(*) FILTER (WHERE outgoing AND recent AND status = 'REJECTED') AS rejected_1h,
                      coalesce(avg(amount) FILTER (WHERE outgoing AND settled
                               AND created_at > :at - interval '30 days'), 0) AS average_30d,
                      coalesce(bool_or(outgoing AND settled AND destination_account_id = :destination),
                               false) AS known,
                      coalesce(sum(amount) FILTER (WHERE NOT outgoing AND recent AND settled), 0) AS received_1h,
                      coalesce(sum(amount) FILTER (WHERE outgoing AND recent AND NOT refused), 0) AS sent_1h,
                      max(created_at) AS last_activity,
                      count(*) FILTER (WHERE outgoing AND settled) AS history,
                      count(*) FILTER (WHERE outgoing AND settled
                              AND extract(hour FROM created_at) = extract(hour FROM CAST(:at AS timestamptz)))
                              AS same_hour,
                      (SELECT opened_at FROM risk_accounts WHERE account_id = :source) AS opened_at
                 FROM (SELECT *, source_account_id = :source AS outgoing,
                              created_at > :at - interval '1 hour' AS recent,
                              status IN ('POSTED','COMPLETED','REVERSED') AS settled,
                              status IN ('REJECTED','FAILED','CANCELLED','EXPIRED') AS refused
                         FROM risk_transactions
                        WHERE (source_account_id = :source OR destination_account_id = :source)
                          AND transaction_id <> :id AND created_at < :at
                          AND created_at > :at - interval '365 days') t""",
            id=transfer.id,
            source=transfer.source,
            destination=transfer.destination,
            at=transfer.created_at,
        )
    ).one()
    at, last = transfer.created_at, row.last_activity or row.opened_at
    return Features(
        amount=transfer.amount,
        outgoing_1h=row.outgoing_1h + 1,
        rejected_1h=row.rejected_1h,
        average_30d=round(row.average_30d, 4),
        known_recipient=row.known,
        received_1h=row.received_1h,
        sent_1h=row.sent_1h + transfer.amount,
        idle_days=(at - last).days if last else None,
        account_age_days=(at - row.opened_at).days if row.opened_at else None,
        history=row.history,
        same_hour=row.same_hour,
    )


class Risk:
    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    async def _rules(connection: AsyncConnection) -> list[Rule]:
        """The newest version of each rule, if it is enabled."""
        rows = await fetch_all(connection, "SELECT DISTINCT ON (code) * FROM risk_rules ORDER BY code, version DESC")
        return [Rule(r.code, r.version, r.parameters, r.action) for r in rows if r.enabled]

    async def assess(self, transfer: Transfer, kind: Kind = "INLINE") -> Row[Any]:
        """A repeat gets the stored assessment, so the caller can ask again after a lost answer."""
        started = time.perf_counter()

        async def work(connection: AsyncConnection) -> Row[Any]:
            known = "SELECT * FROM risk_assessments WHERE transaction_id = :id AND kind = :kind"
            stored = await fetch_one(connection, known, id=transfer.id, kind=kind)
            if stored:
                return stored
            features, rules = await load_features(connection, transfer), await self._rules(connection)
            decision, reasons = evaluate(features, rules)
            new = await fetch_one(
                connection,
                """INSERT INTO risk_assessments (id, transaction_id, kind, decision, reasons, features, feature_version,
                                                 rules_version, duration_ms)
                   VALUES (:id, :transaction, :kind, :decision, CAST(:reasons AS jsonb), CAST(:features AS jsonb),
                           :feature_version, :rules_version, :duration)
                   ON CONFLICT (transaction_id, kind) DO NOTHING RETURNING *""",
                id=new_id(),
                transaction=transfer.id,
                kind=kind,
                decision=decision,
                reasons=json.dumps(reasons),
                features=json.dumps(features.as_json()),
                feature_version=FEATURE_VERSION,
                rules_version=rules_version(rules),
                duration=round((time.perf_counter() - started) * 1000),
            )
            if new is None:  # the same question at the same moment
                return (await execute(connection, known, id=transfer.id, kind=kind)).one()
            data = {
                "transaction_id": encode("txn", transfer.id),
                "kind": kind,
                "decision": decision,
                "score": None,
                "reasons": reasons,
                "feature_version": FEATURE_VERSION,
                "rules_version": new.rules_version,
                "model_version": None,
            }
            version = 1 if kind == "INLINE" else 2
            await publish(
                connection,
                Event("risk.assessment_completed", PRODUCER, "assessment", transfer.id, version, data, "txn"),
            )
            DECISIONS.labels(kind, decision).inc()
            for reason in reasons:
                RULES_FIRED.labels(reason).inc()
            return new

        return await self._db.run(work)

    async def rescore(self, limit: int = 100) -> int:
        """Assesses transfers that were decided without this service, because it did not answer in time (FR-08.6)."""
        async with self._db.transaction() as connection:
            rows = await fetch_all(
                connection,
                """SELECT * FROM risk_transactions t WHERE type = 'TRANSFER'
                      AND created_at BETWEEN now() - interval '7 days' AND now() - interval '1 minute'
                      AND status NOT IN ('PENDING','REJECTED','FAILED','CANCELLED','EXPIRED')
                      AND NOT EXISTS (SELECT 1 FROM risk_assessments a WHERE a.transaction_id = t.transaction_id)
                    ORDER BY created_at LIMIT :limit""",
                limit=limit,
            )
        for r in rows:
            transfer = Transfer(r.transaction_id, r.source_account_id, r.destination_account_id, r.amount, r.created_at)
            await self.assess(transfer, "RESCORE")
        return len(rows)

    # Reviews

    async def reviews(self, status: str | None, before: UUID | None, limit: int) -> Sequence[Row[Any]]:
        async with self._db.transaction() as connection:
            return await fetch_all(
                connection,
                f"""SELECT * FROM ({_REVIEW}) q WHERE (CAST(:status AS text) IS NULL OR shown_status = :status)
                       AND (CAST(:before AS uuid) IS NULL OR id < :before) ORDER BY id DESC LIMIT :limit""",  # noqa: S608  constant text
                status=status,
                before=before,
                limit=limit + 1,
            )

    async def review(self, identifier: UUID) -> tuple[Row[Any], Row[Any] | None, Sequence[Row[Any]]]:
        """The case, its newest assessment, and what the source account did before."""
        async with self._db.transaction() as connection:
            found = await fetch_one(connection, f"{_REVIEW} WHERE id = :id", id=identifier)
            if found is None:
                raise not_found()
            assessment = await fetch_one(
                connection,
                "SELECT * FROM risk_assessments WHERE transaction_id = :id ORDER BY created_at DESC LIMIT 1",
                id=found.transaction_id,
            )
            recent = await fetch_all(
                connection,
                """SELECT * FROM risk_transactions WHERE transaction_id <> :id AND :source IN
                          (source_account_id, destination_account_id) ORDER BY created_at DESC LIMIT 20""",
                id=found.transaction_id,
                source=UUID(hex=found.transaction_summary["source_account_id"].removeprefix("acc_")),
            )
        return found, assessment, recent

    async def decide(
        self,
        actor: Principal,
        identifier: UUID,
        decision: Literal["APPROVE", "REJECT", "ESCALATE"],
        comment: str,
        ip: str | None,
    ) -> Row[Any]:
        async def work(connection: AsyncConnection) -> Row[Any]:
            await execute(connection, "SELECT 1 FROM risk_reviews WHERE id = :id FOR UPDATE", id=identifier)
            found = await fetch_one(connection, f"{_REVIEW} WHERE id = :id", id=identifier)
            if found is None:
                raise not_found()
            if found.shown_status not in {"OPEN", "ESCALATED"}:
                raise conflict("INVALID_STATUS", f"The review is {found.shown_status}")
            if decision == "ESCALATE" and found.status == "ESCALATED":
                raise conflict("INVALID_STATUS", "The review is already escalated")
            if found.escalated_by == actor.uid:
                raise forbidden("Another analyst must decide a case that you escalated")
            await execute(
                connection,
                """UPDATE risk_reviews
                      SET status = :status, comment = :comment, version = version + 1,
                          escalated_by = CASE WHEN :escalate THEN :by ELSE escalated_by END,
                          decided_by = CASE WHEN :escalate THEN NULL ELSE CAST(:by AS uuid) END,
                          decided_at = CASE WHEN :escalate THEN NULL ELSE now() END
                    WHERE id = :id""",
                status={"APPROVE": "APPROVED", "REJECT": "REJECTED", "ESCALATE": "ESCALATED"}[decision],
                comment=comment,
                escalate=decision == "ESCALATE",
                by=actor.uid,
                id=identifier,
            )
            transaction = encode("txn", found.transaction_id)
            if decision != "ESCALATE":
                data = {
                    "review_id": str(identifier),
                    "transaction_id": transaction,
                    "decision": decision,
                    "decided_by": encode("usr", actor.uid),
                }
                await publish(
                    connection,
                    Event(
                        "risk.review_decided",
                        PRODUCER,
                        "review",
                        identifier,
                        found.version + 1,
                        data,
                        None,
                        key=found.transaction_id,
                    ),
                )
            await audit.record(
                connection,
                PRODUCER,
                actor,
                f"risk.{decision.lower()}",
                "transaction",
                found.transaction_id,
                reason=comment,
                source_ip=ip,
                details={"review_id": str(identifier)},
            )
            return (await execute(connection, f"{_REVIEW} WHERE id = :id", id=identifier)).one()

        decided = await self._db.run(work)
        REVIEWS.labels(decision).inc()
        return decided

    async def clean(self) -> int:
        """Removes what no rule looks at any more. Assessments stay, because they explain decisions."""
        async with self._db.transaction() as connection:
            done = await execute(
                connection,
                """DELETE FROM risk_transactions WHERE transaction_id IN
                          (SELECT transaction_id FROM risk_transactions WHERE created_at < :before LIMIT 1000)""",
                before=datetime.now(UTC) - timedelta(days=400),
            )
        return done.rowcount
