"""Read every active index source at the crawl slots with the existing board adapters."""
from collections import defaultdict
from concurrent.futures import CancelledError
from contextlib import contextmanager
from contextvars import copy_context
from datetime import datetime, timezone
from threading import BoundedSemaphore, Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit

from . import index_store, source_http
from .boards import ats_identity_key, posting_key, workday
from .collector import PartialBoardRead, collect, collect_boards
from .store import db
from .telemetry import ERROR_DETAIL_LIMIT, event, failure_reason

CRAWL_HOST_CONCURRENCY = 2
CRAWL_HOST_BACKOFF_SECONDS = 60

_host_slots = defaultdict(lambda: BoundedSemaphore(CRAWL_HOST_CONCURRENCY))
_host_ready_at = defaultdict(float)
_hosts = Lock()


@contextmanager
def host_slot(url):
    """Cap crawl requests per host and back off a host that answers 429 or 503."""
    host = urlsplit(url).hostname
    with _hosts:
        slot = _host_slots[host]
    with slot:
        if (wait := _host_ready_at[host] - monotonic()) > 0:
            sleep(wait)
        try:
            yield
        except HTTPError as error:
            # Workday paces every tenant through one shared slot and retries on its own.
            if error.code in (429, 503) and not workday.is_workday_host(host):
                delay = source_http.retry_after_seconds((error.headers or {}).get("Retry-After", ""), default=0)
                _host_ready_at[host] = monotonic() + max(delay, CRAWL_HOST_BACKOFF_SECONDS)
            raise


def read_source(source, *, listed):
    """Read one board. Workday reads details only for requisitions the index does not have."""
    source_http.request_slot.set(host_slot)
    if source["kind"] != "workday":
        return collect(source)
    known = set(source["known_keys"] or ())
    new_urls = []
    for requisition, url in workday.list_requisitions(source).items():
        key = ats_identity_key(posting_key("workday", source["url"], requisition))
        listed.add(key)
        if key not in known:
            new_urls.append(url)
    return collect(source, exact_urls=new_urls) if new_urls else []


def run_crawl(run):
    def check_cancelled():
        with db(control=True) as conn:
            index_store.check_crawl_claim(conn, run)

    workday.background.set(True)
    with db(control=True) as conn:
        sources = index_store.crawl_sources(conn, run["id"])
    listed = {source["id"]: set() for source in sources}
    checks = [(source, {"listed": listed[source["id"]]}) for source in sources]
    totals = defaultdict(int)
    for source, duration_ms, postings, failure in collect_boards(checks, read_source, check_cancelled=check_cancelled):
        error = None
        if failure is not None:
            error = f"{type(failure).__name__}: {str(failure)[:ERROR_DETAIL_LIMIT]}"
            if not isinstance(failure, PartialBoardRead):
                postings = ()
        try:
            step = index_store.record_source_read(run, source, postings, complete=failure is None,
                                                  listed_keys=listed[source["id"]], error=error,
                                                  duration_ms=duration_ms)
        except CancelledError:
            raise
        except Exception as exc:
            step = index_store.record_source_read(run, source, (), complete=False,
                                                  error=f"{type(exc).__name__}: {str(exc)[:ERROR_DETAIL_LIMIT]}",
                                                  duration_ms=duration_ms)
            failure = exc
        if failure is not None:
            event("index_source_failed", level="warn", reason=failure_reason(failure), kind=source["kind"])
        totals["sources"] += 1
        totals["failed_sources"] += step["state"] != "complete"
        for field in ("seen", "new_openings", "new_versions", "closed", "held_for_review"):
            totals[field] += step[field]
    return dict(totals)


def crawl_tick(worker_id, *, now=None):
    """Queue the latest slot's crawl and run any crawl this worker can claim."""
    now = now or datetime.now(timezone.utc)
    with db(control=True) as conn:
        index_store.queue_crawl(conn, index_store.due_slot(now))
        run = index_store.claim_crawl(conn, worker_id)
    if run is None:
        return
    started = monotonic()
    try:
        # Keep the crawl's background Workday priority out of the caller's context.
        totals = copy_context().run(run_crawl, run)
    except CancelledError:
        return
    except Exception as exc:
        event("index_crawl_failed", level="error", reason=failure_reason(exc))
        totals = None
    try:
        with db(control=True) as conn:
            index_store.finish_crawl(conn, run, "failed" if totals is None else "complete")
    except CancelledError:
        return
    if totals is not None:
        event("index_crawl_completed", duration_ms=round((monotonic() - started) * 1000), **totals)
