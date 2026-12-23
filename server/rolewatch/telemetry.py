"""Small, content-free operational events for Railway and local logs."""
import json
import logging
import time
from concurrent.futures import CancelledError
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

ERROR_DETAIL_LIMIT = 250
# Stable reason codes shared by telemetry and the admin pipeline.
OPENAI_QUOTA_ERROR = 'openai_billing'
EXA_QUOTA_ERROR = 'exa_billing'
MONTHLY_BUDGET_ERROR = 'account_monthly'

_context = ContextVar('telemetry_context', default={})  # noqa: B039
_FIELDS = {'request_id', 'run_id', 'workspace_id', 'assessment_id', 'opening_id', 'source_id', 'route', 'method', 'status',
           'reason', 'stage', 'step', 'outcome', 'duration_ms', 'seen', 'changed', 'attempt', 'cost_usd',
           'kind', 'queue_age_ms', 'recovered_runs', 'recovered_assessments', 'provider',
           'queued_runs', 'queued_assessments', 'last_successful_search_at',
           'workday_page_rechecks', 'sources', 'failed_sources', 'new_openings', 'new_versions', 'closed',
           'held_for_review', 'detail_reads', 'feed_leads', 'new_sources', 'dedup_checked', 'dedup_merged',
           'dedup_model_calls', 'dedup_behind', 'embedded', 'host', 'lane', 'write_ms',
           'source_length_count', 'source_not_found_count', 'rewrite_length_count', 'skill_length_count',
           'skill_not_found_count', 'field_not_found_count', 'untitled_record_field_count', 'language_not_found_count',
           'quote_not_found_count', 'cause', 'input_tokens', 'output_tokens',
           'cache_read_tokens', 'cache_write_tokens', 'reads', 'requests', 'paid_reads', 'cache_hit_reads', 'assumed_reads', 'endpoint',
           'hold_usd', 'service_tier', 'ai_route', 'due', 'scope', 'left_unread', 'ok',
           'throttled', 'interval_s', 'rest_s', 'stopping', 'at', 'generation', 'seconds', 'inbox', 'open',
           'error', 'candidates', 'limit', 'shown', 'rss_mb', 'rss_trimmed_mb', 'malloc_used_mb',
           'malloc_mapped_mb', 'python_blocks', 'threads', 'collected'}
_LEVELS = {'info': logging.INFO, 'warn': logging.WARNING, 'error': logging.ERROR}


class JsonEventHandler(logging.Handler):
    def emit(self, record):
        values = {**_context.get(), **{key: record.__dict__[key] for key in _FIELDS if key in record.__dict__}}
        level = 'warn' if record.levelno == logging.WARNING else record.levelname.lower()
        print(json.dumps({'message': record.getMessage(), 'level': level,
                          **{key: value for key, value in values.items() if key in _FIELDS and value is not None}},
                         separators=(',', ':'), default=str), flush=True)


_logger = logging.getLogger('rolewatch.events')
_logger.addHandler(JsonEventHandler())
_logger.setLevel(logging.INFO)
_logger.propagate = False


def event(message, *, level='info', **fields):
    _logger.log(_LEVELS[level], message, extra={key: value for key, value in fields.items() if key in _FIELDS})


def context_fields():
    return _context.get()


@contextmanager
def context(**fields):
    token = _context.set({**_context.get(), **fields})
    try:
        yield
    finally:
        _context.reset(token)


def error_detail(exc):
    return f"{type(exc).__name__}: {str(exc)[:ERROR_DETAIL_LIMIT]}"


def failure_reason(exc):
    # Provider wrappers preserve a useful type and status in their direct cause.
    if exc.__cause__ is not None:
        cause = classify_failure(exc.__cause__)
        if cause != 'operation_failed':
            return cause
    return classify_failure(exc)


def classify_failure(exc):
    # Keep the logging path lightweight for callers that only emit events.
    from openai import APIConnectionError, APIStatusError
    from psycopg import Error as DatabaseError
    status = getattr(exc, 'status_code', getattr(exc, 'code', None))
    # A limit that names its reason, such as the monthly allowance or the pause after OpenAI refused billing.
    if getattr(exc, 'reason', None) in (MONTHLY_BUDGET_ERROR, OPENAI_QUOTA_ERROR):
        return exc.reason
    if isinstance(exc, APIStatusError) and (
        exc.code in ('insufficient_quota', 'billing_hard_limit_reached')
        or (status == 429 and 'You have no credits remaining.' in exc.message)
        or status == 402  # The AI Gateway's answer when its credit runs out.
    ):
        return OPENAI_QUOTA_ERROR
    if status == 402 and isinstance(exc, HTTPError):
        hostname = urlsplit(exc.url).hostname
        if hostname == 'api.exa.ai':
            return EXA_QUOTA_ERROR
    if status == 429:
        return 'rate_limited'
    if status in (401, 403):
        return 'authentication_failed'
    if status in (404, 410):
        return 'not_found'
    if status == 413:
        return 'request_too_large'
    if isinstance(status, int) and 500 <= status < 600:
        return 'upstream_unavailable'
    if (isinstance(exc, TimeoutError)
            or (isinstance(exc, URLError) and isinstance(exc.reason, TimeoutError))
            or 'timeout' in type(exc).__name__.lower()):
        return 'timeout'
    if isinstance(exc, (APIConnectionError, ConnectionError, URLError)) and not isinstance(exc, HTTPError):
        return 'network_error'
    if isinstance(exc, DatabaseError):
        return 'database_error'
    if isinstance(exc, ValueError):
        return 'validation_error'
    return 'operation_failed'


@contextmanager
def stage(name, **fields):
    start = time.monotonic()
    try:
        yield
    except CancelledError:
        event('stage_completed', stage=name, outcome='cancelled',
              duration_ms=round((time.monotonic() - start) * 1000), **fields)
        raise
    except Exception as exc:
        duration_ms = round((time.monotonic() - start) * 1000)
        if getattr(exc, 'work_deferred', False):
            event('stage_completed', stage=name, outcome='deferred', duration_ms=duration_ms, **fields)
        else:
            event('stage_completed', level='error', stage=name, outcome='error', reason=failure_reason(exc),
                  duration_ms=duration_ms, **fields)
        raise
    else:
        event('stage_completed', stage=name, outcome='ok',
              duration_ms=round((time.monotonic() - start) * 1000), **fields)
