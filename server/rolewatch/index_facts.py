"""Settle the index's locations with code and read demanded details."""
import sys
import traceback
from collections import Counter
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextvars import copy_context
from datetime import UTC, datetime
from itertools import batched

from . import ai_steps, description_facts, index_match, index_store, paid_usage, read_reuse, stops, store
from .config import INDEX_WORKSPACE_ID, daily_ceilings, model_configured
from .posting_facts import PostingFacts
from .store import bind_connection_pool, connection_pool, db
from .telemetry import event, failure_reason

# Queued openings one location keys scan covers. A rules change queues them all, over several scans.
KEYS_PER_SCAN = 50_000
# More scans than the open index can need, so a queue that never empties ends with a stop.
MAX_KEY_SCANS = 100
DEMAND_PER_POLL = 500
CARRY_PAGE = 500
# Queued openings one page of the code check, or of the search for keys due, loads.
CHECK_PAGE = 1000
# Pages one selection checks. The first check of the whole index takes many, and the location keys and
# demanded details of the same selection must not wait behind it.
CHECK_PAGES = 120
# The exit code of a check in its own process that has versions left.
UNCHECKED = 75
# The argument that makes that process read the board facts again instead.
BOARD_FACTS = "board-facts"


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
        with db(control=True) as conn:
            postings = index_store.postings_for_facts(conn, (backlog[key] for key in keys), active=True, board=True)
            settled_keys = [key for key in keys if (posting := postings.get(backlog[key])) is not None
                            # Until the board facts refresh reaches a version, its key can hold an earlier reading.
                            and description_facts.read_key(posting, description_facts.LOCATION_STEP) == key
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
    holds, or save a clear location. Both are free, so they never wait on a budget. A version neither settles waits for
    the first screening that reaches it, whose read is saved for everyone. Returns True when it stopped at CHECK_PAGES with versions left, which the next selection checks."""
    step = description_facts.LOCATION_STEP
    step_digest, _ = index_match.fact_steps()
    counts = Counter()
    before = index_store.NEWEST_WORK
    try:
        with db(control=True) as conn:
            index_store.queue_all_on_change(conn, "locations", step_digest)
        for _ in range(CHECK_PAGES):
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
            with db(control=True) as conn:
                index_store.finish_opening_work(conn, "locations", work)
            counts["waiting"] += sum(row["location_digest"] in backlog for row in rows)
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


def location_keys_scan(conn, scan_id, opening_ids=None, *, reads_before=None):
    """Refresh the demanded openings, or the next page of the queue on a scheduled scan."""
    location, _ = index_match.fact_steps()
    # Taken before the scan reads, so every read saved by an older transaction is in what it reads.
    horizon = conn.execute("SELECT pg_snapshot_xmin(pg_current_snapshot()) AS xmin").fetchone()["xmin"]
    work = [] if opening_ids is not None else index_store.opening_work(conn, "location_keys", KEYS_PER_SCAN)
    due = []
    for page in batched(sorted({entry["opening_id"] for entry in work} if opening_ids is None else opening_ids), CHECK_PAGE):
        store.check_worker_stopping()
        due += index_store.openings_with_location_read(conn, location, list(page))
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
        if index_store.save_location_keys(conn, keys):
            index_store.finish_location_keys_work(conn, keys)
            return keys
    event("location_keys_scan_discarded", horizon=str(keys.horizon), keys=len(keys.rows))
    return None


def catch_up_location_keys():
    """Queue what changed, then publish scheduled scans until one empties the queue. Keys need no paid call, so they
    never wait on the paid reads, and after a rules change every key is recomputed in one pass instead of KEYS_PER_SCAN
    an hour. Until then matching filters by the keys saved before."""
    try:
        with db(control=True) as conn:
            reads_before = index_store.queue_saved_reads(conn, index_match.fact_steps(), index_match.location_keys_revision())
        for _ in range(MAX_KEY_SCANS):
            # A scan another one superseded published nothing, so the next one reads again.
            if (keys := refresh_location_keys(reads_before=reads_before)) is not None and keys.reads_before:
                return
        event("index_location_keys_failed", level="warn", reason="not_caught_up")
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
                index_store.finish_detail_demand(conn, page, ready, step_digest, detail_digest)
    except CancelledError:
        raise
    except Exception as exc:
        # Leave the page due for the next poll.
        event("index_detail_demand_failed", level="warn", reason=failure_reason(exc))


def run_index_facts(*, select=False):
    """Retire a page of detail demand. On a selection, also carry earlier detail reads, read the details matching
    asked for if funded, and mark a new crawl settled."""
    step_digest, detail_digest = index_match.fact_steps()
    finish_detail_demand(step_digest, detail_digest)
    if not select:
        return
    # Matching and the detail reads below use detail facts at the current digest, so after a detail reader change
    # the earlier reads of open postings carry here, free, before any is bought or a screening carries each one.
    with db(control=True) as conn:
        details = read_reuse.uncarried(conn, description_facts.STEP)
    if carried := carry_reads(description_facts.STEP, details):
        event("index_reads_carried", step=description_facts.STEP, reads=carried)
    read_details(detail_digest, funded=model_configured() and daily_ceilings(datetime.now(UTC).date())[1] > 0)
    with db(control=True) as conn:
        crawl = index_store.latest_crawl(conn)
        if crawl and not crawl["reported"]:
            index_store.record_crawl_facts(conn, crawl["id"])


def check_open_postings():
    """Bring the free work on open postings up to date. The location keys go first, so matching gets a rules change
    before the slower check. Then code checks the unread locations, and the
    keys of those it settled catch up. Returns True when versions are left to check."""
    catch_up_location_keys()
    unchecked = settle_locations()
    catch_up_location_keys()
    return unchecked


def _check_apart():
    """Check the open postings in a process of its own: beside a crawl, 50,000 location keys took an hour in the
    worker, against two minutes alone."""
    if (code := store.run_apart(__name__)) not in (0, UNCHECKED):
        raise RuntimeError(f"Open postings check exited with {code}")
    return code == UNCHECKED


def poll_index_facts(*, select):
    """Run one facts poll. Returns True when the worker stopping cut a step short or the code check has versions
    left, so the next poll selects again instead of leaving the work until the next scheduled selection. A failure
    waits for that selection."""
    unchecked = False
    try:
        if select:
            unchecked = _check_apart()
        run_index_facts(select=select)
    except CancelledError:
        # The worker is stopping. The traceback's last frame names where.
        frame = traceback.extract_tb(sys.exc_info()[2])[-1]
        event("index_facts_idle", level="warn", reason="cancelled",
              stopping=store.worker_stopping(), at=f"{frame.filename.rsplit('/', 1)[-1]}:{frame.name}:{frame.lineno}")
        return True
    return unchecked


def refresh_board_facts():
    """After a board reader change, read the index's board facts again, about an hour's work, in a process of its own."""
    with db(control=True) as conn:
        unsettled = index_store.board_facts_unsettled(conn)
    if unsettled and (code := store.run_apart(__name__, BOARD_FACTS)):
        raise RuntimeError(f"Board facts refresh exited with {code}")


def main():
    # One connection, which the worker's waiting job leaves free (worker.worker_pool_size).
    with connection_pool(max_size=1) as pool, bind_connection_pool(pool), stops.recording():
        if BOARD_FACTS in sys.argv[1:]:
            read, changed = index_store.refresh_board_facts()
            event("index_board_facts_refreshed", seen=read, changed=changed)
        else:
            sys.exit(UNCHECKED if check_open_postings() else 0)


if __name__ == "__main__":
    main()
