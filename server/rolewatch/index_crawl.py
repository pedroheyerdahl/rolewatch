"""Read every active index source at the crawl slots with the existing board adapters."""
from collections import Counter, defaultdict
from concurrent.futures import CancelledError
from contextlib import contextmanager
from datetime import datetime, timezone
from threading import BoundedSemaphore, Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit
from zlib import crc32

from . import index_store, source_http
from .boards import ADAPTERS, DETAIL_BOARDS
from .evals.targets import index_coverage
from .collector import PartialBoardRead, collect, collect_boards, collect_changes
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


def read_changes(run, source):
    """Read a change feed from where its last read ended, saving each batch as it arrives, and record its step."""
    slot_token = source_http.request_slot.set(host_slot)
    started, error = monotonic(), None
    totals = Counter(seen=0, new_openings=0, new_versions=0, closed=0, held_for_review=0, leads=0, new_sources=0)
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
    detail_reads = []
    checks = [(source, {"crawl_slot": run["slot"], "detail_reads": detail_reads})
              for source in sources if source not in feeds]
    totals = defaultdict(int)
    for source, duration_ms, postings, failure in collect_boards(checks, read_source, check_cancelled=check_cancelled):
        error = None
        if failure is not None:
            error = _error_detail(failure)
            if not isinstance(failure, PartialBoardRead):
                postings = ()
        try:
            step = index_store.record_source_read(run, source, postings, complete=failure is None, error=error,
                                                  duration_ms=duration_ms)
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
    # Details read for postings this crawl saved, which is every detail request but the failed ones.
    totals["detail_reads"] = sum(detail_reads)
    return dict(totals)


def _error_detail(exc):
    return f"{type(exc).__name__}: {str(exc)[:ERROR_DETAIL_LIMIT]}"


def _add_step(totals, step):
    totals["sources"] += 1
    totals["failed_sources"] += step["state"] != "complete"
    for field in ("seen", "new_openings", "new_versions", "closed", "held_for_review", "leads", "new_sources"):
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
