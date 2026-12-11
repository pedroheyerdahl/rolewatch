"""Closure audit: how many jobs the index holds open are gone, and how many it closed are still live.

The worker reads a random sample of postings again from their boards weekly, through the crawl's own readers, and
compares what the boards list now with the index: postings users see in an inbox, open postings by how fresh their
board's last full read is, and postings closed in the last few days. It only measures, so it changes no posting."""
import argparse
import json
from collections import defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime, timedelta, UTC
from time import monotonic

from . import index_store, source_http, store
from .boards import ADAPTERS, url_identity_key, validate_source
from .boards.common import exact_routes
from .collector import collect, collect_boards
from .queues import AWAITING_DECISION, CANONICAL_JOB, COMPANY_NAME_KEY_SQL, INBOX_ASSESSMENT, JOBS, LOCATION_SCOPE
from .store import bind_connection_pool, connection_pool, db
from .telemetry import event, failure_reason

SAMPLE = "closures"
CHECK_SECONDS = 3600
_next_check = 0.0
# Due weekly, checked hourly.
AUDIT_INTERVAL = timedelta(days=7)
INBOX_SAMPLE = 300
PER_CELL = 50
CLOSED_WITHIN = timedelta(days=3)
FRESH_READ = timedelta(hours=36)
LAG_DAYS = 7
MISSES_KEPT = 100
READ_CONCURRENCY = 8

# Which read last confirmed a present posting: a full board read within FRESH_READ, an older one, none, or only the
# Workday daily file.
READ_BUCKET = f"""CASE WHEN p.feed_owned THEN 'file'
    WHEN s.last_complete_read > now() - interval '{int(FRESH_READ.total_seconds())} seconds' THEN 'fresh'
    WHEN s.last_complete_read IS NOT NULL THEN 'stale' ELSE 'never' END"""
POSTING = """s.id AS source_id, s.kind, s.url AS source_url, s.employer AS name, s.aggregator,
             p.opening_id, p.posting_key, v.posting->>'url' AS url"""
VERSION_JOIN = """JOIN rolewatch_index.sources s ON s.id=p.source_id
    JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)"""


def sample(conn):
    """The postings to read again, each with its sample, its cell and what the index holds."""
    inbox = conn.execute(f"""
        WITH shown AS (
            SELECT opening_id FROM (
                SELECT DISTINCT x.opening_id {JOBS}
                JOIN index_job_openings x ON (x.workspace_id,x.job_id)=(j.workspace_id,j.id)
                JOIN rolewatch_index.openings o ON o.id=x.opening_id AND o.state='open'
                WHERE {CANONICAL_JOB} AND {AWAITING_DECISION} AND ({INBOX_ASSESSMENT} OR j.restore_override IS NOT NULL)
                  AND ({LOCATION_SCOPE} IS DISTINCT FROM 'excluded' OR j.restore_override IS NOT NULL)
                  AND NOT EXISTS (SELECT FROM employer_exclusions e WHERE e.workspace_id=j.workspace_id
                                  AND e.name={COMPANY_NAME_KEY_SQL.format('j.company')})
            ) inbox ORDER BY random() LIMIT %s
        )
        SELECT DISTINCT ON (p.opening_id) 'inbox' AS sample, {READ_BUCKET} AS bucket, true AS held_open, {POSTING}
        FROM shown JOIN rolewatch_index.posting_presence p ON p.opening_id=shown.opening_id AND p.present {VERSION_JOIN}
        ORDER BY p.opening_id, p.last_seen DESC""", (INBOX_SAMPLE,)).fetchall()
    # Postings are picked before their versions are read, so each sample reads 50 versions per cell, not all of them.
    held_open = conn.execute(f"""
        SELECT 'open' AS sample, cell.bucket, true AS held_open, {POSTING}
        FROM (
            SELECT p.opening_id, p.source_id, p.posting_key, {READ_BUCKET} AS bucket,
                   row_number() OVER (PARTITION BY s.kind, {READ_BUCKET} ORDER BY random()) AS n
            FROM rolewatch_index.posting_presence p JOIN rolewatch_index.sources s ON s.id=p.source_id
            WHERE p.present
        ) cell
        JOIN rolewatch_index.posting_presence p USING (source_id, posting_key) {VERSION_JOIN}
        WHERE cell.n <= %s""", (PER_CELL,)).fetchall()
    closed = conn.execute(f"""
        SELECT 'closed' AS sample, 'closed' AS bucket, false AS held_open, {POSTING}
        FROM (
            SELECT latest.*, row_number() OVER (PARTITION BY latest.kind ORDER BY random()) AS n FROM (
                SELECT DISTINCT ON (o.id) p.source_id, p.posting_key, s.kind
                FROM rolewatch_index.openings o
                JOIN rolewatch_index.posting_presence p ON p.opening_id=o.id
                JOIN rolewatch_index.sources s ON s.id=p.source_id
                WHERE o.state='closed' AND o.closed_at > now() - %s
                ORDER BY o.id, p.last_seen DESC
            ) latest
        ) cell
        JOIN rolewatch_index.posting_presence p USING (source_id, posting_key) {VERSION_JOIN}
        WHERE cell.n <= %s""", (CLOSED_WITHIN, PER_CELL)).fetchall()
    return [*inbox, *held_open, *closed]


def check(rows, check_cancelled):
    """Read each sampled posting's board again: a whole listing board, or a detail board's sampled pages alone.

    Returns each row with live set to True when the board lists it now, False when a complete read does not, and None
    when the board could not be read in full or has no listing to read again."""
    by_source = defaultdict(list)
    for row in rows:
        row["live"], row["moved"] = None, False
        by_source[row["source_id"]].append(row)
    checks, outcomes, asked, pages = [], {}, {}, []
    for rows_of in by_source.values():
        first = rows_of[0]
        adapter = ADAPTERS.get(first["kind"])
        if adapter is None or adapter.read_changes:
            continue  # An extractor site or a change feed has no listing to read again, so its postings stay unknown.
        source = {"id": first["source_id"], "kind": first["kind"], "url": first["source_url"], "name": first["name"],
                  "aggregator": first["aggregator"]}
        options = {"outcomes": outcomes.setdefault(source["id"], {})}
        if adapter.fetch_detail and not (adapter.lead or adapter.opening):
            # A JSON-LD site's pages name no requisition its board can route, so each sampled page is read alone.
            pages.extend((source, adapter, row) for row in rows_of if row["url"])
            continue
        if adapter.fetch_detail:
            # A detail board reads only the sampled pages. Pages whose link no longer routes to this board stay
            # unknown rather than read as gone.
            board = {**source, "url": validate_source(source["kind"], source["url"])}
            routed = [row for row in rows_of if row["url"] and any(exact_routes(board, adapter, (row["url"],),
                                                                                strict=False))]
            if not routed:
                continue
            options["exact_urls"] = tuple(row["url"] for row in routed)
            rows_of = routed
        asked[source["id"]] = rows_of
        checks.append((source, options))
    listed = {}
    # The audit runs beside the crawl, so it caps its own requests per host the way a crawl does.
    slots = source_http.request_slot.set(source_http.HostSlots())
    try:
        for source, _duration, postings, failure in collect_boards(checks, collect, check_cancelled=check_cancelled,
                                                                   concurrency=READ_CONCURRENCY):
            if isinstance(failure, CancelledError):
                raise failure  # A stopping worker's audit saves nothing, so the next worker runs it again.
            # A detail board with a page budget may leave sampled pages unread, which is no answer either.
            partial = failure is not None or bool(outcomes[source["id"]].get("unread_details"))
            listed[source["id"]] = ({posting["key"] for posting in postings},
                                    {url_identity_key(posting["url"]) for posting in postings} - {None}, partial)
        with ThreadPoolExecutor(max_workers=READ_CONCURRENCY) as pool:
            for future in [pool.submit(copy_context().run, _read_page, *page, check_cancelled) for page in pages]:
                future.result()
    finally:
        source_http.request_slot.reset(slots)
    for source_id, (keys, identities, partial) in listed.items():
        for row in asked[source_id]:
            identity = url_identity_key(row["url"]) if row["url"] else None
            # A Workday file posting can carry a key its page does not, so its URL's identity also counts.
            at_url = identity is not None and identity in identities
            if row["posting_key"] in keys or at_url:
                # SmartRecruiters still answers a reposted ad's old ID, with the new ad's URL.
                row["live"], row["moved"] = True, not at_url and identity is not None
            elif not partial:
                row["live"] = False
    return rows


def _read_page(source, adapter, row, check_cancelled):
    """Set a sampled page's verdict: live when it still publishes its posting, gone when it answers that it is gone
    or expired, and unknown when it answers without a posting or fails, as a crawl would keep it then."""
    check_cancelled()
    try:
        posting = adapter.fetch_detail(source, row["url"])
    except (OSError, ValueError):
        return
    row["live"] = posting is not None


def _cells(rows):
    cells = defaultdict(lambda: {"checked": 0, "live": 0, "moved": 0, "gone": 0, "unknown": 0})
    for row in rows:
        for name in (f"{row['sample']}/all", f"{row['sample']}/{row['kind']}/{row['bucket']}"):
            cell = cells[name]
            cell["checked"] += 1
            cell[{True: "live", False: "gone", None: "unknown"}[row["live"]]] += 1
            cell["moved"] += row["moved"]
    for name, cell in cells.items():
        known = cell["live"] + cell["gone"]
        # A posting the index holds open is wrong when gone, a closed one when live at its own URL: one that moved to
        # a repost's URL closed rightly, since the repost is an opening of its own.
        wrong = cell["live"] - cell["moved"] if name.startswith("closed/") else cell["gone"]
        cell["wrong_share"] = round(wrong / known, 4) if known else None
    return dict(sorted(cells.items()))


def index_state(conn):
    """Present postings per source kind and read bucket, closure lag per kind, and closed openings."""
    present = defaultdict(dict)
    for row in conn.execute(f"""SELECT s.kind, {READ_BUCKET} AS bucket, count(*) AS postings
                                FROM rolewatch_index.posting_presence p
                                JOIN rolewatch_index.sources s ON s.id=p.source_id
                                WHERE p.present GROUP BY 1, 2"""):
        present[row["kind"]][row["bucket"]] = row["postings"]
    lag = {row["kind"]: {"closed": row["closed"], "p50_hours": row["p50"], "p95_hours": row["p95"]}
           for row in conn.execute("""
        SELECT s.kind, count(*) AS closed,
               round(percentile_cont(0.5) WITHIN GROUP (ORDER BY hours)::numeric, 1)::float AS p50,
               round(percentile_cont(0.95) WITHIN GROUP (ORDER BY hours)::numeric, 1)::float AS p95
        FROM (SELECT DISTINCT ON (o.id) p.source_id, extract(epoch FROM o.closed_at - p.last_seen) / 3600 AS hours
              FROM rolewatch_index.openings o JOIN rolewatch_index.posting_presence p ON p.opening_id=o.id
              WHERE o.state='closed' AND o.closed_at > now() - make_interval(days => %s)
              ORDER BY o.id, p.last_seen DESC) closed
        JOIN rolewatch_index.sources s ON s.id=closed.source_id GROUP BY 1 ORDER BY 1""", (LAG_DAYS,))}
    totals = conn.execute("""SELECT count(*) FILTER (WHERE state='closed') AS closed_openings,
                                    count(*) FILTER (WHERE state='open') AS open_openings,
                                    pg_database_size(current_database()) AS database_bytes
                             FROM rolewatch_index.openings""").fetchone()
    return {"present_by_read": dict(sorted(present.items())), "closure_lag": lag, **totals}


def scorecard(conn, rows):
    """The audit's scorecard: verdict counts per cell, the inbox's and the index's wrong shares, and the misses."""
    cells = _cells(rows)
    misses, kept = [], defaultdict(int)
    for row in rows:
        wrong = row["live"] is False if row["held_open"] else row["live"] and not row["moved"]
        # Each sample keeps its own misses, so a large one cannot crowd out the others.
        if wrong and kept[row["sample"]] < MISSES_KEPT:
            kept[row["sample"]] += 1
            misses.append({key: row[key] for key in ("sample", "kind", "bucket", "opening_id", "posting_key", "url")})
    return {"cells": cells, "misses": misses, **index_state(conn)}


def audit(check_cancelled):
    with db(control=True) as conn:
        rows = sample(conn)
    rows = check(rows, check_cancelled)
    with db(control=True) as conn:
        return scorecard(conn, rows)


def audit_tick():
    """Audit closures when the last audit is a week old. The worker calls this every few seconds, so it checks
    hourly, and an audit a stopping worker cut short runs again on the next worker."""
    global _next_check
    if monotonic() < _next_check:
        return
    _next_check = monotonic() + CHECK_SECONDS
    try:
        with db(control=True) as conn:
            last = index_store.last_coverage_scorecard(conn, SAMPLE)
        if last is not None and last["created_at"] > datetime.now(UTC) - AUDIT_INTERVAL:
            return
        card = audit(store.check_worker_stopping)
        with db(control=True) as conn:
            index_store.save_coverage_scorecard(conn, SAMPLE, card)
    except CancelledError:
        return
    except Exception as exc:
        # A failed audit must not stop the worker. The next hourly check retries it.
        event("closure_audit_failed", level="error", reason=failure_reason(exc))
        return
    event("closure_audit_saved", inbox=card["cells"].get("inbox/all"), open=card["cells"].get("open/all"),
          closed=card["cells"].get("closed/all"))


def main(argv=None):
    argparse.ArgumentParser(description="Read a sample of postings again and print how many the index holds open are "
                                        "gone and how many it closed are live. The weekly audit saves its own.").parse_args(argv)
    with connection_pool() as pool, bind_connection_pool(pool):
        print(json.dumps(audit(lambda: None), indent=2, default=str))


if __name__ == "__main__":
    main()
