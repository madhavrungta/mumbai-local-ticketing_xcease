"""OpenTelemetry tracing, metrics, and logs setup with PII email masking."""
import logging
import os
import re

from fastapi import FastAPI
from opentelemetry import metrics, trace
from opentelemetry._logs import set_logger_provider
from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from .logging_setup import _CorrelationFilter, _PiiMaskingFilter, _TraceContextFilter

EMAIL_RE = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")

CORRIDOR_MAP = {
    1: "Western Line",
    2: "Central Line",
    3: "Harbour Line",
}


def corridor_name(event_id: int | None) -> str:
    return CORRIDOR_MAP.get(event_id, "unknown")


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
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()

        # Traces
        tracer_provider = TracerProvider(resource=resource)
        tracer_provider.add_span_processor(PiiMaskingSpanProcessor())
        if endpoint:
            tracer_provider.add_span_processor(
                BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, insecure=True))
            )
        trace.set_tracer_provider(tracer_provider)

        # Metrics
        if endpoint:
            metric_reader = PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=endpoint, insecure=True),
                export_interval_millis=10000,
            )
            meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader])
        else:
            meter_provider = MeterProvider(resource=resource)
        metrics.set_meter_provider(meter_provider)

        # Logs
        if endpoint:
            logger_provider = LoggerProvider(resource=resource)
            logger_provider.add_log_record_processor(
                BatchLogRecordProcessor(OTLPLogExporter(endpoint=endpoint, insecure=True))
            )
            set_logger_provider(logger_provider)
            otel_handler = LoggingHandler(level=logging.INFO, logger_provider=logger_provider)
            otel_handler.addFilter(_CorrelationFilter())
            otel_handler.addFilter(_TraceContextFilter())
            otel_handler.addFilter(_PiiMaskingFilter())
            logging.getLogger(default_service_name).addHandler(otel_handler)

        HTTPXClientInstrumentor().instrument()
        if engine is not None:
            SQLAlchemyInstrumentor().instrument(engine=engine)
        else:
            SQLAlchemyInstrumentor().instrument()
        _initialized = True

    FastAPIInstrumentor.instrument_app(app, excluded_urls="/health")
