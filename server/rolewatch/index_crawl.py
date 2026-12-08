"""Read every active index source at the crawl slots with the existing board adapters."""
from collections import Counter, defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from datetime import datetime, timezone
from queue import Full, Queue
from threading import BoundedSemaphore, Event, Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit
from weakref import WeakValueDictionary
from zlib import crc32

from . import index_dedup, index_match, index_store, source_http
from .boards import ADAPTERS, DETAIL_BOARDS
from .evals.targets import index_coverage
from .collector import PartialBoardRead, collect, collect_boards, collect_changes
from .config import model_configured
from .store import db
from .telemetry import ERROR_DETAIL_LIMIT, event, failure_reason

# Sources read at once. Most sources are on hosts of their own, and host_slot keeps each host at its own cap.
CRAWL_CONCURRENCY = 32
WORKDAY_LANE_CONCURRENCY = 4
CRAWL_HOST_CONCURRENCY = 2
CRAWL_HOST_BACKOFF_SECONDS = 60
# A longer Retry-After would hold the crawl's whole batch, so the crawl retries the host sooner.
CRAWL_HOST_BACKOFF_MAX_SECONDS = 300
# Each crawl reads the details of new requisitions, and rereads each known one once per this many crawls.
KNOWN_DETAIL_REFRESH_CRAWLS = 10

# Crawl reads share the worker's connection pool with workspace runs, so only a few load their known postings at once.
_known_reads = BoundedSemaphore(4)
# A host's slot lives only while a request holds it, and its backoff only until it ends, so neither table grows
# with every site the crawl or harvest has ever read.
_host_slots = WeakValueDictionary()
_host_ready_at = {}
_hosts = Lock()


@contextmanager
def host_slot(url):
    """Cap crawl requests per host and back off a host that answers 429 or 503."""
    host = urlsplit(url).hostname
    with _hosts:
        slot = _host_slots.get(host)
        if slot is None:
            slot = _host_slots[host] = BoundedSemaphore(CRAWL_HOST_CONCURRENCY)
    with slot:
        # Another request can extend the backoff while this one waits.
        while (wait := _host_ready_at.get(host, 0) - monotonic()) > 0:
            sleep(wait)
        try:
            yield
        except HTTPError as error:
            if error.code in (429, 503):
                delay = source_http.retry_after_seconds((error.headers or {}).get("Retry-After", ""), default=0)
                delay = min(max(delay, CRAWL_HOST_BACKOFF_SECONDS), CRAWL_HOST_BACKOFF_MAX_SECONDS)
                with _hosts:
                    now = monotonic()
                    for ended in [other for other, ready in _host_ready_at.items() if ready <= now]:
                        del _host_ready_at[ended]
                    _host_ready_at[host] = max(_host_ready_at.get(host, 0), now + delay)
            raise


def refresh_due(key, slot):
    """Whether this crawl slot rereads a known posting. A posting keeps its turn, so no reread waits longer."""
    turn = int(slot.timestamp()) // (12 * 60 * 60)  # Crawl slots are 12 hours apart.
    return crc32(key.encode()) % KNOWN_DETAIL_REFRESH_CRAWLS == turn % KNOWN_DETAIL_REFRESH_CRAWLS


def read_source(source, *, crawl_slot=None, outcomes=None):
    """Read one board completely, through the crawl's per-host request slots.

    In a crawl, a detail board reads details only for requisitions the index lacks and the refresh share, and
    outcomes collects the pages it found without a posting and the detail reads it made."""
    source_http.request_slot.set(host_slot)
    # A board read from its feed fetches no details, so it has nothing to reuse.
    if crawl_slot is None or source["kind"] not in DETAIL_BOARDS or ADAPTERS[source["kind"]].read_board:
        return collect(source)
    with _known_reads, db(control=True) as conn:
        known = index_store.known_postings(conn, source)
        without_posting = index_store.pages_without_posting(conn, source["id"])
    expired = ADAPTERS[source["kind"]].expired
    refresh = lambda key: refresh_due(key, crawl_slot) or (key in known and expired(known[key]["raw"]))
    outcomes = {} if outcomes is None else outcomes

    def count_reads(postings):
        outcomes["detail_reads"] = sum(known.get(posting["key"]) is not posting for posting in postings)

    try:
        postings = collect(source, known_postings=known, refresh=refresh, without_posting=without_posting,
                           outcomes=outcomes)
    except PartialBoardRead as failure:
        count_reads(failure.postings)
        raise
    count_reads(postings)
    return postings


def read_lanes(sources, crawl_slot, outcomes, check_cancelled):
    """Read every source, yielding results as they finish.

    Workday throttles per egress IP and per tenant, and a read can take minutes. Each proxy IP reads its own tenants
    in a lane of its own, so a slow or throttled tenant holds up only its IP, and the other sources never wait for it.
    """
    groups = defaultdict(list)
    for source in sources:
        lane = source_http.egress_lane(source["url"]) if source["kind"] == "workday" else None
        groups[lane, source["kind"] == "workday"].append(
            (source, {"crawl_slot": crawl_slot, "outcomes": outcomes[source["id"]]}))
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

    def produce(checks, concurrency):
        try:
            for result in collect_boards(checks, read_source, check_cancelled=cancelled, concurrency=concurrency):
                put(result)
            put(None)
        except BaseException as error:  # The consumer raises it and stops every lane.
            if not stopped.is_set():
                put(error)

    with ThreadPoolExecutor(max_workers=len(groups) or 1) as pool:
        for (_, is_workday), checks in groups.items():
            # A proxy IP serves one Workday request at a time, so its lane needs only a few reads in flight.
            pool.submit(copy_context().run, produce, checks, WORKDAY_LANE_CONCURRENCY if is_workday else CRAWL_CONCURRENCY)
        try:
            for _ in range(len(groups)):
                while (result := results.get()) is not None:
                    if isinstance(result, BaseException):
                        raise result
                    yield result
        finally:
            stopped.set()


def read_changes(run, source):
    """Read a change feed from where its last read ended, saving each batch as it arrives, and record its step."""
    slot_token = source_http.request_slot.set(host_slot)
    started, error = monotonic(), None
    totals = Counter(seen=0, new_openings=0, new_versions=0, closed=0, held_for_review=0, feed_leads=0, new_sources=0)
    read = {}
    try:
        for postings, removed, through in collect_changes(source, source["last_complete_read"]):
            batch = index_store.record_changes(run, source, postings, removed, through, read)
            totals.update(batch)
            if batch["held_for_review"]:
                break
    except CancelledError:
        raise
    except Exception as exc:
        error = _error_detail(exc)
        event("index_source_failed", level="warn", reason=failure_reason(exc), kind=source["kind"])
    finally:
        source_http.request_slot.reset(slot_token)
    # Overlapping windows can carry an ad twice, so count each opening the read saved once.
    totals["seen"] = len(read.get("saved", ()))
    totals["feed_leads"] = len(read.get("feed_leads", ()))
    return index_store.record_change_step(run, source, totals, error=error,
                                          duration_ms=round((monotonic() - started) * 1000))


def run_crawl(run):
    def check_cancelled():
        with db(control=True) as conn:
            index_store.check_crawl_claim(conn, run)

    with db(control=True) as conn:
        index_store.register_feeds(conn)
        sources = index_store.crawl_sources(conn, run["id"])
    feeds = [source for source in sources if ADAPTERS[source["kind"]].read_changes]
    boards = [source for source in sources if not ADAPTERS[source["kind"]].read_changes]
    outcomes = {source["id"]: {} for source in sources}
    totals = defaultdict(int)
    for source, duration_ms, postings, failure in read_lanes(boards, run["slot"], outcomes, check_cancelled):
        error = None
        if failure is not None:
            error = _error_detail(failure)
            if not isinstance(failure, PartialBoardRead):
                postings = ()
        pages = outcomes.pop(source["id"])
        # Details read for postings this crawl saved, which is every detail request but the failed ones.
        totals["detail_reads"] += pages.get("detail_reads", 0)
        try:
            step = index_store.record_source_read(run, source, postings, complete=failure is None, error=error,
                                                  duration_ms=duration_ms, gone=pages.get("gone", ()),
                                                  without_posting=pages.get("without_posting", ()))
        except CancelledError:
            raise
        except Exception as exc:
            step = index_store.record_source_read(run, source, (), complete=False,
                                                  error=_error_detail(exc),
                                                  duration_ms=duration_ms)
            failure = exc
        if failure is not None:
            event("index_source_failed", level="warn", reason=failure_reason(failure), kind=source["kind"])
        _add_step(totals, step)
    for source in feeds:
        check_cancelled()
        _add_step(totals, read_changes(run, source))
    totals.update(index_dedup.dedup_new_openings(check_cancelled))
    if model_configured():
        with db(control=True) as conn:
            previous = conn.execute("""
                SELECT coalesce(max(finished_at) FILTER (WHERE state = 'complete'), min(started_at)) AS since
                FROM rolewatch_index.crawl_runs WHERE slot <= %s
            """, (run["slot"],)).fetchone()["since"]
        totals["embedded"], _ = index_match.embed_openings(
            since=previous, check_cancelled=check_cancelled)
    return dict(totals)


def _error_detail(exc):
    return f"{type(exc).__name__}: {str(exc)[:ERROR_DETAIL_LIMIT]}"


def _add_step(totals, step):
    totals["sources"] += 1
    totals["failed_sources"] += step["state"] != "complete"
    for field in ("seen", "new_openings", "new_versions", "closed", "held_for_review", "feed_leads", "new_sources"):
        totals[field] += step[field]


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
