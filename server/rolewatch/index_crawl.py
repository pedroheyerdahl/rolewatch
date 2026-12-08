"""Read every active index source at the crawl slots with the existing board adapters."""
from collections import defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from datetime import datetime, timezone
from queue import Full, Queue
from threading import BoundedSemaphore, Event, Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit
from zlib import crc32

from . import index_store, source_http
from .boards import ADAPTERS, DETAIL_BOARDS
from .evals.targets import index_coverage
from .collector import PartialBoardRead, collect, collect_boards
from .store import db
from .telemetry import ERROR_DETAIL_LIMIT, event, failure_reason

CRAWL_HOST_CONCURRENCY = 2
CRAWL_HOST_BACKOFF_SECONDS = 60
# A longer Retry-After would hold the crawl's whole batch, so the crawl retries the host sooner.
CRAWL_HOST_BACKOFF_MAX_SECONDS = 300
# Each crawl reads the details of new requisitions, and rereads each known one once per this many crawls.
KNOWN_DETAIL_REFRESH_CRAWLS = 10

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
        # Another request can extend the backoff while this one waits.
        while (wait := _host_ready_at[host] - monotonic()) > 0:
            sleep(wait)
        try:
            yield
        except HTTPError as error:
            if error.code in (429, 503):
                delay = source_http.retry_after_seconds((error.headers or {}).get("Retry-After", ""), default=0)
                delay = min(max(delay, CRAWL_HOST_BACKOFF_SECONDS), CRAWL_HOST_BACKOFF_MAX_SECONDS)
                with _hosts:
                    _host_ready_at[host] = max(_host_ready_at[host], monotonic() + delay)
            raise


def refresh_due(key, slot):
    """Whether this crawl slot rereads a known posting. A posting keeps its turn, so no reread waits longer."""
    turn = int(slot.timestamp()) // (12 * 60 * 60)  # Crawl slots are 12 hours apart.
    return crc32(key.encode()) % KNOWN_DETAIL_REFRESH_CRAWLS == turn % KNOWN_DETAIL_REFRESH_CRAWLS


def read_source(source, *, crawl_slot=None, detail_reads=None):
    """Read one board completely, through the crawl's per-host request slots.

    In a crawl, a detail board reads details only for requisitions the index lacks and the refresh share."""
    source_http.request_slot.set(host_slot)
    # A board read from its feed fetches no details, so it has nothing to reuse.
    if crawl_slot is None or source["kind"] not in DETAIL_BOARDS or ADAPTERS[source["kind"]].read_board:
        return collect(source)
    with db(control=True) as conn:
        known = index_store.known_postings(conn, source["id"])
    refresh = lambda key: refresh_due(key, crawl_slot)

    def count_reads(postings):
        if detail_reads is not None:
            detail_reads.append(sum(known.get(posting["key"]) is not posting for posting in postings))

    try:
        postings = collect(source, known_postings=known, refresh=refresh)
    except PartialBoardRead as failure:
        count_reads(failure.postings)
        raise
    count_reads(postings)
    return postings


def read_lanes(sources, crawl_slot, detail_reads, check_cancelled):
    """Read every source, yielding results as they finish.

    Workday throttles per egress IP and per tenant, and a read can take minutes. Each proxy IP reads its own tenants
    in a lane of its own, so a slow or throttled tenant holds up only its IP, and the other sources never wait for it.
    """
    groups = defaultdict(list)
    for source in sources:
        lane = source_http.egress_lane(source["url"]) if source["kind"] == "workday" else None
        groups[lane, source["kind"] == "workday"].append(
            (source, {"crawl_slot": crawl_slot, "detail_reads": detail_reads}))
    # Bounded, so lanes never read far ahead of the writer, and a deploy rereads only a few finished reads.
    results, stopped = Queue(maxsize=2 * len(groups)), Event()

    def cancelled():
        if stopped.is_set():
            raise CancelledError
        check_cancelled()

    def put(result):
        while True:
            try:
                return results.put(result, timeout=0.1)
            except Full:
                if stopped.is_set():
                    raise CancelledError

    def produce(checks):
        try:
            for result in collect_boards(checks, read_source, check_cancelled=cancelled):
                put(result)
        except BaseException as error:  # Handed to the consumer, which stops every lane.
            try:
                put(error)
            except CancelledError:
                pass
        try:
            put(None)
        except CancelledError:
            pass

    with ThreadPoolExecutor(max_workers=len(groups) or 1) as pool:
        for checks in groups.values():
            pool.submit(copy_context().run, produce, checks)
        try:
            for _ in range(len(groups)):
                while (result := results.get()) is not None:
                    if isinstance(result, BaseException):
                        raise result
                    yield result
        finally:
            stopped.set()


def run_crawl(run):
    def check_cancelled():
        with db(control=True) as conn:
            index_store.check_crawl_claim(conn, run)

    with db(control=True) as conn:
        sources = index_store.crawl_sources(conn, run["id"])
    detail_reads = []
    totals = defaultdict(int)
    for source, duration_ms, postings, failure in read_lanes(sources, run["slot"], detail_reads, check_cancelled):
        error = None
        if failure is not None:
            error = f"{type(failure).__name__}: {str(failure)[:ERROR_DETAIL_LIMIT]}"
            if not isinstance(failure, PartialBoardRead):
                postings = ()
        try:
            step = index_store.record_source_read(run, source, postings, complete=failure is None, error=error,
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
    # Details read for postings this crawl saved, which is every detail request but the failed ones.
    totals["detail_reads"] = sum(detail_reads)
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
        totals = run_crawl(run)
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
        try:
            index_coverage.after_crawl(run["id"])
        except Exception as exc:
            event("index_coverage_failed", level="warn", reason=failure_reason(exc))
