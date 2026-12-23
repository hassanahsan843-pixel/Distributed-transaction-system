"""Structured JSON logs. Only allow-listed fields are written (Blueprint 7.7)."""

import json
import logging
import sys
from datetime import UTC, datetime

from dtps_kit.context import correlation_id

ALLOWED = frozenset({
    "transaction_id", "account_id", "event_id", "event_type", "topic", "consumer", "step", "status", "code",
    "method", "route", "duration_ms", "error_type", "attempt", "count", "result", "job",
})  # fmt: skip


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self._service = service

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "service": self._service,
            "event": record.getMessage(),
            "correlation_id": str(correlation_id()),
        }
        entry |= {k: v for k, v in record.__dict__.items() if k in ALLOWED}
        if record.exc_info and record.exc_info[0]:
            # The message of an exception can contain data, so only its type and place are logged
            entry["error_type"] = record.exc_info[0].__name__
            trace = record.exc_info[2]
            while trace and trace.tb_next:
                trace = trace.tb_next
            if trace:
                entry["error_at"] = f"{trace.tb_frame.f_globals.get('__name__')}:{trace.tb_lineno}"
        return json.dumps(entry, default=str)


def configure(service: str, level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service))
    logging.basicConfig(level=level, handlers=[handler], force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").disabled = True
