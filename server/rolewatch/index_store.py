"""The only writer of the shared job index in schema rolewatch_index."""
from concurrent.futures import CancelledError
from datetime import datetime, time, timedelta, timezone

from psycopg.types.json import Jsonb

from .boards import ats_identity_key, is_jobgether_repost_board, validate_source
from .screening_runs import LEASE_DURATION
from .store import check_worker_stopping, db, digest, identity_keys

# A read that would close more than this share of a source's open openings closes none.
MAX_CLOSURE_SHARE = 0.5
SOURCE_FAILURE_LIMIT = 5
CRAWL_SLOTS = ("05:00", "17:00")
# A harvest whose process stopped this long ago is taken over by the next worker.
HARVEST_STALE_AFTER = timedelta(hours=1)
# A JobPosting site found to have no job sitemap is not validated again for this long, whichever crawl lists it.
SITE_REJECTION_DAYS = timedelta(days=180)
LISTED_LEAD_WINDOW = timedelta(days=7)
# Leads unseen this long are deleted. idx-4a reads the current ones.
LEAD_RETENTION = timedelta(days=30)
# A listed page without a posting is checked again on its refresh turn. One unchecked this long is no longer listed.
PAGE_WITHOUT_POSTING_RETENTION = timedelta(days=30)


def register_source(conn, kind, url, employer, origin, *, aggregator=False):
    """Register a validated board once. A known URL keeps its first origin and state. Returns whether it is new.

    An aggregator's postings are saved as leads, never as openings."""
    url = validate_source(kind, url)
    new = conn.execute("""INSERT INTO rolewatch_index.sources (kind,url,employer,origin) VALUES (%s,%s,%s,%s)
                          ON CONFLICT (url) DO NOTHING""", (kind, url, employer, origin)).rowcount > 0
    if new and aggregator:  # Earlier migrations register sources before the aggregator column exists.
        conn.execute("UPDATE rolewatch_index.sources SET aggregator=true WHERE url=%s", (url,))
    return new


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
    """Registered board URLs, and the ones a harvest of this crawl, or a recent one for a site, already rejected."""
    known = {row["url"] for row in conn.execute("SELECT url FROM rolewatch_index.sources")}
    rejected = {row["url"] for row in conn.execute(
        """SELECT url FROM rolewatch_index.harvest_rejections
           WHERE crawl=%s OR (kind='jsonld' AND rejected_at>now()-%s)""", (crawl, SITE_REJECTION_DAYS))}
    return known, rejected


def renew_harvest(conn, crawl):
    conn.execute("UPDATE rolewatch_index.harvests SET heartbeat_at=now() WHERE crawl=%s", (crawl,))


def record_harvested_board(conn, crawl, board, outcome):
    """Register a validated board, or record why it was rejected. A transient failure records nothing."""
    renew_harvest(conn, crawl)
    if outcome == "validated":
        # A site's validation finds its sources. A board is its own source.
        return sum(register_source(conn, source["kind"], source["url"], source["name"], "harvest",
                                   aggregator=source.get("aggregator", False))
                   for source in board.get("sources", [board]))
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
    """Active sources this crawl has not finished, taking each host in turn.

    host_slot caps requests per host, so sources on one host in a row would hold every crawl slot while they wait."""
    return conn.execute("""
        SELECT s.id, s.kind, s.url, s.employer AS name, s.aggregator
        FROM rolewatch_index.sources s
        WHERE s.state='active' AND NOT EXISTS (
            SELECT FROM rolewatch_index.crawl_steps c WHERE c.run_id=%s AND c.source_id=s.id)
        ORDER BY row_number() OVER (PARTITION BY substring(s.url FROM '^https://([^/?#:]+)') ORDER BY s.id), s.id
    """, (run_id,)).fetchall()


def known_postings(conn, source):
    """The current posting of each open opening this source lists, or each lead an aggregator lists, by key."""
    if source.get("aggregator"):
        # Every read saves the leads it lists, so an older lead is no longer listed.
        rows = conn.execute("""SELECT posting FROM rolewatch_index.leads WHERE source_id=%s AND last_seen>now()-%s""",
                            (source["id"], LISTED_LEAD_WINDOW)).fetchall()
        return {row["posting"]["key"]: row["posting"] for row in rows}
    rows = conn.execute("""
        SELECT v.posting FROM rolewatch_index.opening_sources os
        JOIN rolewatch_index.openings o ON o.id=os.opening_id AND o.state='open'
        JOIN rolewatch_index.posting_versions v ON v.opening_id=o.id AND v.version=o.current_version
        WHERE os.source_id=%s AND os.present
    """, (source["id"],)).fetchall()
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


def close_absent(conn, source_id, present_ids, *, gone_keys=(), complete=True):
    """Close the openings whose own page this read found gone, and, after a complete read, the ones it no longer
    lists. Returns the count closed and whether the read was held for review.

    A complete read that would close most of what the source listed is held: the source is paused and closes only
    what was confirmed gone page by page, so a wave of expiring postings does not count as a broken read."""
    linked = {row["opening_id"]: row["gone"] for row in conn.execute("""
        SELECT os.opening_id, bool_or(v.posting->>'key'=ANY(%s)) AS gone
        FROM rolewatch_index.opening_sources os
        JOIN rolewatch_index.openings o ON o.id=os.opening_id AND o.state='open'
        JOIN rolewatch_index.posting_versions v ON v.opening_id=o.id AND v.source_id=os.source_id
        WHERE os.source_id=%s AND os.present GROUP BY os.opening_id""", (list(gone_keys), source_id))}
    gone = [opening for opening, confirmed in linked.items() if confirmed and opening not in present_ids]
    absent = [opening for opening in linked if opening not in present_ids and opening not in gone] if complete else []
    held = bool(absent) and len(absent) > MAX_CLOSURE_SHARE * (len(linked) - len(gone))
    if held:
        conn.execute("UPDATE rolewatch_index.sources SET state='paused',updated_at=now() WHERE id=%s", (source_id,))
        absent = []
    absent += gone
    conn.execute("""UPDATE rolewatch_index.opening_sources SET present=false
                    WHERE source_id=%s AND opening_id=ANY(%s)""", (source_id, absent))
    # Another source can still list the same opening.
    return conn.execute("""UPDATE rolewatch_index.openings o SET state='closed',closed_at=now()
                           WHERE id=ANY(%s) AND NOT EXISTS (SELECT FROM rolewatch_index.opening_sources os
                                                            WHERE os.opening_id=o.id AND os.present)""",
                        (absent,)).rowcount, held


def pages_without_posting(conn, source_id):
    return {row["key"] for row in conn.execute(
        "SELECT key FROM rolewatch_index.pages_without_posting WHERE source_id=%s", (source_id,))}


def _record_pages_without_posting(conn, source_id, keys, posting_keys):
    """Remember the pages this read found no posting on, forget the ones that now hold one, and drop the ones
    no read has checked for a long time, which the source no longer lists."""
    conn.execute("""INSERT INTO rolewatch_index.pages_without_posting (source_id,key) SELECT %s,unnest(%s::text[])
                    ON CONFLICT (source_id,key) DO UPDATE SET checked_at=now()""", (source_id, sorted(keys)))
    conn.execute("""DELETE FROM rolewatch_index.pages_without_posting
                    WHERE source_id=%s AND (key=ANY(%s) OR checked_at<now()-%s)""",
                 (source_id, posting_keys, PAGE_WITHOUT_POSTING_RETENTION))


def save_leads(conn, source_id, postings, gone=()):
    """Save an aggregator's ads as leads to their employers' postings, and drop the ones gone or long unlisted.
    A lead keeps its first sighting."""
    conn.cursor().executemany("""
        INSERT INTO rolewatch_index.leads (source_id,key,url,employer,title,posting) VALUES (%s,%s,%s,%s,%s,%s)
        ON CONFLICT (source_id,key) DO UPDATE SET url=EXCLUDED.url,employer=EXCLUDED.employer,title=EXCLUDED.title,
            posting=EXCLUDED.posting,last_seen=now()
    """, [(source_id, posting["key"], posting["url"], posting["company"], posting["title"], Jsonb(posting))
          for posting in postings])
    conn.execute("DELETE FROM rolewatch_index.leads WHERE source_id=%s AND (last_seen<now()-%s OR key=ANY(%s))",
                 (source_id, LEAD_RETENTION, list(gone)))


def posting_hosts(conn):
    """One open posting URL for each host the index's openings are published on."""
    return conn.execute("""
        SELECT DISTINCT ON (host) host, url FROM (
            SELECT lower(substring(v.posting->>'url' FROM '^https://([^/?#:]+)')) AS host, v.posting->>'url' AS url
            FROM rolewatch_index.openings o
            JOIN rolewatch_index.posting_versions v ON v.opening_id=o.id AND v.version=o.current_version
            WHERE o.state='open') postings
        WHERE host IS NOT NULL ORDER BY host
    """).fetchall()


def record_source_read(run, source, postings, *, complete, error=None, duration_ms=None, gone=(), without_posting=()):
    """Save one source read of a crawl and its step in one transaction.

    gone holds the keys of postings whose own page the read found gone, and without_posting the listed pages it
    found no posting on."""
    with db(control=True) as conn:
        present, new_openings, new_versions, closed, held = set(), 0, 0, 0, False
        if source.get("aggregator"):
            save_leads(conn, source["id"], postings, gone)
            # A gone lead's page stays skipped like any page without a posting, so no later read revives it.
            without_posting = {*without_posting, *gone}
            seen = len(postings)
        else:
            for posting in postings:
                opening_id, opened, versioned = upsert_posting(conn, source["id"], posting)
                present.add(opening_id)
                new_openings += opened
                new_versions += versioned
            # Close before linking this read's new openings, so they cannot dilute the closure share.
            closed, held = close_absent(conn, source["id"], present, gone_keys=gone, complete=complete)
            _mark_present(conn, source["id"], sorted(present))
            seen = len(present)
        _record_pages_without_posting(conn, source["id"], without_posting, [posting["key"] for posting in postings])
        if complete:
            conn.execute("""UPDATE rolewatch_index.sources SET consecutive_failures=0,last_complete_read=now(),
                                last_yield=%s,updated_at=now() WHERE id=%s""", (seen, source["id"]))
        else:
            conn.execute("""UPDATE rolewatch_index.sources SET consecutive_failures=consecutive_failures+1,
                                state=CASE WHEN consecutive_failures+1>=%s THEN 'paused' ELSE state END,
                                updated_at=now() WHERE id=%s""", (SOURCE_FAILURE_LIMIT, source["id"]))
        step = {"state": "complete" if complete else "partial" if seen else "error", "seen": seen,
                "new_openings": new_openings, "new_versions": new_versions, "closed": closed}
        # Lock the run only to commit, so the worker keeps renewing its lease during a long write.
        check_crawl_claim(conn, run, lock=True)
        conn.execute("""INSERT INTO rolewatch_index.crawl_steps
                            (run_id,source_id,state,seen,new_openings,new_versions,closed,error,duration_ms)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                     (run["id"], source["id"], step["state"], step["seen"], new_openings, new_versions,
                      step["closed"], error, duration_ms))
    return {**step, "held_for_review": held}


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
