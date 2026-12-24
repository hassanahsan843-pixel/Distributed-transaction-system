"""Structured JSON logs. Only allow-listed fields are written (Blueprint 7.7)."""

import json
import logging
import sys
from datetime import UTC, datetime

from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.logs import SeverityNumber
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource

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


class Collected(logging.Handler):
    """Sends the same lines to the collector, in the background. If it is away, they are only on standard output."""

    def __init__(self, service: str, endpoint: str) -> None:
        super().__init__()
        self._provider = LoggerProvider(resource=Resource.create({"service.name": service}))
        exporter = OTLPLogExporter(f"{endpoint.rstrip('/')}/v1/logs")
        self._provider.add_log_record_processor(BatchLogRecordProcessor(exporter))
        self._logger = self._provider.get_logger("dtps")
        # A failed export writes a log line itself, which must not be exported again
        self.addFilter(lambda record: not record.name.startswith(("opentelemetry", "urllib3")))

    def emit(self, record: logging.LogRecord) -> None:
        self._logger.emit(
            timestamp=int(record.created * 1e9),
            severity_text=record.levelname,
            severity_number=SEVERITIES.get(record.levelno, SeverityNumber.UNSPECIFIED),
            body=self.format(record),
        )


SEVERITIES = {
    logging.DEBUG: SeverityNumber.DEBUG,
    logging.INFO: SeverityNumber.INFO,
    logging.WARNING: SeverityNumber.WARN,
    logging.ERROR: SeverityNumber.ERROR,
    logging.CRITICAL: SeverityNumber.FATAL,
}


def configure(service: str, level: str = "INFO", endpoint: str | None = None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if endpoint:
        handlers.append(Collected(service, endpoint))
    for handler in handlers:
        handler.setFormatter(JsonFormatter(service))
    logging.basicConfig(level=level, handlers=handlers, force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").disabled = True
