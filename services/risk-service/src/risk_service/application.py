"""Use cases: assess a transfer once, assess late what nobody assessed in time, and let people decide."""

import json
import logging
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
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
from prometheus_client import Counter, Histogram
from risk_features import FEATURE_VERSION, Past, vector
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from risk_service.domain import Decision, Features, Rule, combine, evaluate, microseconds, rules_version
from risk_service.model import Model, Reason
from risk_service.registry import Deployed, Registry

PRODUCER = "risk-service"
DECISIONS = Counter("risk_decisions_total", "Assessments by result", ["kind", "decision"])
RULES_FIRED = Counter("risk_rules_fired_total", "Rules that matched a transfer", ["rule"])
REVIEWS = Counter(
    "risk_review_decisions_total", "Decisions of analysts, and who stopped the transfer", ["decision", "by"]
)
FAILED = Counter("risk_model_failures_total", "Transfers for which the model gave no score")
INFERENCE = Histogram(
    "model_inference_seconds",
    "Time for a score and its reasons",
    buckets=(0.0005, 0.001, 0.002, 0.005, 0.01, 0.02, 0.1),
)
MODEL = "MODEL_SCORE"  # the reason when the score made the decision stricter
log = logging.getLogger(__name__)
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


async def load_past(connection: AsyncConnection, transfer: Transfer) -> Past:
    """Only what happened before the transfer counts, so a later assessment sees the same past.

    Training asks `risk_features.Stream` the same questions. Money is counted in cents, so all sums are exact.
    """
    row = (
        await execute(
            connection,
            """WITH now AS (SELECT CAST(:at AS timestamptz) AS at,
                             date_trunc('hour', CAST(:at AS timestamptz), 'UTC') AS hour),
                 -- Single transfers: the last one to two hours, and the hour in which each longer period begins
                 edges AS (
                    SELECT kind, since, until FROM now, LATERAL (VALUES
                        ('ALL', hour - interval '1 hour', at),
                        ('DAY', at - interval '24 hours' + interval '1 microsecond', hour - interval '23 hours'),
                        ('MONTH', at - interval '720 hours' + interval '1 microsecond', hour - interval '719 hours'),
                        ('YEAR', at - interval '8760 hours' + interval '1 microsecond', hour - interval '8759 hours')
                    ) AS e (kind, since, until)),
                 parts AS (
                    SELECT kind, created_at AS start, 1 AS sent, status = 'REJECTED' AS rejected,
                           CASE WHEN status IN ('REJECTED','FAILED','CANCELLED','EXPIRED') THEN 0
                                ELSE cents END AS value,
                           settled AS paid, settled * cents AS paid_value, settled * cents * cents AS paid_squares
                      FROM edges, LATERAL (
                           SELECT created_at, status, round(amount * 100) AS cents,
                                  CAST(status IN ('POSTED','COMPLETED','REVERSED') AS integer) AS settled
                             FROM risk_transactions
                            WHERE source_account_id = :source AND transaction_id <> :id
                              AND created_at >= edges.since AND created_at < edges.until) AS t
                    UNION ALL
                    SELECT 'ALL', h.hour, sent, false, value, paid, paid_value, paid_squares
                      FROM risk_sent_hours h, now
                     WHERE account_id = :source AND h.hour > at - interval '8760 hours'
                       AND h.hour < now.hour - interval '1 hour')
               SELECT coalesce(sum(sent) FILTER (WHERE last_hour), 0) AS sent_1h,
                      coalesce(sum(sent) FILTER (WHERE last_day), 0) AS sent_24h,
                      count(*) FILTER (WHERE last_hour AND rejected) AS refused_1h,
                      coalesce(sum(value) FILTER (WHERE last_hour), 0) AS value_1h,
                      coalesce(sum(value) FILTER (WHERE last_day), 0) AS value_24h,
                      coalesce(sum(paid) FILTER (WHERE last_month), 0) AS paid_30d,
                      coalesce(sum(paid_value) FILTER (WHERE last_month), 0) AS paid_value_30d,
                      coalesce(sum(paid_squares) FILTER (WHERE last_month), 0) AS paid_squares_30d,
                      coalesce(sum(paid) FILTER (WHERE last_year), 0) AS paid_year,
                      coalesce(sum(paid) FILTER (WHERE last_year AND extract(hour FROM start AT TIME ZONE 'UTC')
                              = extract(hour FROM CAST(:at AS timestamptz) AT TIME ZONE 'UTC')), 0) AS paid_same_hour,
                      EXISTS (SELECT 1 FROM risk_transactions
                               WHERE source_account_id = :source AND destination_account_id = :destination
                                 AND transaction_id <> :id AND created_at < :at
                                 AND created_at > :at - interval '8760 hours'
                                 AND status IN ('POSTED','COMPLETED','REVERSED')) AS known_recipient,
                      (SELECT coalesce(sum(round(amount * 100)), 0) FROM risk_transactions
                        WHERE destination_account_id = :source AND source_account_id <> :source
                          AND transaction_id <> :id AND created_at < :at AND created_at > :at - interval '1 hour'
                          AND status IN ('POSTED','COMPLETED','REVERSED')) AS received_1h,
                      (SELECT count(DISTINCT source_account_id) FROM risk_transactions
                        WHERE destination_account_id = :destination AND transaction_id <> :id AND created_at < :at
                          AND created_at > :at - interval '24 hours'
                          AND status IN ('POSTED','COMPLETED','REVERSED')) AS senders_24h,
                      greatest(
                          (SELECT max(created_at) FROM risk_transactions
                            WHERE source_account_id = :source AND transaction_id <> :id AND created_at < :at
                              AND created_at > :at - interval '8760 hours'),
                          (SELECT max(created_at) FROM risk_transactions
                            WHERE destination_account_id = :source AND transaction_id <> :id AND created_at < :at
                              AND created_at > :at - interval '8760 hours')) AS last_activity,
                      (SELECT opened_at FROM risk_accounts WHERE account_id = :source) AS opened
                 FROM (SELECT parts.*, start > at - interval '1 hour' AS last_hour,
                              start > at - interval '24 hours' AND kind IN ('ALL','DAY') AS last_day,
                              start > at - interval '720 hours' AND kind IN ('ALL','MONTH') AS last_month,
                              kind IN ('ALL','YEAR') AS last_year
                         FROM parts, now) AS t""",
            id=transfer.id,
            source=transfer.source,
            destination=transfer.destination,
            at=transfer.created_at,
        )
    ).one()
    found = row._asdict()
    last, opened, known = (found.pop(name) for name in ("last_activity", "opened", "known_recipient"))
    return Past(
        **{name: int(value) for name, value in found.items()},
        known_recipient=known,
        last_activity=microseconds(last) if last else None,
        opened=microseconds(opened) if opened else None,
    )


@dataclass(frozen=True)
class Verdict:
    model: Model
    score: float
    decision: Decision
    reasons: list[Reason]


def _stopped_by(reasons: Sequence[str]) -> str:
    if not reasons:
        return "fallback"
    return "model" if MODEL in reasons else "rules"


class Risk:
    def __init__(self, db: Database, registry: Registry) -> None:
        self._db, self._registry = db, registry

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
            past, rules = await load_past(connection, transfer), await self._rules(connection)
            deployed = await self._registry.deployed(connection)
            cents, at = int(transfer.amount * 100), microseconds(transfer.created_at)
            features, numbers = Features.of(cents, at, past), vector(cents, at, past)
            decision, reasons = evaluate(features, rules)
            by_rules = decision
            verdict = self._verdict(deployed.active, numbers, by_rules)
            if verdict:
                decision = verdict.decision
                if decision != by_rules:
                    reasons = [*reasons, MODEL]
            new = await fetch_one(
                connection,
                """INSERT INTO risk_assessments (id, transaction_id, kind, decision, score, reasons, features, vector,
                                                 explanation, feature_version, rules_version, model_version,
                                                 duration_ms)
                   VALUES (:id, :transaction, :kind, :decision, CAST(:score AS numeric), CAST(:reasons AS jsonb),
                           CAST(:features AS jsonb), CAST(:vector AS double precision[]), CAST(:explanation AS jsonb),
                           :feature_version, :rules_version, :model_version, :duration)
                   ON CONFLICT (transaction_id, kind) DO NOTHING RETURNING *""",
                id=new_id(),
                transaction=transfer.id,
                kind=kind,
                decision=decision,
                score=round(verdict.score, 5) if verdict else None,
                reasons=json.dumps(reasons),
                features=json.dumps(features.as_json()),
                vector=numbers,
                explanation=json.dumps([asdict(reason) for reason in verdict.reasons] if verdict else []),
                model_version=verdict.model.version if verdict else None,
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
                "score": float(new.score) if new.score is not None else None,
                "reasons": reasons,
                "feature_version": FEATURE_VERSION,
                "rules_version": new.rules_version,
                "model_version": new.model_version,
            }
            version = 1 if kind == "INLINE" else 2
            await publish(
                connection,
                Event("risk.assessment_completed", PRODUCER, "assessment", transfer.id, version, data, "txn"),
            )
            await self._try_out(connection, transfer.id, deployed, numbers, by_rules)
            DECISIONS.labels(kind, decision).inc()
            for reason in reasons:
                RULES_FIRED.labels(reason).inc()
            return new

        return await self._db.run(work)

    def _verdict(self, model: Model | None, numbers: list[float], rules: Decision) -> Verdict | None:
        """No answer from a model never stops a transfer. The rules decide alone then."""
        if model is None:
            return None
        started = time.perf_counter()
        try:
            score, reasons = model.explain(numbers)
        except Exception:
            FAILED.inc()
            log.exception("the model gave no score")
            return None
        INFERENCE.observe(time.perf_counter() - started)
        return Verdict(model, score, combine(rules, score, model.review, model.reject), reasons)

    async def _try_out(
        self, connection: AsyncConnection, transaction: UUID, deployed: Deployed, numbers: list[float], rules: Decision
    ) -> None:
        verdict = self._verdict(deployed.shadow, numbers, rules)
        if verdict:
            await execute(
                connection,
                """INSERT INTO risk_shadow_scores (transaction_id, model_version, score, decision)
                   VALUES (:id, :version, :score, :decision) ON CONFLICT DO NOTHING""",
                id=transaction,
                version=verdict.model.version,
                score=round(verdict.score, 5),
                decision=verdict.decision,
            )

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
        # A model whose cases are mostly approved stops too many people (Blueprint 10.6)
        async with self._db.transaction() as connection:
            reasons = await fetch_one(
                connection,
                "SELECT reasons FROM risk_assessments WHERE transaction_id = :id ORDER BY created_at DESC LIMIT 1",
                id=decided.transaction_id,
            )
        REVIEWS.labels(decision, _stopped_by(reasons.reasons if reasons else [])).inc()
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
            await execute(connection, "DELETE FROM risk_sent_hours WHERE sent = 0")  # all of its transfers are gone
        return done.rowcount
