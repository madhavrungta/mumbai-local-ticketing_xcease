"""JSON logs to the console, with correlationId, trace_id, span_id and PII masking."""
import logging
import re
import sys
from contextvars import ContextVar
from opentelemetry import trace
from pythonjsonlogger import jsonlogger

correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="-")

_EMAIL_RE = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")
_STANDARD_LOG_ATTRS = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys())
_SKIP_PII_ATTRS = _STANDARD_LOG_ATTRS | {"correlationId", "trace_id", "span_id"}


def _mask_value(val):
    if isinstance(val, str):
        return _EMAIL_RE.sub("[REDACTED_EMAIL]", val)
    if isinstance(val, list):
        return [_mask_value(v) for v in val]
    if isinstance(val, tuple):
        return tuple(_mask_value(v) for v in val)
    if isinstance(val, dict):
        return {k: _mask_value(v) for k, v in val.items()}
    return val


class _CorrelationFilter(logging.Filter):
    def filter(self, record):
        record.correlationId = correlation_id_var.get()
        return True


class _TraceContextFilter(logging.Filter):
    def filter(self, record):
        span = trace.get_current_span()
        ctx = span.get_span_context() if span else None
        if ctx and ctx.is_valid:
            record.trace_id = format(ctx.trace_id, "032x")
            record.span_id = format(ctx.span_id, "016x")
        else:
            record.trace_id = "0" * 32
            record.span_id = "0" * 16
        return True


class _PiiMaskingFilter(logging.Filter):
    def filter(self, record):
        if isinstance(record.msg, str):
            record.msg = _EMAIL_RE.sub("[REDACTED_EMAIL]", record.msg)
        if record.args:
            record.args = _mask_value(record.args)
        for key, val in list(record.__dict__.items()):
            if key not in _SKIP_PII_ATTRS:
                record.__dict__[key] = _mask_value(val)
        return True


def setup_logging(service_name: str) -> logging.Logger:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        jsonlogger.JsonFormatter(
            "%(asctime)s %(levelname)s %(name)s %(correlationId)s %(trace_id)s %(span_id)s %(message)s"
        )
    )
    handler.addFilter(_CorrelationFilter())
    handler.addFilter(_TraceContextFilter())
    handler.addFilter(_PiiMaskingFilter())
    logger = logging.getLogger(service_name)
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger
