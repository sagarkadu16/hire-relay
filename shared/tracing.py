"""Sends traces to Langfuse, so one request can be followed through every service.

A trace shows which steps ran, in what order, how long they took and what they cost. By default
it holds no messages, names or tokens: only the fields in ALLOWED are sent, so anything a library
starts recording later stays private.

TRACE_CONTENT=true also sends each model call's input and output, masked. Masking free text can
miss things, so use it only on your own machine with synthetic data, and never on AWS.
"""

import base64
import json
import logging
import os
import re
from collections.abc import Callable, Sequence
from typing import Any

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

# Sent only when TRACE_CONTENT is on.
INPUT = "langfuse.observation.input"
OUTPUT = "langfuse.observation.output"
CONTENT = {INPUT, OUTPUT}

PRIVATE = [
    (re.compile(r"eyJ[\w-]+(?:\.[\w-]+)+"), "[token]"),
    (re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+"), "[email]"),
    # 9 to 15 digits, with spaces or punctuation between them, but not a date like 2026-01-31.
    (
        re.compile(r"(?<![\w-])(?!\d{4}-\d\d-\d\d)\+?\(?\d(?:[ ().-]{0,2}\d){8,14}(?!\w)"),
        "[phone]",
    ),
]


def traces_content() -> bool:
    """Read each time, so it follows .env and the tests. Anything but "true" means no."""
    return os.environ.get("TRACE_CONTENT") == "true"


def change_text(value: Any, change: Callable[[str], str]) -> Any:
    """Apply change to every piece of text inside lists and dictionaries."""
    if isinstance(value, str):
        return change(value)
    if isinstance(value, list):
        return [change_text(item, change) for item in value]
    if isinstance(value, dict):
        return {key: change_text(item, change) for key, item in value.items()}
    return value


def _mask_text(text: str) -> str:
    for pattern, label in PRIVATE:
        text = pattern.sub(label, text)
    return text


def mask(content: Any) -> str:
    """Hide emails, phone numbers and tokens in a JSON string, keeping it valid JSON."""
    try:
        value = json.loads(str(content))
    except ValueError:
        return _mask_text(str(content))
    return json.dumps(change_text(value, _mask_text), ensure_ascii=False)


def clean(span: ReadableSpan) -> ReadableSpan:
    """A copy without error messages or events, which can quote the data that caused them."""
    attributes = {k: v for k, v in (span.attributes or {}).items() if k in ALLOWED}
    if traces_content():
        attributes |= {k: mask(v) for k, v in (span.attributes or {}).items() if k in CONTENT}
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=attributes,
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
    if traces_content():
        logger.warning("TRACE_CONTENT is on: masked messages are sent to Langfuse")
    return True


def current_trace_id() -> str | None:
    """Connects an audit row to its trace."""
    context = trace.get_current_span().get_span_context()
    return format(context.trace_id, "032x") if context.is_valid else None
