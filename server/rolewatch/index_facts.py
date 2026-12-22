"""Settle the index's locations with code, read demanded details and account for description coverage."""
import sys
import traceback
from collections import Counter, defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextvars import copy_context
from datetime import UTC, datetime
from itertools import batched

from . import ai_steps, description_facts, index_match, index_store, index_version, paid_usage, read_reuse, store
from .config import INDEX_WORKSPACE_ID, daily_ceilings, model_configured
from .posting_facts import PostingFacts
from .store import db
from .telemetry import event, failure_reason

# Queued openings one location keys scan covers. A rules change queues them all, over several scans.
KEYS_PER_SCAN = 50_000
# More scans than the open index can need, so a queue that never empties ends with a stop.
MAX_KEY_SCANS = 100
DEMAND_PER_POLL = 500
CARRY_PAGE = 500
# Queued openings one page of the code check, or of the search for keys due, loads.
CHECK_PAGE = 1000
# Pages one selection checks, about an hour. The first check of the whole index takes over a day, and the location
# keys, demanded details and coverage report of the same selection must not wait behind it.
CHECK_PAGES = 120


def carry_reads(step, backlog):
    """Carry earlier reads that the step's current digest still holds to the backlog's versions, a page at a time, and
    drop the carried versions from the backlog. Returns how many carried."""
    carried = 0
    for keys in batched(list(backlog), CARRY_PAGE):
        store.check_worker_stopping()
        page = {key: backlog[key] for key in keys}
        with db(control=True) as conn:
            kept = read_reuse.carry_versions(conn, step, page)
        for key in kept:
            del backlog[key]
        carried += len(kept)
    return carried


DETAIL_CONCURRENCY = 8
# Detail reads one selection makes. Steady state needs a few hundred a day; the rest wait for the next selection.
DETAIL_READS_PER_SELECTION = 200


def settle_silent(backlog):
    """Save the backlog's clear locations without a model call and drop them from it. Returns how many settled."""
    location, _ = index_match.fact_steps()
    settled = 0
    for keys in batched(list(backlog), CARRY_PAGE):
        store.check_worker_stopping()
        with db(control=True) as conn:
            postings = index_store.postings_for_facts(conn, (backlog[key] for key in keys), active=True, board=True)
            settled_keys = [key for key in keys if (posting := postings.get(backlog[key])) is not None
                            and description_facts.location_silent(posting)]
        for key in settled_keys:
            del backlog[key]
        if settled_keys:
            facts = PostingFacts()
            with db(control=True) as conn, conn.pipeline():
                for key in settled_keys:
                    store.save_posting_facts(location, key, facts, conn=conn, replace=False)
        settled += len(settled_keys)
    return settled


def settle_locations():
    """Check every queued open version that has no location read with code alone: carry an earlier read the reader still
    holds, or save a clear location. Both are free, so they never wait on a budget. A version neither settles is marked
    checked and waits for the first screening that reaches it, whose read is saved for everyone. Returns True when it
    stopped at CHECK_PAGES with versions left, which the next selection checks."""
    step = description_facts.LOCATION_STEP
    step_digest, _ = index_match.fact_steps()
    counts = Counter()
    before = index_store.NEWEST_WORK
    try:
        with db(control=True) as conn:
            index_store.queue_all_on_change(conn, "locations", step_digest)
        for _ in range(CHECK_PAGES):
            store.check_worker_stopping()
            with db(control=True) as conn:
                work = index_store.opening_work(conn, "locations", CHECK_PAGE, before)
                rows = index_store.unchecked_versions(conn, step_digest, [entry["opening_id"] for entry in work])
            if not work:
                return False
            before = work[-1]["id"]
            backlog = {}
            for row in rows:
                backlog.setdefault(row["location_digest"], (row["opening_id"], row["version"]))
            counts["carried"] += carry_reads(step, backlog)
            counts["settled"] += settle_silent(backlog)
            waiting = [row for row in rows if row["location_digest"] in backlog]
            with db(control=True) as conn:
                index_store.mark_location_checked(conn, step_digest, waiting)
                index_store.finish_opening_work(conn, "locations", work)
            counts["waiting"] += len(waiting)
        return True
    finally:
        if counts:
            event("index_locations_checked", **counts)


def read_details(detail, *, funded):
    """Read requested application requirements under the index budget, once per shared text."""
    if not funded:
        return
    with db(control=True) as conn:
        postings = index_store.detail_read_demand(conn, detail, DETAIL_READS_PER_SELECTION)
    if not postings:
        return
    reading_digest = ai_steps.reading_digests([description_facts.STEP])[description_facts.STEP]

    def read(key, posting):
        with store.bind_workspace(INDEX_WORKSPACE_ID), paid_usage.daily_budget("index_details"):
            with store.claim_posting_facts(detail, key):  # A screening or another poll reading it meanwhile wins.
                if store.saved_posting_facts(detail, key) is None:
                    facts, reading = description_facts.extract(posting, description_facts.STEP)
                    store.save_posting_facts(detail, key, facts, (reading_digest, reading))

    with ThreadPoolExecutor(max_workers=DETAIL_CONCURRENCY) as pool:
        futures = [pool.submit(copy_context().run, read, key, posting) for key, posting in postings.items()]
        for future in futures:
            try:
                future.result()
            except paid_usage.PaidUsageLimit:
                for pending in futures:
                    pending.cancel()
            except CancelledError:
                pass
            except Exception as exc:  # The read waits for the next selection.
                event("index_detail_read_failed", level="warn", reason=failure_reason(exc))


def coverage_counts(conn, step_digest):
    """Count the open index's description coverage by source kind. A saved read that no longer parses is silent."""
    counts = defaultdict(lambda: Counter(open=0, unread=0, silent=0))
    for number, row in enumerate(index_store.coverage_rows(conn, step_digest)):
        if number % 500 == 0:
            store.check_worker_stopping()
        count = counts[row["kind"]]
        count["open"] += 1
        if row["on_demand"]:
            count["on_demand"] += 1
            continue
        if row["facts"] is None:
            count["unread"] += 1
            continue
        facts = index_version.saved_facts(row["facts"])
        count["silent"] += facts is None or index_store.needs_description_facts(facts)
    return counts


def location_keys_scan(conn, scan_id, opening_ids=None, *, reads_before=None):
    """Refresh the demanded openings, or the next page of the queue on a scheduled scan."""
    location, detail = index_match.fact_steps()
    # Taken before the scan reads, so every read saved by an older transaction is in what it reads.
    horizon = conn.execute("SELECT pg_snapshot_xmin(pg_current_snapshot()) AS xmin").fetchone()["xmin"]
    work = [] if opening_ids is not None else index_store.opening_work(conn, "location_keys", KEYS_PER_SCAN)
    due = []
    for page in batched(sorted({entry["opening_id"] for entry in work} if opening_ids is None else opening_ids), CHECK_PAGE):
        store.check_worker_stopping()
        due += index_store.keys_due_openings(conn, location, detail, index_match.location_keys_revision(), list(page))
    emptied = opening_ids is None and len(work) < KEYS_PER_SCAN
    return index_store.LocationKeys(scan_id, horizon, index_match.location_key_rows(conn, due), work,
                                    reads_before if emptied else None)


def refresh_location_keys(opening_ids=None, *, reads_before=None):
    """Publish one scan's keys. Returns the published scan, or None when a newer scan superseded it."""
    with db(control=True) as conn:
        scan_id = index_store.start_location_keys_scan(conn)
    with db(control=True, read_snapshot=True) as conn:
        keys = location_keys_scan(conn, scan_id, opening_ids, reads_before=reads_before)
    with db(control=True) as conn:
        if index_store.save_location_keys(conn, keys, index_match.location_keys_revision()):
            index_store.finish_location_keys_work(conn, keys.work)
            return keys
    event("location_keys_scan_discarded", horizon=str(keys.horizon), keys=len(keys.rows))
    return None


def catch_up_location_keys():
    """Queue what changed, then publish scheduled scans until one empties the queue. Keys need no paid call, so they
    never wait on the paid reads, and after a rules or reader change every key is recomputed in one pass instead of
    KEYS_PER_SCAN an hour.
    Until then matching keeps the postings without current keys, unfiltered."""
    try:
        with db(control=True) as conn:
            reads_before = index_store.queue_saved_reads(conn, index_match.fact_steps(), index_match.location_keys_revision())
        for _ in range(MAX_KEY_SCANS):
            # A scan another one superseded published nothing, so the next one reads again.
            if (keys := refresh_location_keys(reads_before=reads_before)) is not None and keys.reads_before:
                return
        event("index_location_keys_failed", level="warn", reason="not_caught_up")
    except CancelledError:
        return  # The worker is stopping. The next selection resumes.
    except Exception as exc:
        event("index_location_keys_failed", level="warn", reason=failure_reason(exc), error=type(exc).__name__)


def finish_detail_demand(step_digest, detail_digest):
    """Retire a page of the detail reads matching asked for, once each is saved and its location keys hold it."""
    try:
        with db(control=True) as conn:
            page = index_store.detail_demand_page(conn, step_digest, detail_digest, DEMAND_PER_POLL)
        if not page:
            return
        ready = {row["opening_id"] for row in page if row["active"] and row["saved"] and not row["detail_pending"]}
        if not ready or refresh_location_keys(list(ready)):
            with db(control=True) as conn:
                index_store.finish_detail_demand(conn, page, ready, step_digest, detail_digest,
                                                 index_match.location_keys_revision())
    except CancelledError:
        raise
    except Exception as exc:
        # Leave the page due for the next poll.
        event("index_detail_demand_failed", level="warn", reason=failure_reason(exc))


def description_coverage(counts):
    batchable = counts["open"] - counts["on_demand"]
    read = batchable - counts["unread"]
    return {
        "open": counts["open"],
        "on_demand": counts["on_demand"],
        "unread": counts["unread"],
        "silent": counts["silent"],
        "unread_share": counts["unread"] / batchable if batchable else None,
        "silent_share": counts["silent"] / read if read else None,
    }


def run_index_facts(*, select=False):
    """Retire a page of detail demand. On a selection, also carry earlier detail reads, read the details matching
    asked for if funded, and give a new crawl its coverage report, which it returns."""
    step_digest, detail_digest = index_match.fact_steps()
    finish_detail_demand(step_digest, detail_digest)
    if not select:
        return None
    # Matching and the detail reads below use detail facts at the current digest, so after a detail reader change
    # the earlier reads of open postings carry here, free, before any is bought or a screening carries each one.
    with db(control=True) as conn:
        details = read_reuse.uncarried(conn, description_facts.STEP)
    if carried := carry_reads(description_facts.STEP, details):
        event("index_reads_carried", step=description_facts.STEP, reads=carried)
    read_details(detail_digest, funded=model_configured() and daily_ceilings(datetime.now(UTC).date())[1] > 0)
    with db(control=True) as conn:
        # The counts go on the crawl chosen before them, so a crawl ending meanwhile stays due.
        crawl = index_store.latest_crawl(conn)
    if crawl is None or crawl["reported"]:
        return None
    with db(control=True) as conn:
        counts = coverage_counts(conn, step_digest)
    report = {
        **description_coverage(sum(counts.values(), Counter())),
        "by_source_kind": {kind: description_coverage(count) for kind, count in counts.items()},
    }
    with db(control=True) as conn:
        index_store.record_crawl_facts(conn, crawl["id"], report)
    return report


def poll_index_facts(*, select):
    """Run one facts poll. Returns True when the worker stopping cut a step short or the code check has versions
    left, so the next poll selects again instead of leaving the work until the next scheduled selection. A failure
    waits for that selection. A selection first checks the unread locations with code and catches up the location
    keys, since matching filters by location only through current keys."""
    unchecked = False
    try:
        if select:
            unchecked = settle_locations()
            catch_up_location_keys()
        run_index_facts(select=select)
    except CancelledError:
        # The worker is stopping. The traceback's last frame names where.
        frame = traceback.extract_tb(sys.exc_info()[2])[-1]
        event("index_facts_idle", level="warn", reason="cancelled",
              stopping=store.worker_stopping(), at=f"{frame.filename.rsplit('/', 1)[-1]}:{frame.name}:{frame.lineno}")
        return True
    return unchecked
