"""Read every active index source at the crawl slots with the existing board adapters, or a chosen subset on demand."""
import argparse
import json
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, CancelledError, ThreadPoolExecutor, wait
from contextvars import copy_context
from datetime import datetime, timedelta, UTC
from heapq import nsmallest
from itertools import takewhile
from queue import Full, Queue
from threading import BoundedSemaphore, Event, Thread
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg

from . import content_hash, extracted, index_coverage, index_match, index_store, paid_usage, source_http, store
from .boards import ADAPTERS, DETAIL_BOARDS, ats_lead, feeds, workday
from .boards.common import opening_path, url_parts
from .collector import DetailHistory, PartialBoardRead, collect, collect_boards, collect_changes, enrich_greenhouse_pay, normalize_board_rows
from .config import INDEX_WORKSPACE_ID, extractor_writer_daily_usd, model_configured
from .store import bind_connection_pool, connection_pool, db
from .telemetry import ERROR_DETAIL_LIMIT, event, failure_reason

# How often a run's reads recheck that the run still holds its claim. Workday reads can wait minutes for a resting lane.
CLAIM_CHECK_SECONDS = 5
# Sources read at once outside the platform and Workday lanes. Each of their hosts lists only a few sources.
CRAWL_CONCURRENCY = 32
# Requests in flight on a platform host (index_store.PLATFORM_HOST_SOURCES): a shared ATS API, such as Greenhouse's,
# that serves every tenant from one endpoint. At two, a platform's thousands of boards read two at a time.
PLATFORM_HOST_CONCURRENCY = 8
# Workday reads per proxy IP at once. The IP's pacing sets how many requests it sends whatever the reads, so more reads
# only interleave their pages: a site's listing then takes several times longer to read, long enough for the employer
# to add or remove jobs midway, and a listing that keeps moving yields only a partial read.
WORKDAY_LANE_CONCURRENCY = 1
DETAILS_PER_PASS = 8
ASHBY_EXACT_PER_READ = 8
DETAIL_POLL_SECONDS = 60
# Employer site reads and generation have their own bounded lane.
EXTRACTOR_LANE_CONCURRENCY = 4
CLOSURE_CHECKS_PER_RUN = 2000
# Each crawl reads the details of new requisitions, and rereads a known one once its details are this old.
KNOWN_DETAIL_REFRESH_AGE = timedelta(days=5)
# Source reads saved at once. A single writer saved about 53 postings a second, which set the pace of a whole crawl.
INDEX_WRITERS = 4
# How often a subset crawl renews its run's lease. A worker renews it on every tick.
LEASE_RENEW_SECONDS = 10

# Crawl reads share the worker's connection pool with workspace runs, so only a few load their known postings at once.
_known_reads = BoundedSemaphore(4)


def _record_fetched(outcomes, postings, known):
    """Record fetched posting keys across attempts and return the count for this attempt."""
    fetched = {posting["key"]: posting for posting in postings if known.get(posting["key"]) is not posting}
    outcomes.setdefault("fetched", {}).update(fetched)
    return len(fetched)


def read_extractor(source, outcomes):
    # A crawl can wait behind another run that just changed this source and its known postings.
    with _known_reads, db(control=True) as conn:
        source = source | index_store.extractor_state(conn, source["id"])
        known = index_store.known_postings(conn, source)
        due = index_store.details_due(conn, source, KNOWN_DETAIL_REFRESH_AGE)
    outcomes["extractor_revision"] = source["read_started_at"]
    site = extracted.PublicSite(source["url"])
    if source["spec"]:
        spec = extracted.ExtractorSpec.model_validate(source["spec"])

        try:
            postings = extracted.crawl(spec, source["name"], source["url"], site.read,
                                       known=known, refresh=due.__contains__, outcomes=outcomes)
            _record_fetched(outcomes, postings, known)
            return postings
        except (extracted.Drift, HTTPError) as error:
            if isinstance(error, HTTPError) and error.code not in (404, 410):
                raise
            if not source["needs_generation"]:
                if isinstance(error, HTTPError):
                    raise extracted.Drift("An extractor listing no longer exists.") from error
                raise
    budget = extractor_writer_daily_usd()
    if not budget or not model_configured():
        raise extracted.GenerationDeferred("Extractor generation is disabled.")
    with db(control=True) as conn:
        if not index_store.claim_extractor_generation(conn, source["id"], source["read_started_at"]):
            raise extracted.GenerationDeferred("Extractor generation is already claimed or the source changed.")
    outcomes["generation_attempt"] = True
    with (store.bind_workspace(INDEX_WORKSPACE_ID),
          paid_usage.daily_budget(extracted.WRITER_BUDGET, budget)):
        spec, postings = extracted.generate(site, source, known, outcomes)
    outcomes["extractor_spec"] = spec.model_dump(mode="json")
    _record_fetched(outcomes, postings, known)
    return postings


def read_source(source, *, outcomes):
    """Read one board completely, through the crawl's per-host request slots.

    A detail board reads details only for requisitions the index lacks and known ones due a reread, and outcomes
    collects when the read began, the pages it found without a posting and the detail reads it made."""
    # A throttled board is read again later, and keeps the start of its first read.
    outcomes.setdefault("started", datetime.now(UTC))
    if source["kind"] == "extracted":
        return read_extractor(source, outcomes)
    if source.get("discovery_exact"):
        postings = collect(source)
        with _known_reads, db(control=True) as conn:
            targets = index_store.discovery_exact_targets(conn, source["id"], [p["key"] for p in postings], ASHBY_EXACT_PER_READ)
        for target in targets:
            key = target["posting_key"]
            try:
                raw = feeds.ashby_exact(source["url"], key.rsplit(":", 1)[-1])
            except (OSError, ValueError) as error:
                outcomes.setdefault("retry", set()).add(key)
                event("discovery_exact_read_failed", level="warn", reason=failure_reason(error))
                continue
            if raw is None:
                outcomes.setdefault("gone", set()).add(key)
            else:
                postings.extend(normalize_board_rows(source, [raw]))
        return postings
    if source["kind"] == "greenhouse" and source.get("watched"):
        postings = collect(source)
        with _known_reads, db(control=True) as conn:
            known = index_store.greenhouse_pay_revisions(conn, source["id"])
        unchecked = [i for i, posting in enumerate(postings) if "pay_input_ranges" not in posting["raw"]
                     and (revision := posting["raw"].get("updated_at"))
                     and revision != known.get(posting["key"], (None, None))[0]]
        attempt = outcomes["started"].isoformat()
        for i in nsmallest(5, unchecked, key=lambda i: content_hash.digest([attempt, postings[i]["key"]])):
            try:
                postings[i] = enrich_greenhouse_pay(source, postings[i])
            except (OSError, ValueError) as error:
                reason = failure_reason(error)
                event("greenhouse_pay_unavailable", level="warn", reason=reason)
                if reason == "rate_limited":
                    break
        return postings
    # A board read from its feed fetches no details, so it has nothing to reuse.
    if source["kind"] not in DETAIL_BOARDS or ADAPTERS[source["kind"]].read_board:
        return collect(source)
    with _known_reads, db(control=True) as conn:
        known = index_store.known_postings(conn, source)
        pages = index_store.pages_without_posting(conn, source["id"])
        due = index_store.details_due(conn, source, KNOWN_DETAIL_REFRESH_AGE)
        saved = index_store.watched_applications(conn, source) if source["kind"] == "workday" else []
    expired = ADAPTERS[source["kind"]].expired
    refresh = lambda key: key in due or (key in known and expired(known[key]["raw"]))

    try:
        postings = collect(source, history=DetailHistory(known, refresh, pages, saved), outcomes=outcomes)
    except PartialBoardRead as failure:
        outcomes["detail_reads"] = _record_fetched(outcomes, failure.postings, known)
        raise
    outcomes["detail_reads"] = _record_fetched(outcomes, postings, known)
    return postings


def lanes(sources):
    """Group a crawl's board sources by what paces their reads, with the reads each group runs at once.

    Workday throttles per egress IP and per tenant, and a read can take minutes, so each proxy IP reads its tenants in
    a lane of its own. A platform host reads its tenants in a lane as wide as its request cap. Extractor sites take a
    separate lane so employer reads and generation leave other boards free to read."""
    groups = defaultdict(list)
    for source in sources:
        if source["kind"] == "workday":
            lane = "workday", source_http.egress_lane(source["url"]), WORKDAY_LANE_CONCURRENCY
        elif source["kind"] == "extracted":
            lane = "extracted", None, EXTRACTOR_LANE_CONCURRENCY
        elif source["platform"]:
            lane = "host", urlsplit(source["url"]).hostname, PLATFORM_HOST_CONCURRENCY
        else:
            lane = "shared", None, CRAWL_CONCURRENCY
        groups[lane].append(source)
    return groups


def read_lanes(sources, outcomes, check_cancelled, *, stop_when=None, rolling=False):  # noqa: C901
    """Read every board source in its lane, yielding results as they finish.

    Once stop_when() is true, lanes start no new reads, and reads in flight end as partial reads. A rolling run's
    Workday reads wait out a resting lane, since its end stops the wait."""
    groups = lanes(sources)
    # Bounded, so lanes never read far ahead of the writers, and a deploy rereads only a few finished reads.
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
                    raise CancelledError from None

    def produce(sources, concurrency):
        checks = ((source, {"outcomes": outcomes[source["id"]]}) for source in sources)
        if stop_when:
            source_http.stop_reads.set(stop_when)
            checks = takewhile(lambda _: not stop_when(), checks)
        try:
            # Other runs keep the bounded wait and second pass, so a subset never holds off the scheduled crawl.
            for result in collect_boards(checks, read_source, check_cancelled=cancelled, concurrency=concurrency,
                                         workday_wait=None if rolling else workday.INLINE_WAIT):
                put(result)
            put(None)
        except BaseException as error:  # The consumer raises it and stops every lane.
            if not stopped.is_set():
                put(error)

    with ThreadPoolExecutor(max_workers=len(groups) or 1) as pool:
        for (_, _, concurrency), lane_sources in groups.items():
            pool.submit(copy_context().run, produce, lane_sources, concurrency)
        try:
            for _ in range(len(groups)):
                while (result := results.get()) is not None:
                    if isinstance(result, BaseException):
                        raise result
                    yield result
        finally:
            stopped.set()


def save_read(run, source, duration_ms, postings, failure, pages):
    """Save one board read and its step."""
    partial = isinstance(failure, PartialBoardRead)
    error = _error_detail(failure) if failure is not None else None
    if failure is not None and not partial:
        postings = ()
    drift = isinstance(failure, extracted.Drift) and not pages.get("generation_attempt")
    # A read the run's stop cut short keeps what it fetched, and is no failure of its source.
    stopped = partial and isinstance(failure.__cause__, source_http.ReadStopped)
    revision = pages.get("extractor_revision")
    gone = pages.get("gone", ()) if failure is None else ()
    if partial and source["kind"] == "workday":
        gone = failure.closed_keys
    fetched_details = pages.get("fetched")
    if fetched_details:
        # A retry can reuse a saved listing after an earlier attempt fetched its full detail.
        postings = [fetched_details.get(posting["key"], posting) for posting in postings]
    try:
        step = index_store.record_source_read(run, source, postings, complete=failure is None, error=error,
                                              duration_ms=duration_ms, started=pages["started"],
                                              gone=gone,
                                              without_posting=pages.get("without_posting", ()),
                                              retry=pages.get("retry", ()),
                                              fetched=fetched_details.keys() if fetched_details is not None else None,
                                              extractor_spec=pages.get("extractor_spec"), extractor_drift=drift,
                                              extractor_revision=revision,
                                              generation_deferred=isinstance(
                                                  failure, (extracted.GenerationDeferred, paid_usage.PaidUsageLimit)),
                                              extractor_terminal=isinstance(failure, extracted.Unsupported),
                                              stopped=stopped)
    except CancelledError:
        raise
    except Exception as exc:
        step = index_store.record_source_read(run, source, (), complete=False, error=_error_detail(exc),
                                              duration_ms=duration_ms, started=pages["started"],
                                              extractor_revision=revision)
        failure, stopped = exc, False  # A failed save is a failure, whatever ended the read.
    if failure is not None and not stopped:
        event("index_source_failed", level="warn", reason=failure_reason(failure), kind=source["kind"])
    # Details read for postings this crawl saved, which is every detail request but the failed ones.
    return {**step, "stopped": stopped, "detail_reads": pages.get("detail_reads", 0),
            "extractor_reads": source["kind"] == "extracted", "extractor_drifted": drift,
            "extractor_empty_shells": isinstance(failure, extracted.NeedsRendering)}


def read_changes(run, source):
    """Read a change feed from where its last read ended, saving each batch as it arrives, and record its step."""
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
    # Overlapping windows can carry an ad twice, so count each opening the read saved once.
    totals["seen"] = len(read.get("saved", ()))
    totals["feed_leads"] = len(read.get("feed_leads", ()))
    return index_store.record_change_step(run, source, totals, error=error,
                                          duration_ms=round((monotonic() - started) * 1000))


def run_crawl(run):  # noqa: C901
    """Read the run's boards in their lanes, saving each read as it finishes, then its change feeds.

    Feeds read last because a feed ad joins the opening of the employer posting it links, which the boards save.
    A scheduled run of slow sites or of Workday reads the sites least recently read in full first, until the next
    slot comes. It then ends with what it saved, and the next run starts with the sites it left.
    When the worker drains for a deploy, reads in flight end and save what they fetched, and the run stops without
    ending, so the next worker resumes it and rereads those sites, reusing the details they saved."""
    full = run["source_ids"] is None
    rolling = full and run["scope"] != "boards"
    checked = [0.0]

    def handed_over():
        return index_store.due_slot(datetime.now(UTC)) > run["slot"]

    def stopped():
        return store.worker_draining() or (rolling and handed_over())

    def check_cancelled():
        store.check_worker_stopping()
        if monotonic() - checked[0] >= CLAIM_CHECK_SECONDS:
            with db(control=True) as conn:
                index_store.check_crawl_claim(conn, run)
            checked[0] = monotonic()

    generate = bool(extractor_writer_daily_usd() and model_configured()) and run["scope"] == "boards"
    closure_checks = rolling and run["scope"] == "workday"

    with db(control=True) as conn:
        if run["scope"] == "boards":
            index_store.register_feeds(conn)
        if generate and full:
            index_store.check_crawl_claim(conn, run, lock=True)
            index_store.queue_extractors(conn, index_store.coverage_misses(conn, ("audit",)))
        if closure_checks:
            conn.execute("DELETE FROM rolewatch_index.workday_details WHERE expires_at<=now()")
            index_store.request_closure_checks(conn)
        sources = index_store.crawl_sources(conn, run, generate_extractors=generate)
    if closure_checks:
        collect_workday_details(check_cancelled, stopped)
        next_details = monotonic() + DETAIL_POLL_SECONDS
    feeds, boards = [], []
    for source in sources:
        adapter = ADAPTERS.get(source["kind"])
        (feeds if adapter and adapter.read_changes else boards).append(source)
    platforms = {urlsplit(source["url"]).hostname for source in boards if source["platform"]}
    # Every thread the crawl starts copies this context, so all its requests share these slots.
    slots = source_http.request_slot.set(source_http.HostSlots(dict.fromkeys(platforms, PLATFORM_HOST_CONCURRENCY)))
    outcomes = {source["id"]: {} for source in boards}
    totals = defaultdict(int)
    try:
        with (paid_usage.bind_provider_claim_check(lambda conn: index_store.check_crawl_claim(conn, run)),
              ThreadPoolExecutor(max_workers=INDEX_WRITERS) as writers):
            # Due page checks progress even when a board read cannot start or finish in this slot.
            feed_closures = writers.submit(copy_context().run, check_closure_candidates, check_cancelled,
                                           stopped) if closure_checks else None
            writing = set()
            for source, duration_ms, postings, failure in read_lanes(boards, outcomes, check_cancelled,
                                                                     stop_when=stopped, rolling=rolling):
                if closure_checks and monotonic() >= next_details:
                    collect_workday_details(check_cancelled, stopped)
                    next_details = monotonic() + DETAIL_POLL_SECONDS
                if isinstance(failure, source_http.ReadStopped):
                    continue  # Stopped before it fetched anything, so the next run reads it first.
                if len(writing) >= INDEX_WRITERS:
                    # While every writer is busy, finished reads wait in the lanes' bounded queue and the lanes hold.
                    done, writing = wait(writing, return_when=FIRST_COMPLETED)
                    for future in done:
                        _add_step(totals, future.result())
                writing.add(writers.submit(copy_context().run, save_read, run, source, duration_ms, postings, failure,
                                           outcomes.pop(source["id"])))
            if rolling:
                totals["left_unread"] = len(outcomes)
            for future in writing:
                _add_step(totals, future.result())
            if feed_closures is not None:
                for field, count in feed_closures.result().items():
                    totals[field] += count
        if store.worker_draining():
            raise CancelledError  # Its reads are saved, and the next worker resumes the run.
        for source in feeds:
            check_cancelled()
            _add_step(totals, read_changes(run, source))
    finally:
        source_http.request_slot.reset(slots)
    return dict(totals)


def collect_workday_details(check_cancelled, stop_when):
    """Bound extra requests on the rolling crawl and respect each egress lane's rest."""
    context = workday.request_context(check_cancelled, max_wait=0)
    context.run(source_http.stop_reads.set, stop_when)
    for _ in range(DETAILS_PER_PASS):
        if stop_when() or not (request := index_store.claim_workday_detail()):
            return
        listing = request["posting"]
        if listing is None:
            index_store.finish_workday_detail(request)
            event("workday_detail_version_missing", level="warn")
            continue
        try:
            lead = ats_lead(listing["url"])
            if not lead or lead[0]["kind"] != "workday":
                raise ValueError("Missing Workday listing")
            pages = context.run(collect, lead[0], exact_urls=[listing["url"]])
            if len(pages) != 1 or pages[0]["key"] != listing["key"]:
                raise ValueError("Workday could not verify this requisition")
            detail = store.screening_posting(store.normalize_screening_posting(pages[0]))
        except source_http.ReadStopped:
            return
        except workday.WorkdayRateLimited as exc:
            # A refused request counts. Finding the lane already resting does not.
            index_store.finish_workday_detail(request, throttled=None if exc.attempted else exc.remaining)
        except (OSError, ValueError, TypeError) as exc:
            event("workday_detail_failed", level="warn", reason=failure_reason(exc))
            index_store.finish_workday_detail(request)
        else:
            index_store.finish_workday_detail(request, detail)


def check_closure_candidates(check_cancelled, stop_when):
    """Verify due candidates that are still unresolved when their board's turn comes."""
    with db(control=True) as conn:
        candidates = index_store.due_closure_candidates(conn, CLOSURE_CHECKS_PER_RUN)
    by_source = defaultdict(list)
    for row in candidates:
        by_source[row["source_id"]].append(row)

    def check_board(selected):
        first = selected[0]
        source = {"id": first["source_id"], "kind": first["kind"], "url": first["source_url"], "name": first["name"]}
        with db(control=True) as conn:
            rows = index_store.unresolved_closure_candidates(conn, source["id"], [row["posting_key"] for row in selected])
        checks = {}
        for row in rows:
            try:
                path = workday._detail_path(opening_path(url_parts(row["url"])))
                started = datetime.now(UTC)
                page = ADAPTERS["workday"].fetch_detail(source, path)
            except (workday.WorkdayRateLimited, source_http.ReadStopped):
                break
            except (AttributeError, OSError, ValueError, TypeError):
                continue  # Still a candidate.
            posting = None if page is None else normalize_board_rows(source, [page])[0]
            if posting is None or posting["key"] == row["posting_key"]:
                checks[row["posting_key"]] = started, posting
        if checks:
            return index_store.record_closure_checks(source, {row["posting_key"]: row for row in rows}, checks)
        return {}

    def check_lane(boards):
        totals = Counter(checked_live=0, checked_closed=0)
        for rows in boards:
            if stop_when():
                break
            totals.update(check_board(rows))
        return totals

    context = workday.request_context(check_cancelled, max_wait=None)
    context.run(source_http.stop_reads.set, stop_when)
    by_lane = defaultdict(list)
    for rows in by_source.values():
        by_lane[source_http.egress_lane(rows[0]["source_url"])].append(rows)
    totals = Counter(checked_live=0, checked_closed=0)
    with ThreadPoolExecutor(max_workers=len(by_lane) or 1) as pool:
        for result in pool.map(lambda boards: context.copy().run(check_lane, boards), by_lane.values()):
            totals.update(result)
    return dict(totals)


def embed_tick():
    """Build any missing search index, then embed the open postings that have no embedding, on the worker's own
    schedule instead of when a crawl ends.
    Returns how many it embedded, so the worker chains the next pass while embeddings are still catching up."""
    if not model_configured():
        return 0
    try:
        index_match.ensure_search_indexes()
    except psycopg.Error as exc:
        # Ranking stays exact without the index, only slower. The next pass retries the build.
        event("index_search_index_failed", level="warn", reason=failure_reason(exc))
    try:
        return index_match.embed_openings(store.check_worker_stopping)
    except CancelledError:
        return 0  # The worker is stopping.
    except Exception as exc:
        # A bad reply must not stop the worker. The next hourly pass retries the postings left.
        event("index_embedding_failed", level="warn", reason=failure_reason(exc))
        return 0


def _error_detail(exc):
    return f"{type(exc).__name__}: {str(exc)[:ERROR_DETAIL_LIMIT]}"


def _add_step(totals, step):
    totals["sources"] += 1
    totals["failed_sources"] += step["state"] != "complete" and not step.get("stopped")
    for field in ("seen", "new_openings", "new_versions", "closed", "held_for_review", "feed_leads", "new_sources",
                  "write_ms", "detail_reads", "extractor_reads", "extractor_drifted", "extractor_specs_accepted",
                  "extractor_empty_shells"):
        totals[field] += step.get(field, 0)


def crawl_tick(worker_id, scope, *, now=None):
    """Queue the latest slot's crawl of the scope (one of CRAWL_SCOPES) and run any one this worker can claim."""
    now = now or datetime.now(UTC)
    with db(control=True) as conn:
        index_store.queue_crawl(conn, index_store.due_slot(now), scope)
        run = index_store.claim_crawl(conn, worker_id, scope)
    if run is not None:
        finish(run)
    elif scope == "workday":
        collect_workday_details(store.check_worker_stopping, store.worker_draining)


def finish(run):
    """Run a claimed crawl to its end and report it. Returns its totals, or None when it failed or was taken over."""
    started = monotonic()
    try:
        totals = run_crawl(run)
    except CancelledError:
        return None
    except Exception as exc:
        event("index_crawl_failed", level="error", reason=failure_reason(exc))
        totals = None
    try:
        with db(control=True) as conn:
            index_store.finish_crawl(conn, run, "failed" if totals is None else "complete", totals)
    except CancelledError:
        return None
    if totals is None:
        return None
    totals["duration_ms"] = round((monotonic() - started) * 1000)
    event("index_crawl_completed", scope=run["scope"], **totals)
    if run["source_ids"] is None and run["scope"] == "boards":
        try:
            index_coverage.after_crawl(run["id"])
        except Exception as exc:
            event("index_coverage_failed", level="warn", reason=failure_reason(exc))
    return totals


def crawl_subset(*, kinds=(), hosts=(), source_ids=(), limit=None):
    """Crawl the chosen active sources now, in this process, as a run of their own. Returns the run and its totals.

    The run reads and saves like a scheduled crawl, and another worker resumes it if this process stops."""
    worker_id = uuid4()
    with db(control=True) as conn:
        run = index_store.start_crawl(conn, worker_id, kinds=kinds, hosts=hosts, source_ids=source_ids, limit=limit)
    if run is None:
        return None, None
    renewed = Event()

    def renew():
        while not renewed.wait(LEASE_RENEW_SECONDS):
            with db(control=True) as conn:
                index_store.renew_crawl_lease(conn, worker_id)

    Thread(target=copy_context().run, args=(renew,), daemon=True).start()  # Renew on the caller's database.
    try:
        return run, finish(run)
    finally:
        renewed.set()


def refresh_watched(run):
    """Use the shared crawl, coalescing concurrent workspace requests for the same sources."""
    started = run["collection_started_at"]
    while True:
        with db() as workspace:
            store.check_run_cancelled(workspace, run["id"])
            sources, failed = index_store.watched_refresh_state(workspace, started)
            if not sources:
                return failed
        # The dedicated session releases its locks when it closes, including on cancellation.
        with store.connect(store.current_conninfo(), autocommit=True) as conn:
            locks = conn.execute("""SELECT pg_try_advisory_lock(hashtextextended('watch:' || id, 0))
                                    FROM unnest(%s::bigint[]) AS source(id) ORDER BY id""", (sources,))
            if all(locked for locked, in locks):
                with db() as workspace:
                    store.check_run_cancelled(workspace, run["id"])
                    due, failed = index_store.watched_refresh_state(workspace, started)
                due = set(sources).intersection(due)
                if not due:
                    return failed
                _, totals = crawl_subset(source_ids=due)
                return failed or totals is None or bool(totals.get("failed_sources"))
        sleep(1)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Crawl a chosen subset of the index's active sources now and "
                                                 "report where the time went.")
    parser.add_argument("command", nargs="?", choices=("facts-backlog",))
    parser.add_argument("--kind", action="append", default=[], help="A source kind, such as greenhouse. Repeatable.")
    parser.add_argument("--host", action="append", default=[], help="A source host, such as api.ashbyhq.com. "
                                                                     "Repeatable.")
    parser.add_argument("--source", action="append", type=int, default=[], help="A source ID. Repeatable.")
    parser.add_argument("--limit", type=int, help="Crawl at most this many of the matching sources, chosen at random.")
    args = parser.parse_args(argv)
    if args.command == "facts-backlog":
        from .index_facts import run_index_facts

        if args.kind or args.host or args.source or args.limit is not None:
            parser.error("facts-backlog does not take source filters")
        with connection_pool() as pool, bind_connection_pool(pool):
            report = run_index_facts(announce=lambda line: print(line, flush=True))
            if report is not None:
                print(json.dumps(report, indent=2))
        return
    if not (args.kind or args.host or args.source or args.limit):
        parser.error("choose sources with --kind, --host, --source or --limit")
    with connection_pool(max_size=INDEX_WRITERS + 8) as pool, bind_connection_pool(pool):
        run, totals = crawl_subset(kinds=args.kind, hosts=args.host, source_ids=args.source, limit=args.limit)
    if run is None:
        raise SystemExit("No active source matches.")
    if totals is None:
        raise SystemExit(f"Crawl run {run['id']} failed or was taken over. See the index_crawl events.")
    with db(control=True) as conn:
        report = index_store.crawl_report(conn, run["id"])
    columns = ("sources", "failed", "postings", "new", "read_s", "slowest_read_s", "write_s")
    print(f"Crawl run {run['id']}: {len(run['source_ids'])} sources in {totals['duration_ms'] / 1000:.1f} s")
    print(f"{'kind':<16}" + "".join(f"{column:>16}" for column in columns))
    for row in report:
        print(f"{row['kind']:<16}" + "".join(f"{row[column]:>16}" for column in columns))


if __name__ == "__main__":
    main()
