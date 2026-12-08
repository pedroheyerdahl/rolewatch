"""The only writer of the shared job index in schema rolewatch_index."""
from collections import Counter
from concurrent.futures import CancelledError
from datetime import datetime, time, timedelta, timezone

from psycopg.types.json import Jsonb

from .boards import FEEDS, ats_identity_key, ats_lead, is_jobgether_repost_board, posting_key, validate_source
from .screening_runs import LEASE_DURATION
from .store import check_worker_stopping, db, digest, identity_keys

# A read that would close more than this share of a source's open openings closes none.
MAX_CLOSURE_SHARE = 0.5
SOURCE_FAILURE_LIMIT = 5
CRAWL_SLOTS = ("05:00", "17:00")
# A harvest whose process stopped this long ago is taken over by the next worker.
HARVEST_STALE_AFTER = timedelta(hours=1)


def register_source(conn, kind, url, employer, origin):
    """Register a validated board once. A known URL keeps its first origin and state. Returns whether it is new."""
    return conn.execute("""INSERT INTO rolewatch_index.sources (kind,url,employer,origin) VALUES (%s,%s,%s,%s)
                           ON CONFLICT (url) DO NOTHING""",
                        (kind, validate_source(kind, url), employer, origin)).rowcount > 0


def register_feeds(conn):
    """Register every public employment-service feed. A feed paused by kind stays paused."""
    for kind, (url, publisher) in FEEDS.items():
        register_source(conn, kind, url, publisher, "feed")


def register_workspace_board(conn, kind, url, employer):
    """Register a board a user watches, inside that workspace's transaction."""
    if is_jobgether_repost_board(url):
        return
    # The workspace role can only read the index. Both role changes end with the transaction.
    conn.execute("SET LOCAL ROLE NONE")
    register_source(conn, kind, url, employer, "workspace")
    conn.execute("SET LOCAL ROLE rolewatch_workspace")


def seed_from_workspaces(conn):
    """Register every board any workspace watches or found, reading only board URLs."""
    boards = conn.execute("""
        SELECT kind, url, name FROM sources
        UNION SELECT board->>'kind', board->>'url', board->>'name' FROM discovery_leads
        WHERE board->>'kind' IS NOT NULL AND board->>'url' IS NOT NULL
    """).fetchall()
    for board in boards:
        if is_jobgether_repost_board(board["url"]):
            continue
        try:
            register_source(conn, board["kind"], board["url"], board["name"] or board["url"], "workspace")
        except ValueError:
            pass  # An invalid saved board stays out of the index.


def claim_harvest(conn, crawl):
    """Start a crawl's harvest until one completes. Retry a failed one, or take over one whose process stopped."""
    return conn.execute("""INSERT INTO rolewatch_index.harvests (crawl) VALUES (%s)
                           ON CONFLICT (crawl) DO UPDATE SET state='running',heartbeat_at=now(),finished_at=NULL
                           WHERE harvests.state='failed'
                              OR (harvests.state='running' AND harvests.heartbeat_at<now()-%s)
                           RETURNING crawl""", (crawl, HARVEST_STALE_AFTER)).fetchone() is not None


def harvest_skips(conn, crawl):
    """Registered board URLs, and the ones a harvest of this crawl already rejected."""
    known = {row["url"] for row in conn.execute("SELECT url FROM rolewatch_index.sources")}
    rejected = {row["url"] for row in conn.execute(
        "SELECT url FROM rolewatch_index.harvest_rejections WHERE crawl=%s", (crawl,))}
    return known, rejected


def renew_harvest(conn, crawl):
    conn.execute("UPDATE rolewatch_index.harvests SET heartbeat_at=now() WHERE crawl=%s", (crawl,))


def record_harvested_board(conn, crawl, board, outcome):
    """Register a validated board, or record why it was rejected. A transient failure records nothing."""
    renew_harvest(conn, crawl)
    if outcome == "validated":
        return register_source(conn, board["kind"], board["url"], board["name"], "harvest")
    if outcome == "failed":
        return False
    conn.execute("""INSERT INTO rolewatch_index.harvest_rejections (url,kind,reason,crawl) VALUES (%s,%s,%s,%s)
                    ON CONFLICT (url) DO UPDATE SET kind=EXCLUDED.kind,reason=EXCLUDED.reason,
                        crawl=EXCLUDED.crawl,rejected_at=now()""",
                 (board["url"], board["kind"], outcome, crawl))
    return False


def finish_harvest(conn, crawl, report):
    conn.execute("""UPDATE rolewatch_index.harvests SET state=%s,finished_at=now(),report=%s WHERE crawl=%s""",
                 ("failed" if report is None else "complete", None if report is None else Jsonb(report), crawl))


def due_slot(now):
    """Return the latest crawl slot at or before now."""
    slots = [datetime.combine(now.date() - timedelta(days=days), time.fromisoformat(slot), timezone.utc)
             for days in (0, 1) for slot in CRAWL_SLOTS]
    return max(slot for slot in slots if slot <= now)


def queue_crawl(conn, slot):
    conn.execute("INSERT INTO rolewatch_index.crawl_runs (slot) VALUES (%s) ON CONFLICT (slot) DO NOTHING", (slot,))


def claim_crawl(conn, worker_id):
    """Claim the oldest queued crawl, or resume one whose worker lost its lease."""
    # Workers overlap during a deploy. Serialize claims so the running check sees every committed claim.
    conn.execute("SELECT pg_advisory_xact_lock(111922)")
    return conn.execute("""
        WITH candidate AS (
            SELECT id FROM rolewatch_index.crawl_runs
            WHERE state='queued' OR (state='running' AND lease_expires_at<=clock_timestamp())
            ORDER BY slot LIMIT 1 FOR UPDATE SKIP LOCKED
        )
        UPDATE rolewatch_index.crawl_runs r SET state='running',started_at=COALESCE(r.started_at,now()),
            worker_id=%s,claim_id=gen_random_uuid(),lease_expires_at=clock_timestamp()+%s
        FROM candidate WHERE r.id=candidate.id
          AND NOT EXISTS (SELECT FROM rolewatch_index.crawl_runs a WHERE a.state='running'
                          AND a.id<>r.id AND a.lease_expires_at>clock_timestamp())
        RETURNING r.*
    """, (worker_id, LEASE_DURATION)).fetchone()


def renew_crawl_lease(conn, worker_id):
    # A source write locks the run row. Skip it rather than hold the workspace lease renewals waiting.
    conn.execute("""UPDATE rolewatch_index.crawl_runs SET lease_expires_at=clock_timestamp()+%s
                    WHERE id IN (SELECT id FROM rolewatch_index.crawl_runs
                                 WHERE state='running' AND worker_id=%s AND lease_expires_at>clock_timestamp()
                                 FOR UPDATE SKIP LOCKED)""",
                 (LEASE_DURATION, worker_id))


def check_crawl_claim(conn, run, *, lock=False):
    check_worker_stopping()
    held = conn.execute(f"""SELECT 1 FROM rolewatch_index.crawl_runs WHERE id=%s AND state='running'
                            AND claim_id=%s AND lease_expires_at>clock_timestamp(){' FOR UPDATE' if lock else ''}""",
                        (run["id"], run["claim_id"])).fetchone()
    if not held:
        raise CancelledError


def finish_crawl(conn, run, state):
    check_crawl_claim(conn, run, lock=True)
    conn.execute("""UPDATE rolewatch_index.crawl_runs SET state=%s,finished_at=now(),claim_id=NULL,lease_expires_at=NULL
                    WHERE id=%s""", (state, run["id"]))


def crawl_sources(conn, run_id):
    """Active sources this crawl has not finished."""
    return conn.execute("""
        SELECT s.id, s.kind, s.url, s.employer AS name, s.last_complete_read
        FROM rolewatch_index.sources s
        WHERE s.state='active' AND NOT EXISTS (
            SELECT FROM rolewatch_index.crawl_steps c WHERE c.run_id=%s AND c.source_id=s.id)
        ORDER BY s.id
    """, (run_id,)).fetchall()


def known_postings(conn, source_id):
    """The current posting of each open opening this source lists, by posting key."""
    rows = conn.execute("""
        SELECT v.posting FROM rolewatch_index.opening_sources os
        JOIN rolewatch_index.openings o ON o.id=os.opening_id AND o.state='open'
        JOIN rolewatch_index.posting_versions v ON v.opening_id=o.id AND v.version=o.current_version
        WHERE os.source_id=%s AND os.present
    """, (source_id,)).fetchall()
    return {row["posting"]["key"]: row["posting"] for row in rows}


def _published_at(raw):
    # The same fields as jobs.posting_published.
    value = raw.get("publishedAt") or raw.get("first_published")
    try:
        published = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return published if published.tzinfo else published.replace(tzinfo=timezone.utc)


def upsert_posting(conn, source_id, posting):
    """Store a posting as a version of the opening its identity keys resolve to."""
    keys = sorted({*identity_keys(posting), ats_identity_key(posting["key"])})
    # The raw payload carries display markup and fetch metadata, so it does not define a version.
    version = digest({key: value for key, value in posting.items() if key != "raw"})
    # shortcut: the oldest matching opening wins; idx-3d merges openings that match more than once.
    opening = conn.execute("""SELECT id,current_version,identity_keys FROM rolewatch_index.openings
                              WHERE identity_keys && %s ORDER BY id LIMIT 1 FOR UPDATE""", (keys,)).fetchone()
    new_opening = opening is None
    if new_opening:
        opening = conn.execute("""
            INSERT INTO rolewatch_index.openings (identity_keys,title,employer,current_version,published_at)
            VALUES (%s,%s,%s,%s,%s) RETURNING id,current_version,identity_keys
        """, (keys, posting["title"], posting["company"], version, _published_at(posting.get("raw") or {}))).fetchone()
    new_version = conn.execute("""INSERT INTO rolewatch_index.posting_versions (opening_id,version,posting,source_id)
                                  VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                               (opening["id"], version, Jsonb(posting), source_id)).rowcount > 0
    if not new_opening:
        conn.execute("""UPDATE rolewatch_index.openings SET title=%s,employer=%s,current_version=%s,
                            identity_keys=ARRAY(SELECT DISTINCT unnest(identity_keys || %s::text[]) ORDER BY 1),
                            state='open',closed_at=NULL,
                            published_at=COALESCE(published_at,%s)
                        WHERE id=%s""",
                     (posting["title"], posting["company"], version, keys,
                      _published_at(posting.get("raw") or {}), opening["id"]))
    return opening["id"], new_opening, new_version and not new_opening


def _mark_present(conn, source_id, opening_ids):
    conn.execute("""INSERT INTO rolewatch_index.opening_sources (opening_id,source_id)
                    SELECT unnest(%s::bigint[]),%s
                    ON CONFLICT (opening_id,source_id) DO UPDATE SET last_seen=now(),present=true""",
                 (opening_ids, source_id))
    conn.execute("UPDATE rolewatch_index.openings SET last_seen=now() WHERE id=ANY(%s)", (opening_ids,))


def _close(conn, source_id, opening_ids, linked):
    """Close openings this source no longer lists. Returns the count, or None when held for review."""
    if opening_ids and len(opening_ids) > MAX_CLOSURE_SHARE * linked:
        conn.execute("UPDATE rolewatch_index.sources SET state='paused',updated_at=now() WHERE id=%s", (source_id,))
        return None
    conn.execute("""UPDATE rolewatch_index.opening_sources SET present=false
                    WHERE source_id=%s AND opening_id=ANY(%s)""", (source_id, opening_ids))
    # Another source can still list the same opening.
    return conn.execute("""UPDATE rolewatch_index.openings o SET state='closed',closed_at=now()
                           WHERE id=ANY(%s) AND NOT EXISTS (SELECT FROM rolewatch_index.opening_sources os
                                                            WHERE os.opening_id=o.id AND os.present)""",
                        (opening_ids,)).rowcount


def _listed(conn, source_id, keys=None):
    """The open openings this source lists, or only those with one of these posting keys."""
    identities = None if keys is None else [ats_identity_key(key) for key in keys]
    return [row["opening_id"] for row in conn.execute("""
        SELECT os.opening_id FROM rolewatch_index.opening_sources os
        JOIN rolewatch_index.openings o ON o.id=os.opening_id AND o.state='open'
        WHERE os.source_id=%s AND os.present AND (%s::text[] IS NULL OR o.identity_keys && %s::text[])
    """, (source_id, identities, identities)).fetchall()]


def _listed_count(conn, source_id):
    return conn.execute("""SELECT count(*) AS n FROM rolewatch_index.opening_sources os
                           JOIN rolewatch_index.openings o ON o.id=os.opening_id AND o.state='open'
                           WHERE os.source_id=%s AND os.present""", (source_id,)).fetchone()["n"]


def _feed_lead(kind, posting):
    """The supported employer board a feed item links to, and the requisition there."""
    lead = ats_lead(posting.get("application_url") or "") if kind in FEEDS else None
    return None if not lead or is_jobgether_repost_board(lead[0]["url"]) else lead


def _listed_elsewhere(conn, source_id, key):
    return conn.execute("""SELECT 1 FROM rolewatch_index.openings o
                           JOIN rolewatch_index.opening_sources os ON os.opening_id=o.id AND os.present
                           WHERE o.state='open' AND os.source_id<>%s AND o.identity_keys && %s LIMIT 1""",
                        (source_id, [key])).fetchone() is not None


def _save_postings(conn, source, postings):
    present, counts = set(), Counter(new_openings=0, new_versions=0, leads=0, new_sources=0)
    for posting in postings:
        if lead := _feed_lead(source["kind"], posting):
            board, requisition = lead
            counts["new_sources"] += register_source(conn, board["kind"], board["url"], board["name"], "feed")
            # The employer's board publishes the opening once the index holds it from there. Until then the feed
            # item stands for it, and the board's read merges into it through the requisition they share.
            if _listed_elsewhere(conn, source["id"], ats_identity_key(posting_key(board["kind"], board["url"], requisition))):
                counts["leads"] += 1
                continue
        opening_id, opened, versioned = upsert_posting(conn, source["id"], posting)
        present.add(opening_id)
        counts["new_openings"] += opened
        counts["new_versions"] += versioned
    _mark_present(conn, source["id"], sorted(present))
    return present, counts


def _record_step(conn, run, source, step, error, duration_ms):
    if step["state"] != "complete":
        conn.execute("""UPDATE rolewatch_index.sources SET consecutive_failures=consecutive_failures+1,
                            state=CASE WHEN consecutive_failures+1>=%s THEN 'paused' ELSE state END,
                            updated_at=now() WHERE id=%s""", (SOURCE_FAILURE_LIMIT, source["id"]))
    # Lock the run only to commit, so the worker keeps renewing its lease during a long write.
    check_crawl_claim(conn, run, lock=True)
    conn.execute("""INSERT INTO rolewatch_index.crawl_steps
                        (run_id,source_id,state,seen,new_openings,new_versions,closed,error,duration_ms)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                 (run["id"], source["id"], step["state"], step["seen"], step["new_openings"], step["new_versions"],
                  step["closed"], error, duration_ms))


def record_source_read(run, source, postings, *, complete, error=None, duration_ms=None):
    """Save one source read of a crawl and its step in one transaction."""
    with db(control=True) as conn:
        # Close before this read's new openings are linked, so they cannot dilute the closure share.
        linked = _listed(conn, source["id"]) if complete else []
        present, counts = _save_postings(conn, source, postings)
        absent = [opening for opening in linked if opening not in present]
        closed = _close(conn, source["id"], absent, len(linked)) if complete else 0
        if complete:
            conn.execute("""UPDATE rolewatch_index.sources SET consecutive_failures=0,last_complete_read=now(),
                                last_yield=%s,updated_at=now() WHERE id=%s""", (len(present), source["id"]))
        step = {"state": "complete" if complete else "partial" if present else "error", "seen": len(present),
                **counts, "closed": closed or 0}
        _record_step(conn, run, source, step, error, duration_ms)
    return {**step, "held_for_review": closed is None}


def record_changes(run, source, postings, removed_keys, through, read):
    """Save one batch of a change feed in its own transaction. Close the ads it reports removed, or, at the end of
    a whole listing (removed_keys None), the ads that listing left out. read carries this read across its batches:
    the openings listed before it began, and the openings it saved. A batch that reads through a time advances the
    source to it, unless its closures were held for review."""
    with db(control=True) as conn:
        # Count before this read's new openings are linked, so they cannot dilute the closure share.
        if removed_keys is None and "linked" not in read:
            read["linked"] = _listed(conn, source["id"])
        linked = _listed_count(conn, source["id"]) if removed_keys else 0
        present, counts = _save_postings(conn, source, postings)
        read.setdefault("saved", set()).update(present)
        if removed_keys is None:
            gone = [opening for opening in read["linked"] if opening not in read["saved"]] if through else []
            closed = _close(conn, source["id"], gone, len(read["linked"]))
        else:
            closed = _close(conn, source["id"], _listed(conn, source["id"], removed_keys), linked) if removed_keys else 0
        if through is not None and closed is not None:
            conn.execute("""UPDATE rolewatch_index.sources SET consecutive_failures=0,last_complete_read=%s,
                                last_yield=%s,updated_at=now() WHERE id=%s""",
                         (through, _listed_count(conn, source["id"]), source["id"]))
        check_crawl_claim(conn, run, lock=True)
    return {"seen": len(present), **counts, "closed": closed or 0, "held_for_review": closed is None}


def record_change_step(run, source, totals, *, error=None, duration_ms=None):
    """Record a change feed's step once its batches are saved. As for a board, a read held for review is complete."""
    step = {**totals, "state": "complete" if error is None else "partial" if totals["seen"] else "error"}
    with db(control=True) as conn:
        _record_step(conn, run, source, step, error, duration_ms)
    return step


def index_summary(conn):
    return conn.execute("""
        SELECT (SELECT count(*) FROM rolewatch_index.sources WHERE state='active') AS active_sources,
               (SELECT count(*) FROM rolewatch_index.sources WHERE state='paused') AS paused_sources,
               (SELECT count(*) FROM rolewatch_index.openings WHERE state='open') AS open_openings,
               (SELECT COALESCE(sum(s.new_openings),0) FROM rolewatch_index.crawl_steps s
                WHERE s.run_id=(SELECT id FROM rolewatch_index.crawl_runs WHERE state='complete'
                                ORDER BY slot DESC LIMIT 1))::int AS new_on_last_crawl
    """).fetchone()


def save_coverage_scorecard(conn, sample, scorecard, crawl_run_id=None):
    conn.execute("""INSERT INTO rolewatch_index.coverage_scorecards (sample,crawl_run_id,scorecard)
                    VALUES (%s,%s,%s)""", (sample, crawl_run_id, Jsonb(scorecard)))


def last_coverage_scorecard(conn, sample):
    return conn.execute("""SELECT created_at FROM rolewatch_index.coverage_scorecards WHERE sample=%s
                           ORDER BY created_at DESC LIMIT 1""", (sample,)).fetchone()
