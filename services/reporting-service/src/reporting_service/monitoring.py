"""The state of the platform for operators, read from Prometheus. The questions are fixed, so nobody can ask others."""

import asyncio
import math
from datetime import UTC, datetime
from typing import Any

import httpx
from dtps_kit.errors import unavailable

WINDOW = "5m"
QUESTIONS = {
    "transactions_per_second": f'sum(rate(transaction_status_total{{status="COMPLETED"}}[{WINDOW}]))',
    "completion_p95_seconds": "histogram_quantile(0.95, sum by (le)"
    f" (rate(transaction_completion_seconds_bucket[{WINDOW}])))",
    "request_p95_seconds": "histogram_quantile(0.95, sum by (le)"
    f" (rate(http_request_duration_seconds_bucket[{WINDOW}])))",
    "error_ratio": f'sum(rate(http_requests_total{{status=~"5.."}}[{WINDOW}]) or vector(0))'
    f" / sum(rate(http_requests_total[{WINDOW}]))",
    "consumer_lag": "sum(consumer_lag)",
    "events_waiting": "sum(outbox_pending)",
    "database_connections_used_ratio": "max(db_connections_used / db_connections_limit)",
    "failed_jobs_last_hour": 'sum(increase(job_runs_total{result="failed"}[1h]) or vector(0))',
    "open_discrepancies": "sum(reconciliation_discrepancies_open)",
    "backup_age_seconds": "time() - max(backup_wal_last_upload_timestamp > 0)",
}


class Monitoring:
    def __init__(self, http: httpx.AsyncClient, url: str) -> None:
        self._http, self._url = http, url.rstrip("/")

    async def _ask(self, question: str) -> list[dict[str, Any]]:
        try:
            answer = await self._http.get(f"{self._url}/api/v1/query", params={"query": question}, timeout=3)
            answer.raise_for_status()
            found: list[dict[str, Any]] = answer.json()["data"]["result"]
        except (httpx.HTTPError, ValueError, KeyError) as error:
            raise unavailable("The monitoring system does not answer") from error
        return found

    async def values(self) -> dict[str, float | None]:
        """None means that nothing was measured, which is different from zero."""

        async def one(question: str) -> float | None:
            found = await self._ask(question)
            value = float(found[0]["value"][1]) if found else math.nan
            return value if math.isfinite(value) else None

        answers = await asyncio.gather(*(one(q) for q in QUESTIONS.values()))
        return dict(zip(QUESTIONS, answers, strict=True))

    async def processes(self) -> list[tuple[str, bool]]:
        found = await self._ask('up{job="dtps"}')
        return sorted((item["metric"]["instance"].split(":")[0], item["value"][1] == "1") for item in found)


def now() -> datetime:
    return datetime.now(UTC)
