"""OpenTelemetry tracing setup with PII email masking."""
import os
import re

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

EMAIL_RE = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")


def _mask_emails(value: str) -> str:
    return EMAIL_RE.sub("[REDACTED_EMAIL]", value)


class PiiMaskingSpanProcessor(SpanProcessor):
    """Masks email addresses in string span attributes before export."""

    def on_start(self, span: Span, parent_context=None) -> None:
        self._scrub(span)

    def on_end(self, span: ReadableSpan) -> None:
        self._scrub(span)

    @staticmethod
    def _scrub(span) -> None:
        attrs = getattr(span, "_attributes", None)
        if not attrs:
            return
        for key, val in list(attrs.items()):
            if isinstance(val, str):
                masked = _mask_emails(val)
                if masked != val:
                    attrs[key] = masked
            elif isinstance(val, (list, tuple)):
                new_items = [_mask_emails(x) if isinstance(x, str) else x for x in val]
                if any(a != b for a, b in zip(val, new_items)):
                    attrs[key] = type(val)(new_items)


_initialized = False


def setup_telemetry(app: FastAPI, default_service_name: str, engine=None) -> None:
    global _initialized
    if not _initialized:
        service_name = os.getenv("OTEL_SERVICE_NAME", default_service_name)
        resource = Resource.create({"service.name": service_name})
        provider = TracerProvider(resource=resource)
        provider.add_span_processor(PiiMaskingSpanProcessor())

        endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
        if endpoint:
            exporter = OTLPSpanExporter(endpoint=endpoint, insecure=True)
            provider.add_span_processor(BatchSpanProcessor(exporter))

        trace.set_tracer_provider(provider)
        HTTPXClientInstrumentor().instrument()
        if engine is not None:
            SQLAlchemyInstrumentor().instrument(engine=engine)
        else:
            SQLAlchemyInstrumentor().instrument()
        _initialized = True

    FastAPIInstrumentor.instrument_app(app, excluded_urls="/health")
