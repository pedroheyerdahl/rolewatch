"""The only writer of the shared job index in schema rolewatch_index."""
from collections import Counter
from concurrent.futures import CancelledError
from datetime import datetime, time, timedelta, timezone

from psycopg.types.json import Jsonb

from .boards import FEEDS, ats_identity_key, ats_lead, is_jobgether_repost_board, validate_source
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
    """The latest posting this source saved for each open opening it lists, by posting key."""
    rows = conn.execute("""
        SELECT v.posting FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
        WHERE p.source_id=%s AND p.present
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


def _page_keys(posting, url):
    """Keys for the exact published page, without aliases from forms or identifiers shared across sites."""
    if not url:
        return []
    return [key for key in identity_keys({"url": url, "title": posting["title"], "company": posting["company"]})
            if key.startswith(("url:", "ats:"))]


def _posting_keys(posting):
    keys = {*identity_keys(posting), ats_identity_key(posting["key"])}
    if posting["key"].partition(":")[0] in FEEDS:
        keys.update("feed-lead:" + key for key in _page_keys(posting, posting.get("application_url")))
    return keys


def _linked_opening(conn, page_keys, *, feed):
    """Resolve a direct link only across a feed and a verified publisher of that exact page."""
    lookup = page_keys if feed else ["feed-lead:" + key for key in page_keys]
    candidates = conn.execute("""
        SELECT o.id,v.posting
        FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_presence p ON p.opening_id=o.id
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
        JOIN rolewatch_index.sources s ON s.id=p.source_id
        WHERE o.identity_keys && %s AND p.present AND (s.kind=ANY(%s))<>%s
        ORDER BY o.id FOR UPDATE OF o
    """, (lookup, list(FEEDS), feed)).fetchall()
    field = "url" if feed else "application_url"
    page_keys = set(page_keys)
    matches = {row["id"]: row for row in candidates
               if page_keys.intersection(_page_keys(row["posting"], row["posting"].get(field)))}
    return next(iter(matches.values())) if len(matches) == 1 else None


def _detach_feed_copy(conn, source_id, opening_id):
    """Remove the moved ad's aliases and presence from its former opening, preserving its version history."""
    kept = conn.execute("""
        SELECT v.posting FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.source_id)=(p.opening_id,p.source_id)
             AND v.posting->>'key'=p.posting_key
        WHERE p.opening_id=%s
    """, (opening_id,))
    keys = {key for row in kept for key in _posting_keys(row["posting"])}
    conn.execute("UPDATE rolewatch_index.openings SET identity_keys=%s WHERE id=%s", (sorted(keys), opening_id))
    conn.execute("""
        UPDATE rolewatch_index.opening_sources os SET present=false
        WHERE opening_id=%s AND source_id=%s AND NOT EXISTS (
            SELECT FROM rolewatch_index.posting_presence p
            WHERE (p.opening_id,p.source_id)=(os.opening_id,os.source_id) AND p.present
        )
    """, (opening_id, source_id))
    _refresh_openings(conn, [opening_id])


def upsert_posting(conn, source_id, posting):
    """Store a posting as a version of the opening its identity keys resolve to."""
    keys = _posting_keys(posting)
    base_keys = sorted(key for key in keys if not key.startswith("feed-lead:"))
    feed = posting["key"].partition(":")[0] in FEEDS
    # The raw payload carries display markup and fetch metadata, so it does not define a version.
    version = digest({key: value for key, value in posting.items() if key != "raw"})
    # shortcut: the oldest matching opening wins; idx-3d merges openings that match more than once.
    opening = conn.execute("""SELECT id FROM rolewatch_index.openings
                              WHERE identity_keys && %s
                              ORDER BY (%s AND %s=ANY(identity_keys)) DESC,id LIMIT 1 FOR UPDATE""",
                           (base_keys, feed, ats_identity_key(posting["key"]))).fetchone()
    previous = None
    if feed or opening is None:
        direct = _page_keys(posting, posting.get("application_url") if feed else posting["url"])
        linked = _linked_opening(conn, direct, feed=feed) if direct else None
        if linked:
            if opening and opening["id"] != linked["id"]:
                previous = conn.execute("""
                    SELECT opening_id FROM rolewatch_index.posting_presence WHERE (source_id,posting_key)=(%s,%s)
                """, (source_id, posting["key"])).fetchone()
            opening = linked
    keys = sorted(keys)
    published = _published_at(posting.get("raw") or {})
    new_opening = opening is None
    if new_opening:
        opening = conn.execute("""
            INSERT INTO rolewatch_index.openings (identity_keys,title,employer,current_version,published_at)
            VALUES (%s,%s,%s,%s,%s) RETURNING id
        """, (keys, posting["title"], posting["company"], version, published)).fetchone()
    new_version = conn.execute("""INSERT INTO rolewatch_index.posting_versions (opening_id,version,posting,source_id)
                                  VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                               (opening["id"], version, Jsonb(posting), source_id)).rowcount > 0
    conn.execute("""INSERT INTO rolewatch_index.posting_presence (source_id,posting_key,opening_id,version)
                    VALUES (%s,%s,%s,%s) ON CONFLICT (source_id,posting_key) DO UPDATE
                    SET opening_id=EXCLUDED.opening_id,version=EXCLUDED.version,present=true,last_seen=now()""",
                 (source_id, posting["key"], opening["id"], version))
    if not new_opening:
        conn.execute("""UPDATE rolewatch_index.openings SET
                            identity_keys=ARRAY(SELECT DISTINCT unnest(identity_keys || %(keys)s::text[]) ORDER BY 1),
                            published_at=COALESCE(published_at,%(published)s)
                        WHERE id=%(id)s AND (NOT identity_keys @> %(keys)s::text[]
                            OR (published_at IS NULL AND %(published)s::timestamptz IS NOT NULL))""",
                     {"keys": keys, "published": published, "id": opening["id"]})
    if previous and previous["opening_id"] != opening["id"]:
        _detach_feed_copy(conn, source_id, previous["opening_id"])
    return opening["id"], new_opening, new_version and not new_opening


def _mark_present(conn, source_id, opening_ids):
    conn.execute("""INSERT INTO rolewatch_index.opening_sources (opening_id,source_id)
                    SELECT unnest(%s::bigint[]),%s
                    ON CONFLICT (opening_id,source_id) DO UPDATE SET last_seen=now(),present=true""",
                 (opening_ids, source_id))
    _refresh_openings(conn, opening_ids)


def _refresh_openings(conn, opening_ids):
    """Show the latest live employer posting or feed copy, or close the opening when neither is present."""
    if not opening_ids:
        return 0
    rows = conn.execute("""
        WITH latest AS (
            SELECT DISTINCT ON (p.opening_id) p.opening_id,p.version,p.present,v.posting,
                   max(p.last_seen) OVER (PARTITION BY p.opening_id) AS last_seen
            FROM rolewatch_index.posting_presence p
            JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
            JOIN rolewatch_index.sources s ON s.id=p.source_id
            WHERE p.opening_id=ANY(%s)
            ORDER BY p.opening_id,p.present DESC,(p.present AND s.kind=ANY(%s)),p.last_seen DESC,p.version
        )
        UPDATE rolewatch_index.openings o SET
            current_version=COALESCE(latest.version,o.current_version),
            title=COALESCE(latest.posting->>'title',o.title),
            employer=COALESCE(latest.posting->>'company',o.employer),
            last_seen=GREATEST(o.last_seen,latest.last_seen),
            state=CASE WHEN latest.present THEN 'open' ELSE 'closed' END,
            closed_at=CASE WHEN latest.present IS NOT TRUE THEN COALESCE(o.closed_at,now()) END
        FROM rolewatch_index.openings old LEFT JOIN latest ON latest.opening_id=old.id AND (
            latest.present OR NOT EXISTS (
                SELECT FROM rolewatch_index.posting_versions v WHERE (v.opening_id,v.version)=(old.id,old.current_version)
            )
        )
        WHERE o.id=old.id AND old.id=ANY(%s)
        RETURNING o.state
    """, (opening_ids, list(FEEDS), opening_ids)).fetchall()
    return sum(row["state"] == "closed" for row in rows)


def _close(conn, source_id, posting_keys, linked, *, removed=False):
    """Withdraw missing postings from a full read or explicit removals from an incremental read."""
    affected = conn.execute("""
        SELECT p.opening_id,bool_and((p.posting_key=ANY(%s))=%s) AS unlisted
        FROM rolewatch_index.posting_presence p
        WHERE p.source_id=%s AND p.present AND (NOT %s OR p.opening_id IN (
            SELECT opening_id FROM rolewatch_index.posting_presence
            WHERE source_id=%s AND posting_key=ANY(%s) AND present
        ))
        GROUP BY p.opening_id HAVING bool_or((p.posting_key=ANY(%s))=%s)
    """, (posting_keys, removed, source_id, removed, source_id, posting_keys, posting_keys, removed)).fetchall()
    unlisted = [row["opening_id"] for row in affected if row["unlisted"]]
    if unlisted and len(unlisted) > MAX_CLOSURE_SHARE * linked:
        conn.execute("UPDATE rolewatch_index.sources SET state='paused',updated_at=now() WHERE id=%s", (source_id,))
        return None
    conn.execute("""UPDATE rolewatch_index.posting_presence SET present=false
                    WHERE source_id=%s AND present AND (posting_key=ANY(%s))=%s""",
                 (source_id, posting_keys, removed))
    conn.execute("""UPDATE rolewatch_index.opening_sources SET present=false
                    WHERE source_id=%s AND opening_id=ANY(%s)""", (source_id, unlisted))
    return _refresh_openings(conn, [row["opening_id"] for row in affected])


def _listed_count(conn, source_id):
    return conn.execute("""SELECT count(*) AS n FROM rolewatch_index.opening_sources os
                           JOIN rolewatch_index.openings o ON o.id=os.opening_id AND o.state='open'
                           WHERE os.source_id=%s AND os.present""", (source_id,)).fetchone()["n"]


def _save_postings(conn, source, postings):
    present, counts = set(), Counter(new_openings=0, new_versions=0, leads=0, new_sources=0)
    feed = source["kind"] in FEEDS
    for posting in postings:
        lead = ats_lead(posting.get("application_url") or "") if feed else None
        if lead and not is_jobgether_repost_board(lead[0]["url"]):
            board, _ = lead
            counts["new_sources"] += register_source(conn, board["kind"], board["url"], board["name"], "feed")
        opening_id, opened, versioned = upsert_posting(conn, source["id"], posting)
        present.add(opening_id)
        counts["new_openings"] += opened
        counts["new_versions"] += versioned
    _mark_present(conn, source["id"], sorted(present))
    if present and feed:
        counts["leads"] = conn.execute("""
            SELECT count(*) AS n FROM rolewatch_index.openings o
            JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
            JOIN rolewatch_index.sources s ON s.id=v.source_id
            WHERE o.id=ANY(%s) AND s.kind<>ALL(%s)
        """, (list(present), list(FEEDS))).fetchone()["n"]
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
        # Count before this read's new openings are linked, so they cannot dilute the closure share.
        linked = _listed_count(conn, source["id"]) if complete else 0
        present, counts = _save_postings(conn, source, postings)
        closed = _close(conn, source["id"], [posting["key"] for posting in postings], linked) if complete else 0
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
    the number of openings listed before it began, and the posting keys it saved. A batch that reads through a time advances the
    source to it, unless its closures were held for review."""
    with db(control=True) as conn:
        # Count before this read's new openings are linked, so they cannot dilute the closure share.
        if removed_keys is None and "linked" not in read:
            read["linked"] = _listed_count(conn, source["id"])
        linked = _listed_count(conn, source["id"]) if removed_keys else 0
        present, counts = _save_postings(conn, source, postings)
        read.setdefault("saved", set()).update(present)
        if removed_keys is None:
            read.setdefault("keys", set()).update(posting["key"] for posting in postings)
            closed = _close(conn, source["id"], list(read["keys"]), read["linked"]) if through else 0
        else:
            closed = _close(conn, source["id"], removed_keys, linked, removed=True) if removed_keys else 0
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
