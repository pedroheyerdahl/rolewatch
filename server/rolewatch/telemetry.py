"""Small, content-free operational events for Railway and local logs."""
import json
import logging
import os
import sys
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.error import URLError

from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

tracer = trace.get_tracer(__name__)
if os.getenv('OTEL_EXPORTER_OTLP_ENDPOINT'):
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        provider = TracerProvider()
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        tracer = provider.get_tracer(__name__)
    except Exception:
        print('{"message":"tracing_setup_failed","level":"error"}', flush=True)

_output_lock = threading.Lock()

_context = ContextVar('telemetry_context', default={})
_REJECTION_FIELDS = {'source_length_count', 'source_not_found_count', 'rewrite_length_count',
                     'skill_length_count', 'skill_not_found_count'}
_FIELDS = {'trace_id', 'request_id', 'run_id', 'workspace_id', 'assessment_id', 'route', 'method', 'status',
           'reason', 'stage', 'outcome', 'duration_ms', 'count', 'seen', 'queued', 'attempt',
           'kind', 'queue_age_ms', 'recovered_runs', 'recovered_assessments', 'provider',
           'queued_runs', 'queued_assessments'} | _REJECTION_FIELDS


def event(message, *, level='info', **fields):
    span_context = trace.get_current_span().get_span_context()
    values = {**_context.get(), **fields}
    if span_context.is_valid:
        values['trace_id'] = format(span_context.trace_id, '032x')
    line = json.dumps({'message': message, 'level': level,
                       **{key: value for key, value in values.items() if key in _FIELDS and value is not None}},
                      separators=(',', ':'), default=str)
    with _output_lock:
        sys.stdout.write(line + '\n')
        sys.stdout.flush()


@contextmanager
def context(**fields):
    token = _context.set({**_context.get(), **fields})
    try:
        yield
    finally:
        _context.reset(token)


@contextmanager
def http_span(headers):
    parent = TraceContextTextMapPropagator().extract({key: headers[key] for key in ('traceparent', 'tracestate') if key in headers})
    with tracer.start_as_current_span('http.request', context=parent, kind=SpanKind.SERVER,
                                      record_exception=False, set_status_on_exception=False) as span:
        yield span


def failure_reason(exc):
    # Provider wrappers preserve a useful type and status in their direct cause.
    if exc.__cause__ is not None:
        cause = classify_failure(exc.__cause__)
        if cause != 'operation_failed':
            return cause
    return classify_failure(exc)


def classify_failure(exc):
    from psycopg import Error as DatabaseError
    status = getattr(exc, 'status_code', getattr(exc, 'code', None))
    if status == 429:
        return 'rate_limited'
    if status in (401, 403):
        return 'authentication_failed'
    if (isinstance(exc, TimeoutError)
            or (isinstance(exc, URLError) and isinstance(exc.reason, TimeoutError))
            or 'timeout' in type(exc).__name__.lower()):
        return 'timeout'
    if isinstance(exc, DatabaseError):
        return 'database_error'
    if isinstance(exc, ValueError):
        return 'validation_error'
    return 'operation_failed'


@contextmanager
def stage(name, **fields):
    start = time.monotonic()
    with tracer.start_as_current_span(name, record_exception=False, set_status_on_exception=False) as span:
        for key in ('request_id', 'run_id', 'workspace_id', 'assessment_id'):
            if value := _context.get().get(key):
                span.set_attribute('rolewatch.' + key, value)
        try:
            yield
        except Exception as exc:
            reason = failure_reason(exc)
            span.set_status(Status(StatusCode.ERROR))
            span.set_attribute('error.reason', reason)
            event('stage_completed', level='error', stage=name, outcome='error', reason=reason,
                  duration_ms=round((time.monotonic() - start) * 1000), **fields)
            raise
        else:
            event('stage_completed', stage=name, outcome='ok',
                  duration_ms=round((time.monotonic() - start) * 1000), **fields)


class ResumeRejectionHandler(logging.Handler):
    def emit(self, record):
        if record.msg != 'resume_suggestions_rejected':
            return
        counts = {name: getattr(record, name) for name in _REJECTION_FIELDS
                  if type(getattr(record, name, None)) is int and getattr(record, name) >= 0}
        event('resume_suggestions_rejected', level='warn', **counts)


_resume_logger = logging.getLogger('rolewatch.resume')
_resume_logger.addHandler(ResumeRejectionHandler())
