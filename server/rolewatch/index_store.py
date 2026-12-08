"""The only writer of the shared job index in schema rolewatch_index."""
from concurrent.futures import CancelledError
from datetime import datetime, time, timedelta, timezone

from psycopg.types.json import Jsonb

from .boards import ats_identity_key, is_jobgether_repost_board, validate_source
from .queues import COMPANY_NAME_KEY_SQL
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
        SELECT s.id, s.kind, s.url, s.employer AS name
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


def _posting_keys(posting):
    return {*identity_keys(posting), ats_identity_key(posting["key"])}


def upsert_posting(conn, source_id, posting):
    """Store a posting as a version of the opening its identity keys resolve to."""
    keys = sorted(_posting_keys(posting))
    # The raw payload carries display markup and fetch metadata, so it does not define a version.
    version = digest({key: value for key, value in posting.items() if key != "raw"})
    matches = conn.execute("""SELECT id,current_version,identity_keys FROM rolewatch_index.openings
                              WHERE identity_keys && %s AND state<>'merged' ORDER BY id FOR UPDATE""",
                           (keys,)).fetchall()
    if len(matches) > 1:
        # A reversed merge is an explicit decision to keep these openings apart, even if
        # an old bridge still carries their shared alias or one side now has a different opening ID.
        ids = [row["id"] for row in matches]
        splits = {frozenset((row["first"], row["second"])) for row in conn.execute("""
            WITH RECURSIVE lineage AS (
                SELECT id,id AS survivor FROM rolewatch_index.openings WHERE id=ANY(%s)
                UNION ALL SELECT o.id,l.survivor FROM rolewatch_index.openings o
                    JOIN lineage l ON o.merged_into=l.id
            )
            SELECT a.survivor AS first,b.survivor AS second FROM rolewatch_index.opening_merges m
            JOIN lineage a ON a.id=m.opening_id JOIN lineage b ON b.id=m.into_id
            WHERE m.reversed_at IS NOT NULL AND a.survivor<>b.survivor
        """, (ids,))}
        if splits:
            native = {row["opening_id"] for row in conn.execute("""
                SELECT opening_id FROM rolewatch_index.posting_presence
                WHERE source_id=%s AND posting_key=%s
            """, (source_id, posting["key"]))}
            matches.sort(key=lambda row: row["id"] not in native)
            selected = []
            for row in matches:
                if not any(frozenset((row["id"], other["id"])) in splits for other in selected):
                    selected.append(row)
            matches = sorted(selected, key=lambda row: row["id"])
    opening = matches[0] if matches else None
    published = _published_at(posting.get("raw") or {})
    new_opening = opening is None
    if new_opening:
        opening = conn.execute("""
            INSERT INTO rolewatch_index.openings (identity_keys,title,employer,current_version,published_at)
            VALUES (%s,%s,%s,%s,%s) RETURNING id,current_version,identity_keys
        """, (keys, posting["title"], posting["company"], version, published)).fetchone()
    conn.execute("""INSERT INTO rolewatch_index.posting_presence (source_id,posting_key,opening_id,version)
                    VALUES (%s,%s,%s,%s) ON CONFLICT (source_id,posting_key) DO UPDATE
                    SET opening_id=EXCLUDED.opening_id,present=true,last_seen=now(),version=EXCLUDED.version""",
                 (source_id, posting["key"], opening["id"], version))
    new_version = conn.execute("""INSERT INTO rolewatch_index.posting_versions (opening_id,version,posting,source_id)
                                  VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                               (opening["id"], version, Jsonb(posting), source_id)).rowcount > 0
    if not new_opening:
        conn.execute("""UPDATE rolewatch_index.openings SET
                            identity_keys=ARRAY(SELECT DISTINCT unnest(identity_keys || %(keys)s::text[]) ORDER BY 1),
                            published_at=COALESCE(published_at,%(published)s)
                        WHERE id=%(id)s AND (NOT identity_keys @> %(keys)s::text[]
                            OR (published_at IS NULL AND %(published)s::timestamptz IS NOT NULL))""",
                     {"keys": keys, "published": published, "id": opening["id"]})
    # A posting whose keys reach several openings shows they are one opening.
    for duplicate in matches[1:]:
        merge_openings(conn, duplicate["id"], opening["id"], "identity_key",
                       {"keys": sorted(set(duplicate["identity_keys"]) & set(keys))})
    return opening["id"], new_opening, new_version and not new_opening


def _mark_present(conn, source_id, opening_ids):
    conn.execute("""INSERT INTO rolewatch_index.opening_sources (opening_id,source_id)
                    SELECT unnest(%s::bigint[]),%s
                    ON CONFLICT (opening_id,source_id) DO UPDATE SET last_seen=now(),present=true""",
                 (opening_ids, source_id))
    _refresh_openings(conn, opening_ids)


def close_absent(conn, source_id, present_ids, posting_keys):
    """Close openings a complete read no longer lists. Returns the count, or None when held for review."""
    linked = conn.execute("""SELECT os.opening_id FROM rolewatch_index.opening_sources os
                             JOIN rolewatch_index.openings o ON o.id=os.opening_id AND o.state='open'
                             WHERE os.source_id=%s AND os.present""", (source_id,)).fetchall()
    absent = [row["opening_id"] for row in linked if row["opening_id"] not in present_ids]
    if absent and len(absent) > MAX_CLOSURE_SHARE * len(linked):
        conn.execute("UPDATE rolewatch_index.sources SET state='paused',updated_at=now() WHERE id=%s", (source_id,))
        return None
    conn.execute("""UPDATE rolewatch_index.opening_sources SET present=false
                    WHERE source_id=%s AND opening_id=ANY(%s)""", (source_id, absent))
    conn.execute("""UPDATE rolewatch_index.posting_presence SET present=false
                    WHERE source_id=%s AND present AND NOT (posting_key=ANY(%s))""", (source_id, posting_keys))
    return _refresh_openings(conn, absent)


def record_source_read(run, source, postings, *, complete, error=None, duration_ms=None):
    """Save one source read of a crawl and its step in one transaction."""
    with db(control=True) as conn:
        new_openings, new_versions = 0, 0
        for posting in postings:
            _, opened, versioned = upsert_posting(conn, source["id"], posting)
            new_openings += opened
            new_versions += versioned
        keys = [posting["key"] for posting in postings]
        # A later posting in the read can move an earlier posting to a different opening.
        present = {row["opening_id"] for row in conn.execute("""
            SELECT DISTINCT opening_id FROM rolewatch_index.posting_presence
            WHERE source_id=%s AND posting_key=ANY(%s)""", (source["id"], keys))}
        # Close before linking this read's new openings, so they cannot dilute the closure share.
        closed = close_absent(conn, source["id"], present, keys) if complete else 0
        _mark_present(conn, source["id"], sorted(present))
        if complete:
            conn.execute("""UPDATE rolewatch_index.sources SET consecutive_failures=0,last_complete_read=now(),
                                last_yield=%s,updated_at=now() WHERE id=%s""", (len(present), source["id"]))
        else:
            conn.execute("""UPDATE rolewatch_index.sources SET consecutive_failures=consecutive_failures+1,
                                state=CASE WHEN consecutive_failures+1>=%s THEN 'paused' ELSE state END,
                                updated_at=now() WHERE id=%s""", (SOURCE_FAILURE_LIMIT, source["id"]))
        step = {"state": "complete" if complete else "partial" if present else "error", "seen": len(present),
                "new_openings": new_openings, "new_versions": new_versions, "closed": closed or 0}
        # Lock the run only to commit, so the worker keeps renewing its lease during a long write.
        check_crawl_claim(conn, run, lock=True)
        conn.execute("""INSERT INTO rolewatch_index.crawl_steps
                            (run_id,source_id,state,seen,new_openings,new_versions,closed,error,duration_ms)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                     (run["id"], source["id"], step["state"], step["seen"], new_openings, new_versions,
                      step["closed"], error, duration_ms))
    return {**step, "held_for_review": closed is None}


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


def merge_openings(conn, opening_id, into_id, method, evidence):
    """Move a newer opening's postings, sources, and identity keys to an older opening. Returns whether it merged."""
    rows = conn.execute("""SELECT id,state,identity_keys FROM rolewatch_index.openings WHERE id IN (%s,%s)
                           ORDER BY id FOR UPDATE""", (opening_id, into_id)).fetchall()
    if len(rows) != 2 or opening_id <= into_id or any(row["state"] == "merged" for row in rows):
        return False
    into, opening = rows
    posting_keys = [row["posting_key"] for row in conn.execute("""SELECT DISTINCT posting_key
        FROM rolewatch_index.posting_presence WHERE opening_id=%s ORDER BY 1""", (opening_id,))]
    # A repost can carry a version the older opening already holds.
    conn.execute("""
        DELETE FROM rolewatch_index.posting_versions n USING rolewatch_index.posting_presence p
        WHERE (p.opening_id,p.source_id,p.posting_key)=(n.opening_id,n.source_id,n.posting->>'key')
          AND n.opening_id=%s AND EXISTS (
              SELECT FROM rolewatch_index.posting_versions o WHERE o.opening_id=%s AND o.version=n.version)
    """, (opening_id, into_id))
    conn.execute("""
        UPDATE rolewatch_index.posting_versions v SET opening_id=%s
        FROM rolewatch_index.posting_presence p
        WHERE (p.opening_id,p.source_id,p.posting_key)=(v.opening_id,v.source_id,v.posting->>'key')
          AND v.opening_id=%s
    """, (into_id, opening_id))
    conn.execute("UPDATE rolewatch_index.posting_presence SET opening_id=%s WHERE opening_id=%s", (into_id, opening_id))
    conn.execute("""INSERT INTO rolewatch_index.opening_sources (opening_id,source_id,last_seen,present)
                    SELECT %s,source_id,last_seen,present FROM rolewatch_index.opening_sources WHERE opening_id=%s
                    ON CONFLICT (opening_id,source_id) DO UPDATE SET
                        last_seen=GREATEST(opening_sources.last_seen,EXCLUDED.last_seen),
                        present=opening_sources.present OR EXCLUDED.present""", (into_id, opening_id))
    conn.execute("DELETE FROM rolewatch_index.opening_sources WHERE opening_id=%s", (opening_id,))
    conn.execute("""UPDATE rolewatch_index.openings o SET
                        identity_keys=ARRAY(SELECT DISTINCT unnest(o.identity_keys || n.identity_keys) ORDER BY 1),
                        last_seen=GREATEST(o.last_seen,n.last_seen),
                        published_at=LEAST(o.published_at,n.published_at)
                    FROM rolewatch_index.openings n WHERE o.id=%s AND n.id=%s""", (into_id, opening_id))
    conn.execute("""UPDATE rolewatch_index.openings SET state='merged',merged_into=%s,
                        dedup_checked_at=COALESCE(dedup_checked_at,now()) WHERE id=%s""", (into_id, opening_id))
    _refresh_openings(conn, [into_id])
    conn.execute("""INSERT INTO rolewatch_index.opening_merges
                        (opening_id,into_id,method,evidence,keys_added,posting_keys)
                    VALUES (%s,%s,%s,%s,%s,%s)""",
                 (opening_id, into_id, method, Jsonb(evidence),
                  sorted(set(opening["identity_keys"]) - set(into["identity_keys"])), posting_keys))
    return True


def _refresh_openings(conn, opening_ids):
    """Show the latest live posting, or retain the last observation for a closed opening."""
    if not opening_ids:
        return 0
    rows = conn.execute("""
        WITH latest AS (
            SELECT DISTINCT ON (p.opening_id) p.opening_id,p.version,p.present,v.posting,
                   max(p.last_seen) OVER (PARTITION BY p.opening_id) AS last_seen
            FROM rolewatch_index.posting_presence p
            JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
            WHERE p.opening_id=ANY(%s)
            ORDER BY p.opening_id,p.present DESC,p.last_seen DESC,p.version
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
    """, (opening_ids, opening_ids)).fetchall()
    return sum(row["state"] == "closed" for row in rows)


def unmerge_opening(conn, opening_id):
    """Reverse an opening's merge: return its postings, sources, and identity keys. Returns whether one was reversed."""
    merge = conn.execute("""SELECT * FROM rolewatch_index.opening_merges WHERE opening_id=%s AND reversed_at IS NULL
                            FOR UPDATE""", (opening_id,)).fetchone()
    if merge is None:
        return False
    into_id = merge["into_id"]
    into = conn.execute("""SELECT state FROM rolewatch_index.openings WHERE id IN (%s,%s) ORDER BY id FOR UPDATE""",
                        (into_id, opening_id)).fetchall()[0]
    if into["state"] == "merged":
        # Its postings now sit one merge further on, so that merge is reversed first.
        raise ValueError(f"Reverse the merge of opening {into_id} first.")
    # Versions the older opening saved from these postings after the merge go back with them.
    moved = conn.execute("""
        UPDATE rolewatch_index.posting_versions v SET opening_id=%s
        FROM rolewatch_index.posting_presence p
        WHERE (p.opening_id,p.source_id,p.posting_key)=(v.opening_id,v.source_id,v.posting->>'key')
          AND v.opening_id=%s AND p.posting_key=ANY(%s) RETURNING v.posting
    """, (opening_id, into_id, merge["posting_keys"])).fetchall()
    conn.execute("""UPDATE rolewatch_index.posting_presence SET opening_id=%s
                    WHERE opening_id=%s AND posting_key=ANY(%s)""", (opening_id, into_id, merge["posting_keys"]))
    # Rebuild both links from the latest source observations for their own posting keys.
    conn.execute("DELETE FROM rolewatch_index.opening_sources WHERE opening_id=ANY(%s)",
                 ([opening_id, into_id],))
    conn.execute("""INSERT INTO rolewatch_index.opening_sources (opening_id,source_id,last_seen,present)
                    SELECT opening_id,source_id,max(last_seen),bool_or(present)
                    FROM rolewatch_index.posting_presence
                    WHERE opening_id=ANY(%s) GROUP BY opening_id,source_id""", ([opening_id, into_id],))
    returned = {key for row in moved for key in _posting_keys(row["posting"])}
    kept = {key for row in conn.execute("SELECT posting FROM rolewatch_index.posting_versions WHERE opening_id=%s",
                                        (into_id,)) for key in _posting_keys(row["posting"])}
    conn.execute("""UPDATE rolewatch_index.openings SET identity_keys=ARRAY(
                        SELECT unnest(identity_keys) EXCEPT SELECT unnest(%s::text[]) ORDER BY 1) WHERE id=%s""",
                 (sorted((set(merge["keys_added"]) | returned) - kept), into_id))
    conn.execute("""UPDATE rolewatch_index.openings SET merged_into=NULL,
                        identity_keys=ARRAY(SELECT DISTINCT unnest(identity_keys || %s::text[]) ORDER BY 1)
                    WHERE id=%s""", (sorted(returned), opening_id))
    _refresh_openings(conn, [into_id, opening_id])
    conn.execute("UPDATE rolewatch_index.opening_merges SET reversed_at=now() WHERE id=%s", (merge["id"],))
    return True


def dedup_pending_employers(conn):
    """Employer keys with openings the dedup step has not compared yet."""
    return [row["employer"] for row in conn.execute(f"""
        SELECT DISTINCT {COMPANY_NAME_KEY_SQL.format('employer')} AS employer FROM rolewatch_index.openings
        WHERE dedup_checked_at IS NULL AND state<>'merged' ORDER BY 1""")]


def employer_openings(conn, employer, closed_within):
    """One employer's openings a new opening could repeat: open, recently closed, or not yet compared."""
    return conn.execute(f"""
        SELECT o.id,o.title,o.dedup_checked_at IS NULL AS pending,
               ARRAY(SELECT source_id FROM rolewatch_index.opening_sources
                     WHERE opening_id=o.id AND present ORDER BY 1) AS sources
        FROM rolewatch_index.openings o
        WHERE {COMPANY_NAME_KEY_SQL.format('o.employer')}=%s AND o.state<>'merged'
          AND cardinality(o.identity_keys)>0
          AND (o.state='open' OR o.closed_at>now()-%s OR o.dedup_checked_at IS NULL)
        ORDER BY o.id""", (employer, closed_within)).fetchall()


def current_postings(conn, opening_ids):
    return {row["opening_id"]: row["posting"] for row in conn.execute("""
        SELECT v.opening_id,v.posting FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_versions v ON v.opening_id=o.id AND v.version=o.current_version
        WHERE o.id=ANY(%s)""", (list(opening_ids),))}


def mark_dedup_checked(conn, opening_ids):
    conn.execute("UPDATE rolewatch_index.openings SET dedup_checked_at=now() WHERE id=ANY(%s)", (list(opening_ids),))
