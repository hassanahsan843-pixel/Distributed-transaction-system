"""OpenTelemetry set-up and trace context for work that continues through Kafka."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from opentelemetry import propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from dtps_kit.context import correlation_id

tracer = trace.get_tracer("dtps")


def configure(service: str, endpoint: str | None) -> None:
    if not endpoint:
        return
    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(f"{endpoint.rstrip('/')}/v1/traces")))
    trace.set_tracer_provider(provider)
    HTTPXClientInstrumentor().instrument()


def current_headers() -> dict[str, str]:
    headers: dict[str, str] = {}
    propagate.inject(headers)
    return headers


@contextmanager
def continued(name: str, headers: Mapping[str, str]) -> Iterator[None]:
    """Continue the trace that stored the event, in another process and possibly much later."""
    with tracer.start_as_current_span(name, context=propagate.extract(headers), kind=trace.SpanKind.CONSUMER) as span:
        span.set_attribute("dtps.correlation_id", str(correlation_id()))
        yield
