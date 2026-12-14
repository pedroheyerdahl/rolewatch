"""Select, poll and account for shared index description reads."""
import math
import sys
import traceback
from collections import Counter, defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from contextvars import copy_context
from datetime import UTC, datetime
from decimal import Decimal
from itertools import batched
from uuid import uuid4

from openai import OpenAI

from . import (ai_route, ai_steps, description_facts, index_facts_batch, index_match, index_store, index_version, paid_usage,
               read_reuse, store)
from .config import INDEX_WORKSPACE_ID, daily_ceilings, model_configured
from .posting_facts import PostingFacts
from .store import db
from .telemetry import event, failure_reason

# Location keys one facts scan computes. A rules change recomputes them over several scans, keeping the rest meanwhile.
KEYS_PER_SCAN = 50_000
# More scans than the open index can need, so a scan that keeps finding the same keys due ends with a stop.
MAX_KEY_SCANS = 100
BUSY = "Another process is processing index description facts."
# Batch estimate from the 544-decision replay weighted by the open index effort mix.
DESCRIPTION_FACTS_COST = Decimal("0.000193")
RETRY = object()  # run_index_facts returns it when another process held the lease.
SCAN_WINDOW = index_facts_batch.MAX_BATCHES * 20_000  # Unread versions one selection looks at: a full set of batches.
DEMAND_PER_POLL = 500


def unread_backlogs(conn, step_digest, limit):
    """The first `limit` unread versions by read key, in three backlogs read in order: the ones a search ranked
    (demanded), then those whose board leaves the mode or hiring area undetermined, then the board-tagged rest. Even
    complete board tags can wrongly exclude an opening, so they go behind missing fields.

    Reads drop a version out of the unread set as they save, so the next selection continues where this one stopped,
    and a restart costs one window's scan, not the whole index's."""
    demanded, undetermined, board_tagged = {}, {}, {}
    window = None if limit == math.inf else limit
    for number, (row, board) in enumerate(index_store.unread_versions(conn, step_digest, window)):
        if number % 500 == 0:
            store.check_worker_stopping()
        if row["demanded"]:
            target = demanded
        elif board is None or index_store.needs_description_facts(board):
            target = undetermined
        else:
            target = board_tagged
        target.setdefault(row["location_digest"], (row["opening_id"], row["version"]))
    undetermined = {key: candidate for key, candidate in undetermined.items() if key not in demanded}
    return demanded, undetermined, {key: candidate for key, candidate in board_tagged.items()
                                    if key not in demanded and key not in undetermined}


CARRY_PAGE = 500


def carry_reads(step, backlogs, *, save=True):
    """Carry earlier reads that the step's current digest still holds to the backlogs' versions, a page at a time, and
    drop the carried versions from the backlogs. Returns how many carried."""
    carried = 0
    for backlog in backlogs:
        for keys in batched(list(backlog), CARRY_PAGE):
            store.check_worker_stopping()
            page = {key: backlog[key] for key in keys}
            with db(control=True) as conn:
                kept = read_reuse.carry_versions(conn, step, page, save=save)
            for key in kept:
                del backlog[key]
            carried += len(kept)
    if carried:
        event("index_reads_carried", step=step, reads=carried, saved=save)
    return carried


DETAIL_CONCURRENCY = 8
# Detail reads one selection makes. Steady state needs a few hundred a day; the rest wait for the next selection.
DETAIL_READS_PER_SELECTION = 200


def settle_silent(backlogs, *, save=True):
    """Save clear locations without a model call."""
    location, _ = index_match.fact_steps()
    settled = 0
    for backlog in backlogs:
        for keys in batched(list(backlog), CARRY_PAGE):
            store.check_worker_stopping()
            with db(control=True) as conn:
                postings = index_store.postings_for_facts(conn, (backlog[key] for key in keys), active=True, board=True)
                settled_keys = [key for key in keys if (posting := postings.get(backlog[key])) is not None
                                and description_facts.location_silent(posting)]
            for key in settled_keys:
                del backlog[key]
            if save and settled_keys:
                facts = PostingFacts()
                with db(control=True) as conn, conn.pipeline():
                    for key in settled_keys:
                        store.save_posting_facts(location, key, facts, conn=conn, replace=False)
            settled += len(settled_keys)
    if settled:
        event("index_location_reads_settled", reads=settled, saved=save)
    return settled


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


def location_keys_scan(conn, scan_id, opening_ids=None):
    """Refresh the demanded openings, or the next page of the index on a scheduled scan."""
    location, detail = index_match.fact_steps()
    # Taken before the scan reads, so every read saved by an older transaction is in what it reads.
    horizon = conn.execute("SELECT pg_snapshot_xmin(pg_current_snapshot()) AS xmin").fetchone()["xmin"]
    limit = KEYS_PER_SCAN if opening_ids is None else len(opening_ids)
    due = []
    for number, row in enumerate(index_store.keys_due_versions(
            conn, location, detail, index_match.location_keys_revision(), limit + 1, opening_ids)):
        if number % 500 == 0:
            store.check_worker_stopping()
        due.append(row["opening_id"])
    complete = opening_ids is None and len(due) <= limit
    return index_store.LocationKeys(scan_id, horizon, index_match.location_key_rows(conn, due[:limit]), complete)


def refresh_location_keys(opening_ids=None):
    """Publish one scan's keys. Returns the published scan, or None when a newer scan superseded it."""
    with db(control=True) as conn:
        scan_id = index_store.start_location_keys_scan(conn)
    with db(control=True, read_snapshot=True) as conn:
        keys = location_keys_scan(conn, scan_id, opening_ids)
    with db(control=True) as conn:
        if index_store.save_location_keys(conn, keys, index_match.location_keys_revision()):
            if opening_ids is None:
                index_store.prune_location_keys(conn)
            return keys
    event("location_keys_scan_discarded", horizon=str(keys.horizon), keys=len(keys.rows))
    return None


def catch_up_location_keys():
    """Publish scheduled scans until one covers every key due. Keys need no paid call, so they never wait on the paid
    reads, and after a rules or reader change every key is recomputed in one pass instead of KEYS_PER_SCAN an hour.
    Until then matching keeps the postings without current keys, unfiltered."""
    try:
        for _ in range(MAX_KEY_SCANS):
            # A scan another one superseded published nothing, so the next one reads again.
            if (keys := refresh_location_keys()) is not None and keys.complete:
                return
        event("index_location_keys_failed", level="warn", reason="not_caught_up")
    except CancelledError:
        return  # The worker is stopping. The next selection resumes.
    except Exception as exc:
        event("index_location_keys_failed", level="warn", reason=failure_reason(exc), error=type(exc).__name__)


def process_free_demand(step, step_digest, detail_digest):
    try:
        with db(control=True) as conn:
            page = index_store.free_read_demand(conn, step_digest, detail_digest, DEMAND_PER_POLL)
        if not page:
            return
        backlog = {}
        for row in page:
            if row["active"] and row["location_digest"] and not (row["saved"] or row["detail_pending"]):
                backlog.setdefault(row["location_digest"], (row["opening_id"], row["version"]))
        carry_reads(step, (backlog,))
        settle_silent((backlog,))
        ready = {row["opening_id"] for row in page if row["active"] and
                 not row["detail_pending"] and row["location_digest"] not in backlog}
        if not ready or refresh_location_keys(list(ready)):
            with db(control=True) as conn:
                index_store.finish_free_read_demand(conn, page, ready, step_digest, detail_digest,
                                                   index_match.location_keys_revision())
    except CancelledError:
        raise
    except Exception as exc:
        # Leave the page due and let the poll resume or settle any reserved batches.
        event("index_free_demand_failed", level="warn", reason=failure_reason(exc))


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


class ProviderClients(ExitStack):
    """One client per provider for a poll: a batch is collected where it was submitted."""

    def __init__(self):
        super().__init__()
        self.opened = {}

    def __call__(self, provider):
        if provider not in self.opened:
            self.opened[provider] = self.enter_context(OpenAI(timeout=60, max_retries=0, **ai_route.provider_options(provider)))
        return self.opened[provider]


def run_index_facts(*, announce=None, select=False):
    """Resolve a page of demand, then collect in-flight batches. On a selection or completion, submit new batches
    if funded and update crawl coverage. Only batch collection and submission hold the facts lease."""
    step = description_facts.LOCATION_STEP
    step_digest, detail_digest = index_match.fact_steps()
    budget = daily_ceilings(datetime.now(UTC).date())[1]
    preview = announce is not None and budget <= 0
    configured = not preview and model_configured()
    if announce and budget > 0 and not configured:
        raise RuntimeError("Set OPENAI_API_KEY to run the description facts backlog")
    if not announce:
        process_free_demand(step, step_digest, detail_digest)
    with ProviderClients() as client_for:
        jobs, settled = [], []
        if configured:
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
                    settled = [index_facts_batch.collect(client_for(job["provider"]), job, claim_id) for job in jobs]
        in_flight = len(jobs) - sum(map(bool, settled))
        if not (select or any(settled) or announce):
            return
        with db(control=True) as conn:
            capacity = in_flight < index_facts_batch.MAX_BATCHES
            funded = budget > 0 and configured and \
                paid_usage.remaining_background(conn) >= index_facts_batch.minimum_cost()
            location_room = funded and index_facts_batch.remaining(conn) >= index_facts_batch.minimum_cost()
            # Even with no budget to read, or batches in flight, each new crawl gets the coverage report.
            # The counts go on the crawl chosen before them, so a crawl ending meanwhile stays due.
            crawl = index_store.latest_crawl(conn)
        room = capacity and funded
        report_due = crawl is not None and not crawl["reported"]
        if capacity and budget > 0 and configured and not location_room:
            event("index_facts_idle", reason="budget_spent", scope=index_facts_batch.BUDGET if funded else "shared")
        if not (room or any(settled) or announce or report_due):
            return
        # A failed or expired batch waits for the next selection rather than resubmitting its reads at once.
        failed = any(status not in (False, "completed") for status in settled)
        submit = room and (select or not jobs or ("completed" in settled and not failed))
        backlogs, carried, silent = ({}, {}, {}), 0, 0
        # Matching and the detail reads below use detail facts at the current digest, so after a detail reader change
        # the earlier reads of open postings carry here, free, before any is bought or a screening carries each one.
        with db(control=True) as conn:
            details = read_reuse.uncarried(conn, description_facts.STEP)
        carry_reads(description_facts.STEP, [details], save=not (announce and budget <= 0))
        submit_locations = submit and location_room
        if submit_locations or announce:
            with db(control=True) as conn:
                # Batches in flight still count as unread, so the window reaches past them to the next reads.
                # The backlog report counts them all.
                backlogs = unread_backlogs(conn, step_digest, math.inf if announce else
                                           SCAN_WINDOW + sum(len(job["items"]) for job, done in zip(jobs, settled, strict=True) if not done))
            # Earlier reads that still hold cost nothing, so they carry before any read is bought. A zero-budget report
            # only counts them.
            carried = carry_reads(step, backlogs, save=not preview)
            # Resolve clear postings before submitting any model requests.
            silent = settle_silent(backlogs, save=not preview)
        read_details(detail_digest, funded=submit)
        if submit_locations and any(backlogs) and submit_reads(client_for, step_digest, backlogs, announce) is RETRY:
            return RETRY
        if not (submit_locations or any(settled) or announce or report_due):
            return
        with db(control=True) as conn:
            counts = coverage_counts(conn, step_digest)
        report = {
            **description_coverage(sum(counts.values(), Counter())),
            "by_source_kind": {kind: description_coverage(count) for kind, count in counts.items()},
        }
        with db(control=True) as conn:
            usage = conn.execute("""SELECT spent_dollars FROM rolewatch_control.daily_budgets
                WHERE workspace_id=%s AND budget=%s AND day=(clock_timestamp() AT TIME ZONE 'UTC')::date""",
                (INDEX_WORKSPACE_ID, index_facts_batch.BUDGET)).fetchone()
            report["daily_spend_usd"] = float(usage["spent_dollars"]) if usage else 0.0
            if crawl is not None and not preview:
                index_store.record_crawl_facts(conn, crawl["id"], report)
        if announce:
            count = sum(map(len, backlogs))
            announce(f"{carried:,} earlier location reads {'carried' if budget > 0 else 'would carry'}. "
                     f"{silent:,} clear locations {'settled' if budget > 0 else 'would settle'}. "
                     f"{count:,} location reads due. Estimated full cost "
                     f"${count * DESCRIPTION_FACTS_COST:,.2f}. Daily location limit ${index_facts_batch.DAILY_USD:.2f} "
                     f"subject to available background funds (ceiling ${budget:,.2f}).")
        return report


def submit_reads(client_for, step_digest, backlogs, announce):
    """Submit batches under the facts lease until the budget or MAX_BATCHES is reached, or nothing unread is left
    that no batch holds. Another process holding the lease leaves the reads to it."""
    with description_facts_claim() as claim_id:
        if claim_id is None:
            if announce:
                announce(BUSY)
                return None
            return RETRY
        while True:
            with db(control=True) as conn:
                if len(index_facts_batch.pending(conn)) >= index_facts_batch.MAX_BATCHES:
                    return
            def attempt():
                provider = ai_route.current_provider()
                return index_facts_batch.submit(client_for(provider), provider, step_digest, backlogs, claim_id)

            try:
                # OpenAI refusing for billing sends this and later batches to the gateway.
                submitted = ai_route.run(attempt)
            except paid_usage.PaidUsageLimit as exc:
                # The reservation rechecks the dollar budget after sizing.
                event("index_facts_idle", reason="budget_spent", cause=exc.reason)
                return
            if submitted == 0:
                return


def poll_index_facts(*, select):
    """Run one facts poll. Returns True when a lost lease cut a step short, or another process held the lease, so the
    next poll selects again instead of leaving the reads until the next scheduled selection. A failure waits for that
    selection. A selection catches up the location keys first, in the same connection slot: the paid reads can run for
    an hour, and matching filters by location only through current keys."""
    if select:
        catch_up_location_keys()
    try:
        if run_index_facts(select=select) is RETRY:
            return True
    except CancelledError:
        # A lost lease, or the worker stopping. The traceback's last frame names which one.
        frame = traceback.extract_tb(sys.exc_info()[2])[-1]
        event("index_facts_idle", level="warn", reason="cancelled",
              stopping=store.worker_stopping(), at=f"{frame.filename.rsplit('/', 1)[-1]}:{frame.name}:{frame.lineno}")
        return True
    except Exception as exc:
        event("index_facts_failed", level="warn", reason=failure_reason(exc), error=type(exc).__name__)
    return False
