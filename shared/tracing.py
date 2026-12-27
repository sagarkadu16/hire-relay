"""Sends traces to Langfuse, so one request can be followed through every service.

A trace shows which steps ran, in what order, how long they took and what they cost. It never
holds messages, names or tokens: only the fields in ALLOWED are sent, so anything a library
starts recording later stays private by default.
"""

import base64
import logging
import os
from collections.abc import Sequence

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import Status

logger = logging.getLogger(__name__)

tracer = trace.get_tracer("recruiting-assistant")

ALLOWED = {
    "error.type",
    "gen_ai.operation.name",
    "gen_ai.request.model",
    "gen_ai.tool.name",
    "gen_ai.usage.cost",
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "langfuse.observation.type",
    "langfuse.session.id",  # the conversation's ID
    "langfuse.user.id",  # Cognito's random ID, not a name or an email address
    "mcp.method.name",
    "recruiting.result",
}


def clean(span: ReadableSpan) -> ReadableSpan:
    """A copy without error messages or events, which can quote the data that caused them."""
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes={k: v for k, v in (span.attributes or {}).items() if k in ALLOWED},
        kind=span.kind,
        status=Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class CleanExporter(SpanExporter):
    """Cleans every span, including those from libraries, just before it leaves this process."""

    def __init__(self, exporter: SpanExporter) -> None:
        self.exporter = exporter

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self.exporter.export([clean(span) for span in spans])

    def shutdown(self) -> None:
        self.exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self.exporter.force_flush(timeout_millis)


def start_tracing(service: str) -> bool:
    """Call once when a service starts. Without Langfuse keys, the app works but is not traced."""
    public_key = os.environ.get("LANGFUSE_PUBLIC_KEY")
    secret_key = os.environ.get("LANGFUSE_SECRET_KEY")
    if not (public_key and secret_key):
        logger.warning("Tracing is off, because the Langfuse keys are not set")
        return False
    base_url = os.environ.get("LANGFUSE_BASE_URL") or "https://cloud.langfuse.com"
    login = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
    exporter = OTLPSpanExporter(
        endpoint=f"{base_url.rstrip('/')}/api/public/otel/v1/traces",
        headers={"Authorization": f"Basic {login}", "x-langfuse-ingestion-version": "4"},
        timeout=10,
    )
    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    # Sends in the background, so a slow or broken Langfuse never delays a user.
    provider.add_span_processor(BatchSpanProcessor(CleanExporter(exporter)))
    trace.set_tracer_provider(provider)
    return True


def current_trace_id() -> str | None:
    """Connects an audit row to its trace."""
    context = trace.get_current_span().get_span_context()
    return format(context.trace_id, "032x") if context.is_valid else None
