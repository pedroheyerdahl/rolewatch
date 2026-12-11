"""Read every active index source at the crawl slots with the existing board adapters, or a chosen subset on demand."""
import argparse
import json
import math
import sys
import traceback
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, CancelledError, ThreadPoolExecutor, wait
from contextlib import contextmanager, nullcontext
from contextvars import copy_context
from datetime import datetime, timedelta, UTC
from decimal import Decimal
from itertools import takewhile
from queue import Full, Queue
from threading import BoundedSemaphore, Event, Thread
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from openai import OpenAI

from . import (ai_steps, description_facts, extracted, index_coverage, index_dedup, index_facts_batch, index_match,
               index_store, index_version, paid_usage, read_reuse, source_http, store)
from .boards import ADAPTERS, DETAIL_BOARDS, workday
from .boards.common import opening_path, url_parts
from .collector import PartialBoardRead, _normalize_board_rows, collect, collect_boards, collect_changes
from .config import INDEX_WORKSPACE_ID, extractor_writer_daily_usd, index_facts_daily_usd, model_configured
from .posting_facts import PostingFacts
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
# Employer site reads and generation have their own bounded lane.
EXTRACTOR_LANE_CONCURRENCY = 4
# Closure checks per proxy IP at once. Each reads one page, so they interleave without harm.
CLOSURE_CHECK_CONCURRENCY = 4
# Closure candidates a rolling Workday run checks at most before its sites (those due), and after them if it reads them
# all before the next slot (the others), so neither delays its site reads by more than a share of a day's capacity.
CLOSURE_CHECKS_PER_RUN = 2000
# Each crawl reads the details of new requisitions, and rereads a known one once its details are this old.
KNOWN_DETAIL_REFRESH_AGE = timedelta(days=5)
# Source reads saved at once. A single writer saved about 53 postings a second, which set the pace of a whole crawl.
INDEX_WRITERS = 4
# Location keys one facts scan computes. A rules change recomputes them over several scans, keeping the rest meanwhile.
KEYS_PER_SCAN = 50_000
# How often a subset crawl renews its run's lease. A worker renews it on every tick.
LEASE_RENEW_SECONDS = 10
BUSY = "Another process is processing index description facts."
# Backlog projection from the isolated arm at Standard rates, priced at the Batch rate.
DESCRIPTION_FACTS_COST = Decimal("0.0000903")

# Crawl reads share the worker's connection pool with workspace runs, so only a few load their known postings at once.
_known_reads = BoundedSemaphore(4)


def _record_fetched(outcomes, postings, known):
    """Add the keys of the postings a read fetched, rather than reused from known, to outcomes["fetched"]."""
    reused = {id(posting) for posting in known.values()}
    outcomes.setdefault("fetched", set()).update(posting["key"] for posting in postings if id(posting) not in reused)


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
    # A board read from its feed fetches no details, so it has nothing to reuse.
    if source["kind"] not in DETAIL_BOARDS or ADAPTERS[source["kind"]].read_board:
        return collect(source)
    with _known_reads, db(control=True) as conn:
        known = index_store.known_postings(conn, source)
        pages = index_store.pages_without_posting(conn, source["id"])
        due = index_store.details_due(conn, source, KNOWN_DETAIL_REFRESH_AGE)
    expired = ADAPTERS[source["kind"]].expired
    refresh = lambda key: key in due or (key in known and expired(known[key]["raw"]))

    def count_reads(postings):
        outcomes["detail_reads"] = sum(known.get(posting["key"]) is not posting for posting in postings)
        _record_fetched(outcomes, postings, known)

    try:
        postings = collect(source, known_postings=known, refresh=refresh, without_posting=set(pages),
                           retry_pages=[key for key, retry in pages.items() if retry], outcomes=outcomes)
    except PartialBoardRead as failure:
        count_reads(failure.postings)
        raise
    count_reads(postings)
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
    error = None
    if failure is not None:
        error = _error_detail(failure)
        if not isinstance(failure, PartialBoardRead):
            postings = ()
    generation = pages.get("generation_attempt", False)
    drift = isinstance(failure, extracted.Drift) and not generation
    terminal = isinstance(failure, extracted.Unsupported)
    # A read the run's stop cut short keeps what it fetched, and is no failure of its source.
    stopped = isinstance(failure, PartialBoardRead) and isinstance(failure.__cause__, source_http.ReadStopped)
    revision = pages.get("extractor_revision")
    try:
        step = index_store.record_source_read(run, source, postings, complete=failure is None, error=error,
                                              duration_ms=duration_ms, started=pages["started"],
                                              gone=pages.get("gone", ()) if failure is None else (),
                                              without_posting=pages.get("without_posting", ()),
                                              retry=pages.get("retry", ()),
                                              fetched=pages.get("fetched"),
                                              extractor_spec=pages.get("extractor_spec"), extractor_drift=drift,
                                              extractor_revision=revision,
                                              generation_deferred=isinstance(
                                                  failure, (extracted.GenerationDeferred, paid_usage.PaidUsageLimit)),
                                              extractor_terminal=terminal, stopped=stopped)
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


RETRY = object()  # run_index_facts returns it when another process held the lease.
SCAN_WINDOW = index_facts_batch.MAX_BATCHES * 20_000  # Unread versions one selection looks at: a full set of batches.


def unread_backlogs(conn, step_digest, limit):
    """The first `limit` unread versions by read key, in three backlogs read in order: the ones a search ranked
    (demanded), then those whose board leaves the mode or hiring area undetermined, then the board-tagged rest. Even
    complete board tags can wrongly exclude an opening, so they go behind missing fields.

    Reads drop a version out of the unread set as they save, so the next selection continues where this one stopped,
    and a restart costs one window's scan, not the whole index's."""
    demanded, undetermined, board_tagged = {}, {}, {}
    for number, (row, board) in enumerate(index_store.unread_versions(conn, step_digest)):
        if number >= limit:
            break
        if number % 500 == 0:
            store.check_worker_stopping()
        if row["demanded"]:
            target = demanded
        elif board is None or index_store.needs_description_facts(board):
            target = undetermined
        else:
            target = board_tagged
        target.setdefault(row["read_digest"], (row["opening_id"], row["version"]))
    undetermined = {key: candidate for key, candidate in undetermined.items() if key not in demanded}
    return demanded, undetermined, {key: candidate for key, candidate in board_tagged.items()
                                    if key not in demanded and key not in undetermined}


CARRY_PAGE = 500


def carry_reads(step, backlogs, *, save=True):
    """Carry earlier reads that the step's current digest still holds to the backlogs' versions, a page at a time, and
    drop the carried versions from the backlogs. Returns how many carried."""
    carried = 0
    for backlog in backlogs:
        keys = list(backlog)
        for start in range(0, len(keys), CARRY_PAGE):
            store.check_worker_stopping()
            page = {key: backlog[key] for key in keys[start:start + CARRY_PAGE]}
            with db(control=True) as conn:
                kept = read_reuse.carry_versions(conn, step, page, save=save)
            for key in kept:
                del backlog[key]
            carried += len(kept)
    if carried:
        event("index_location_reads_carried", reads=carried, saved=save)
    return carried


DETAIL_CONCURRENCY = 8
# Detail reads one selection makes. Steady state needs a few hundred a day; the rest wait for the next selection.
DETAIL_READS_PER_SELECTION = 200


def settle_silent(backlogs, *, save=True):
    """Settle the backlogs' versions whose description names no work mode, a page at a time, with no model read, and
    drop them from the backlogs. A board-remote one whose description states who may apply from where takes the detail
    read first, which screening then reuses, and stays unread when that read fails or the budget is spent. Returns how
    many settled."""
    step = description_facts.LOCATION_STEP
    location = ai_steps.digests([step])[step]
    settled, details = 0, {}
    for backlog in backlogs:
        keys = list(backlog)
        for start in range(0, len(keys), CARRY_PAGE):
            store.check_worker_stopping()
            page = {key: backlog[key] for key in keys[start:start + CARRY_PAGE]}
            with db(control=True) as conn:
                postings = index_store.postings_for_facts(conn, page.values(), active=True, board=True)
            silent = []
            for key, ref in page.items():
                if (posting := postings.get(ref)) is None or not description_facts.location_silent(posting):
                    continue
                del backlog[key]
                if posting["board_facts"] is None:  # Settled once its board facts are read, which decide the detail read.
                    continue
                if description_facts.needs_detail_read(PostingFacts.model_validate(posting["board_facts"]),
                                                       posting["description"]):
                    if len(details) < DETAIL_READS_PER_SELECTION:
                        details[key] = posting
                else:
                    silent.append(key)
            if save and silent:
                with db(control=True) as conn:
                    for key in silent:
                        store.save_posting_facts(location, key, description_facts.silent_location_facts(), conn=conn)
            settled += len(silent)
    if save and details:
        settled += read_details(details)
    if settled or details:
        event("index_location_reads_settled", reads=settled, detail_due=len(details), saved=save)
    return settled


def read_details(postings):
    """Read the detail facts of these silent board-remote postings at once, under the index budget, and settle their
    location read beside each. Returns how many settled."""
    location, detail = ai_steps.digests([description_facts.LOCATION_STEP, description_facts.STEP]).values()
    reading_digest = ai_steps.reading_digests([description_facts.STEP])[description_facts.STEP]

    def read(key, posting):
        with store.bind_workspace(INDEX_WORKSPACE_ID):
            with store.claim_posting_facts(detail, key):  # A screening or another poll reading it meanwhile wins.
                if store.saved_posting_facts(detail, key) is None:
                    facts, reading = description_facts.extract(posting, description_facts.STEP)
                    store.save_posting_facts(detail, key, facts, (reading_digest, reading))
            store.save_posting_facts(location, key, description_facts.silent_location_facts())

    settled = 0
    with ThreadPoolExecutor(max_workers=DETAIL_CONCURRENCY) as pool:
        futures = [pool.submit(copy_context().run, read, key, posting) for key, posting in postings.items()]
        for future in futures:
            try:
                future.result()
                settled += 1
            except paid_usage.PaidUsageLimit:
                for pending in futures:
                    pending.cancel()
            except CancelledError:
                pass
            except Exception as exc:  # The read waits for the next selection.
                event("index_detail_read_failed", level="warn", reason=failure_reason(exc))
    return settled


def coverage_counts(conn, step_digest):
    """Count the open index's description coverage by source kind. A saved read that no longer parses is silent."""
    counts = defaultdict(lambda: Counter(open=0, unread=0, silent=0))
    for number, row in enumerate(index_store.coverage_rows(conn, step_digest)):
        if number % 500 == 0:
            store.check_worker_stopping()
        count = counts[row["kind"]]
        count["open"] += 1
        if row["facts"] is None:
            count["unread"] += 1
            continue
        facts = index_version.saved_facts(row["facts"])
        count["silent"] += facts is None or index_store.needs_description_facts(facts)
    return counts


def location_keys_scan(conn):
    """Compute the location keys of read versions whose keys are missing or stale, at most KEYS_PER_SCAN, so matching
    can leave out the searches their facts rule out before ranking."""
    location, detail = index_match.fact_steps()
    with db(control=True) as registry:
        scan_id = index_store.start_location_keys_scan(registry)
    # Taken before the scan reads, so every read saved by an older transaction is in what it reads.
    horizon = conn.execute("SELECT pg_snapshot_xmin(pg_current_snapshot()) AS xmin").fetchone()["xmin"]
    due, left = [], []
    for number, row in enumerate(index_store.keys_due_versions(conn, location, detail,
                                                                index_match.location_keys_revision())):
        if number % 500 == 0:
            store.check_worker_stopping()
        (due if len(due) < KEYS_PER_SCAN else left).append(row["opening_id"])
    return index_store.LocationKeys(scan_id, horizon, index_match.location_key_rows(conn, due), left)


def description_coverage(counts):
    read = counts["open"] - counts["unread"]
    return {
        "open": counts["open"],
        "unread": counts["unread"],
        "silent": counts["silent"],
        "unread_share": counts["unread"] / counts["open"] if counts["open"] else None,
        "silent_share": counts["silent"] / read if read else None,
    }


@contextmanager
def description_facts_claim():
    """Hold the index's facts lease for one provider step, or yield None while another process holds it."""
    claim_id = uuid4()
    with db(control=True) as conn:
        claimed = index_store.claim_description_facts(conn, claim_id)
    try:
        yield claim_id if claimed else None
    finally:
        if claimed:
            with db(control=True) as conn:
                index_store.release_description_facts(conn, claim_id)


def run_index_facts(budget, *, announce=None, select=False):
    """Collect the batches in flight. Then, when selecting or when one completed, submit more batches of unread versions
    while the day's budget has room, up to MAX_BATCHES in flight, and save the coverage on the latest crawl.

    Selection and coverage read stored keys, not posting text, so they take seconds and hold no lease. Only the
    provider steps hold the facts lease."""
    step = description_facts.LOCATION_STEP
    step_digest = ai_steps.digests((step,))[step]
    if announce and budget > 0 and not model_configured():
        raise RuntimeError("Set OPENAI_API_KEY to run the description facts backlog")
    with (OpenAI(timeout=60, max_retries=0) if model_configured() else nullcontext()) as client, \
            paid_usage.daily_budget(index_facts_batch.BUDGET, budget):
        jobs, settled = [], []
        # A zero-budget backlog report makes no paid call, so it leaves pending batches to the worker.
        if client and not (announce and budget <= 0):
            with description_facts_claim() as claim_id:
                if claim_id is None:
                    if announce:
                        announce(BUSY)
                    else:
                        return RETRY  # Another process is collecting or submitting.
                else:
                    # Read the batches under the lease, so a collector never settles a batch another process replaced.
                    with db(control=True) as conn:
                        jobs = index_facts_batch.pending(conn)
                    settled = [index_facts_batch.collect(client, job, claim_id) for job in jobs]
        in_flight = len(jobs) - sum(map(bool, settled))
        if not (select or any(settled) or announce):
            return
        with db(control=True) as conn:
            capacity = in_flight < index_facts_batch.MAX_BATCHES
            funded = budget > 0 and client is not None and \
                paid_usage.remaining_index_budget(conn) >= index_facts_batch.minimum_cost()
            # Even with no budget to read, or batches in flight, each new crawl gets the coverage report.
            # The counts go on the crawl chosen before them, so a crawl ending meanwhile stays due.
            crawl = index_store.latest_crawl(conn)
        room = capacity and funded
        report_due = crawl is not None and not crawl["reported"]
        if not (room or any(settled) or announce or report_due):
            if capacity and budget > 0 and client is not None:
                event("index_facts_idle", reason="budget_spent")
            return
        # A failed or expired batch waits for the next selection rather than resubmitting its reads at once.
        failed = any(status not in (False, "completed") for status in settled)
        submit = room and (select or not jobs or ("completed" in settled and not failed))
        backlogs, carried, silent = ({}, {}, {}), 0, 0
        if submit or announce:
            with db(control=True) as conn:
                # Batches in flight still count as unread, so the window reaches past them to the next reads.
                # The backlog report counts them all.
                backlogs = unread_backlogs(conn, step_digest, math.inf if announce else
                                           SCAN_WINDOW + sum(len(job["items"]) for job, done in zip(jobs, settled, strict=True) if not done))
            # Earlier reads that still hold cost nothing, so they carry before any read is bought. A zero-budget report
            # only counts them.
            carried = carry_reads(step, backlogs, save=not (announce and budget <= 0))
            # A description with no mode word needs no model, so it settles before any read is bought.
            silent = settle_silent(backlogs, save=not (announce and budget <= 0))
        if submit and any(backlogs) and submit_reads(client, step_digest, backlogs, announce) is RETRY:
            return RETRY
        with db(control=True) as conn:
            counts = coverage_counts(conn, step_digest)
        with db(control=True) as conn:
            keys = location_keys_scan(conn)
        with db(control=True) as conn:
            if not index_store.save_location_keys(conn, keys, index_match.location_keys_revision()):
                event("location_keys_scan_discarded", horizon=str(keys.horizon), keys=len(keys.rows))
            index_store.prune_location_keys(conn)
            index_store.prune_read_demand(conn, step_digest)
        report = {
            **description_coverage(sum(counts.values(), Counter())),
            "by_source_kind": {kind: description_coverage(count) for kind, count in counts.items()},
        }
        with db(control=True) as conn:
            usage = conn.execute("""SELECT spent_dollars FROM rolewatch_control.daily_budgets
                WHERE workspace_id=%s AND budget=%s AND day=(clock_timestamp() AT TIME ZONE 'UTC')::date""",
                (INDEX_WORKSPACE_ID, index_facts_batch.BUDGET)).fetchone()
            report["daily_spend_usd"] = float(usage["spent_dollars"]) if usage else 0.0
            if crawl is not None:
                index_store.record_crawl_facts(conn, crawl["id"], report)
        if announce:
            count = sum(map(len, backlogs))
            announce(f"{carried:,} earlier location reads {'carried' if budget > 0 else 'would carry'}. "
                     f"{silent:,} descriptions with no work mode {'settled' if budget > 0 else 'would settle'}. "
                     f"{count:,} location reads due. Estimated full cost "
                     f"${count * DESCRIPTION_FACTS_COST:,.2f}. Daily budget ${budget:,.2f}.")
        return report


def submit_reads(client, step_digest, backlogs, announce):
    """Submit batches under the facts lease until the budget or MAX_BATCHES is reached, or nothing unread is left
    that no batch holds. Another process holding the lease leaves the reads to it."""
    with description_facts_claim() as claim_id:
        if claim_id is None:
            if announce:
                announce(BUSY)
                return None
            return RETRY
        submitted_any = False
        while True:
            with db(control=True) as conn:
                if len(index_facts_batch.pending(conn)) >= index_facts_batch.MAX_BATCHES:
                    return
            try:
                submitted = index_facts_batch.submit(client, step_digest, backlogs, claim_id)
            except paid_usage.PaidUsageLimit:
                # The reservation rechecks the dollar budget after sizing.
                event("index_facts_idle", reason="budget_spent")
                return
            if submitted == 0:
                if not submitted_any:
                    event("index_facts_idle", reason="nothing_fit", due=sum(map(len, backlogs)))
                return
            submitted_any = True


def poll_index_facts(budget, *, select):
    """Run one facts poll. Returns True when a lost lease cut a step short, or another process held the lease, so the
    next poll selects again instead of leaving the reads until the next scheduled selection. A failure waits for that selection."""
    try:
        if run_index_facts(budget, select=select) is RETRY:
            return True
    except CancelledError:
        # A lost lease, or the worker stopping. The traceback's last frame names which one.
        frame = traceback.extract_tb(sys.exc_info()[2])[-1]
        event("index_facts_idle", level="warn", reason="cancelled",
              stopping=store.worker_stopping(), at=f"{frame.filename.rsplit('/', 1)[-1]}:{frame.name}:{frame.lineno}")
        return True
    except Exception as exc:
        event("index_facts_failed", level="warn", reason=failure_reason(exc))
    return False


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
    with db(control=True) as conn:
        if run["scope"] == "boards":
            index_store.register_feeds(conn)
        if generate and full:
            index_store.check_crawl_claim(conn, run, lock=True)
            index_store.queue_extractors(conn, index_store.coverage_misses(conn, ("audit",)))
        sources = index_store.crawl_sources(conn, run, generate_extractors=generate)
    closure_checks = rolling and run["scope"] == "workday"
    if closure_checks:
        totals_checks = check_closure_candidates(check_cancelled, stopped, due=True)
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
            writing = set()
            for source, duration_ms, postings, failure in read_lanes(boards, outcomes, check_cancelled,
                                                                     stop_when=stopped, rolling=rolling):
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
            if closure_checks:
                totals.update(totals_checks)
                if not outcomes and not stopped():
                    for field, count in check_closure_candidates(check_cancelled, stopped, due=False).items():
                        totals[field] += count
            for future in writing:
                _add_step(totals, future.result())
        if store.worker_draining():
            raise CancelledError  # Its reads are saved, and the next worker resumes the run.
        for source in feeds:
            check_cancelled()
            _add_step(totals, read_changes(run, source))
    finally:
        source_http.request_slot.reset(slots)
    if not full or rolling:
        return dict(totals)  # Deduplication runs as the next full boards crawl ends.
    totals.update(settle_openings(check_cancelled))
    return dict(totals)


def check_closure_candidates(check_cancelled, stop_when, *, due):
    """Read the own page of each closure candidate a daily dataset file left out: the ones due an on-demand check, or
    the others. A page that still holds the posting keeps it open, and a gone page closes it.

    Checks share the Workday lanes' pacing with the run's site reads and wait out a resting lane. One that the run's
    end or a throttle stops leaves its candidate for the next check."""
    with db(control=True) as conn:
        if due:
            index_store.request_closure_checks(conn)
        candidates = index_store.closure_candidates(conn, due=due, limit=CLOSURE_CHECKS_PER_RUN)
    by_source = defaultdict(list)
    for row in candidates:
        by_source[row["source_id"]].append(row)
    totals = Counter(checked_live=0, checked_closed=0)

    def check(rows):
        source = {"id": rows[0]["source_id"], "kind": rows[0]["kind"], "url": rows[0]["source_url"],
                  "name": rows[0]["name"]}
        live, gone = {}, []
        for row in rows:
            if stop_when():
                break
            parts = url_parts(row["url"])
            try:
                page = ADAPTERS["workday"].fetch_detail(source, workday._detail_path(opening_path(parts)))
            except (OSError, ValueError, TypeError):
                continue  # Throttled, stopped or unreadable: still a candidate.
            if page is None:
                gone.append(row["posting_key"])
            else:
                live[row["posting_key"]] = _normalize_board_rows(source, [page])[0]
        return index_store.record_closure_checks(source, live, gone) if live or gone else {}

    source_http.stop_reads.set(stop_when)
    with ThreadPoolExecutor(max_workers=CLOSURE_CHECK_CONCURRENCY * max(1, len(source_http.PROXY_OPENERS))) as pool:
        context = workday.request_context(check_cancelled, max_wait=None)
        for result in pool.map(lambda rows: context.copy().run(check, rows), by_source.values()):
            totals.update(result)
    return dict(totals)


def settle_openings(check_cancelled):
    """Merge repeats among new openings, as every full crawl ends."""
    return index_dedup.dedup_new_openings(check_cancelled)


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
        if args.kind or args.host or args.source or args.limit is not None:
            parser.error("facts-backlog does not take source filters")
        budget = index_facts_daily_usd()
        with connection_pool() as pool, bind_connection_pool(pool):
            report = run_index_facts(budget, announce=lambda line: print(line, flush=True))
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
