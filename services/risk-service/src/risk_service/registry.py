"""Which model decides, which one is on trial, and how far the present is from the training (FR-17).

    SHADOW -> ACTIVE -> RETIRED, and back to ACTIVE: that is the rollback.

A model arrives with a release, starts in SHADOW, and only a person makes it ACTIVE. Every assessment reads the table,
so a change counts for the next transfer in all processes.
"""

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import numpy as np
from dtps_kit import audit
from dtps_kit.auth import Principal
from dtps_kit.db import Database, execute, fetch_all, fetch_one
from dtps_kit.errors import conflict, not_found
from prometheus_client import Gauge
from risk_features import FEATURE_VERSION, FEATURES
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from risk_service.model import FOLDER, Model, UnusableModel, cards, load, shares, stability

PRODUCER = "risk-service"
DRIFT = Gauge("feature_psi", "Population stability index against the training", ["feature"])
SCORE = "score"
ENOUGH = 200  # with fewer transfers the index says more about chance than about change
NOBODY = UUID("00000000-0000-7000-8000-000000000000")
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Deployed:
    active: Model | None
    shadow: Model | None


class Registry:
    def __init__(self, db: Database, folder: Path = FOLDER) -> None:
        self._db, self._folder = db, folder
        self._loaded: dict[tuple[str, str], Model | None] = {}

    def _model(self, version: str, sha256: str) -> Model | None:
        """Loads each file once. One that cannot be used is reported once, and the rules decide alone."""
        key = (version, sha256)
        if key not in self._loaded:
            try:
                self._loaded[key] = load(version, sha256, self._folder)
            except Exception:
                log.exception("the model cannot be used")
                self._loaded[key] = None
        return self._loaded[key]

    async def deployed(self, connection: AsyncConnection) -> Deployed:
        rows = await fetch_all(
            connection,
            """SELECT DISTINCT ON (status) status, model_version, sha256 FROM model_deployments
                WHERE status IN ('ACTIVE','SHADOW') ORDER BY status, deployed_at DESC, model_version DESC""",
        )
        found = {r.status: self._model(r.model_version, r.sha256) for r in rows}
        return Deployed(found.get("ACTIVE"), found.get("SHADOW"))

    async def register(self) -> int:
        """Makes the models of this release known, on trial."""
        count = 0
        async with self._db.transaction() as connection:
            for version, card in cards(self._folder).items():
                done = await execute(
                    connection,
                    """INSERT INTO model_deployments (model_version, artifact_uri, sha256, feature_version, thresholds,
                                                      metrics, status, deployed_by)
                       VALUES (:version, :uri, :sha256, :features, CAST(:thresholds AS jsonb), CAST(:metrics AS jsonb),
                               'SHADOW', :by) ON CONFLICT DO NOTHING""",
                    version=version,
                    uri=f"release:models/{version}/model.onnx",
                    sha256=card["sha256"],
                    features=card["feature_version"],
                    thresholds=json.dumps(card["thresholds"]),
                    metrics=json.dumps(card["metrics"] | {"kind": card["kind"], "gate_passed": card["gate"]["passed"]}),
                    by=NOBODY,
                )
                count += done.rowcount
        return count

    async def list(self) -> tuple[Sequence[Row[Any]], dict[str, list[Row[Any]]]]:
        async with self._db.transaction() as connection:
            rows = await fetch_all(
                connection,
                """SELECT d.*, s.scored, s.stricter FROM model_deployments d LEFT JOIN LATERAL
                          (SELECT count(*) AS scored, count(*) FILTER (WHERE decision <> 'APPROVE') AS stricter
                             FROM risk_shadow_scores WHERE model_version = d.model_version
                              AND created_at > now() - interval '7 days') s ON true
                    ORDER BY d.status = 'ACTIVE' DESC, d.deployed_at DESC, d.model_version DESC LIMIT 100""",
            )
            drift: dict[str, list[Row[Any]]] = {}
            for r in await fetch_all(connection, "SELECT * FROM risk_drift ORDER BY psi DESC, name"):
                drift.setdefault(r.model_version, []).append(r)
        return rows, drift

    async def change(self, actor: Principal, version: str, status: str, reason: str, ip: str | None) -> None:
        """`ACTIVE` also brings back an earlier model. `RETIRED` leaves the decisions to the rules."""

        async def work(connection: AsyncConnection) -> None:
            await execute(connection, "LOCK TABLE model_deployments IN SHARE ROW EXCLUSIVE MODE")
            found = await fetch_one(connection, "SELECT * FROM model_deployments WHERE model_version = :v", v=version)
            if found is None:
                raise not_found()
            if found.status == status:
                raise conflict("INVALID_STATUS", f"The model is already {status}")
            before = None
            if status == "ACTIVE":
                if not found.metrics.get("gate_passed"):
                    raise conflict("INVALID_STATUS", "The model did not pass its evaluation")
                try:
                    load(version, found.sha256, self._folder)
                except (UnusableModel, OSError) as error:
                    raise conflict("INVALID_STATUS", "This release cannot run the model") from error
                before = await fetch_one(
                    connection,
                    "UPDATE model_deployments SET status = 'RETIRED' WHERE status = 'ACTIVE' RETURNING model_version",
                )
            await execute(
                connection,
                """UPDATE model_deployments SET status = :status, deployed_by = :by, deployed_at = now()
                    WHERE model_version = :v""",
                status=status,
                by=actor.uid,
                v=version,
            )
            await audit.record(
                connection,
                PRODUCER,
                actor,
                "risk.activate_model" if status == "ACTIVE" else "risk.retire_model",
                reason=reason,
                source_ip=ip,
                details={"model_version": version, "replaced": before.model_version if before else None},
            )

        await self._db.run(work)

    async def measure_drift(self) -> int:
        """Compares the newest transfers with those of the training. It informs people and changes nothing."""
        async with self._db.transaction() as connection:
            model = (await self.deployed(connection)).active
            if model is None:
                return 0
            rows = await fetch_all(
                connection,
                """SELECT vector, model_version, score FROM risk_assessments
                    WHERE created_at > now() - interval '24 hours' AND vector IS NOT NULL AND feature_version = :version
                    ORDER BY created_at DESC LIMIT 5000""",
                version=FEATURE_VERSION,
            )
            if len(rows) < ENOUGH:
                return 0
            expected = model.card["expected"]
            values = np.array([r.vector for r in rows])
            found = {
                name: (stability(e["shares"], shares(column, e["edges"])), len(rows))
                for name, e, column in zip(FEATURES, expected["features"], values.T, strict=True)
            }
            own = np.array([float(r.score) for r in rows if r.model_version == model.version])
            if len(own) >= ENOUGH:
                e = expected["score"]
                found[SCORE] = (stability(e["shares"], shares(own, e["edges"])), len(own))
            for name, (psi, samples) in found.items():
                await execute(
                    connection,
                    """INSERT INTO risk_drift (model_version, name, psi, samples)
                       VALUES (:version, :name, :psi, :samples)
                       ON CONFLICT (model_version, name) DO UPDATE
                          SET psi = excluded.psi, samples = excluded.samples, checked_at = now()""",
                    version=model.version,
                    name=name,
                    psi=psi,
                    samples=samples,
                )
                DRIFT.labels(name).set(psi)
        return len(found)
