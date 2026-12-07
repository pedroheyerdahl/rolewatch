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


def register_source(conn, kind, url, employer, origin):
    """Register a validated board once. A known URL keeps its first origin and state."""
    # Workday throttles production egress, and a crawl 429 pauses the slot workspace reads share. idx-2d resumes them.
    state = "paused" if kind == "workday" else "active"
    conn.execute("""INSERT INTO rolewatch_index.sources (kind,url,employer,origin,state) VALUES (%s,%s,%s,%s,%s)
                    ON CONFLICT (url) DO NOTHING""", (kind, validate_source(kind, url), employer, origin, state))


def register_workspace_board(conn, kind, url, employer):
    """Register a board a user watches, inside that workspace's transaction."""
    if is_jobgether_repost_board(url):
        return
    # The workspace role can only read the index. Both role changes end with the transaction.
    conn.execute("SET LOCAL ROLE NONE")
    register_source(conn, kind, url, employer, "workspace")
    conn.execute("SET LOCAL ROLE rolewatch_workspace")


def seed_from_workspaces():
    """Register every board any workspace watches or found, reading only board URLs."""
    with db(control=True) as conn:
        boards = conn.execute("""
            SELECT kind, url, name FROM sources
            UNION SELECT board->>'kind', board->>'url', board->>'name' FROM discovery_leads
            WHERE board->>'kind' IS NOT NULL AND board->>'url' IS NOT NULL
        """).fetchall()
        before = conn.execute("SELECT count(*) AS n FROM rolewatch_index.sources").fetchone()["n"]
        invalid = 0
        for board in boards:
            if is_jobgether_repost_board(board["url"]):
                continue
            try:
                register_source(conn, board["kind"], board["url"], board["name"] or board["url"], "workspace")
            except ValueError:
                invalid += 1
        after = conn.execute("SELECT count(*) AS n FROM rolewatch_index.sources").fetchone()["n"]
        # Links to boards known only from job rows would need workspace job content to resolve.
        known = {digest(board["url"])[:20] for board in boards}
        unresolved = sum(row["source_id"] not in known for row in conn.execute("""
            SELECT DISTINCT source_id FROM job_sources js WHERE source_id NOT LIKE 'web:%'
              AND NOT EXISTS (SELECT FROM sources s WHERE s.workspace_id=js.workspace_id AND s.id=js.source_id)
        """))
    return {"boards": len(boards), "registered": after - before, "invalid": invalid, "unresolved_links": unresolved}


def due_slot(now):
    """Return the latest crawl slot at or before now."""
    slots = [datetime.combine(now.date() - timedelta(days=days), time.fromisoformat(slot), timezone.utc)
             for days in (0, 1) for slot in CRAWL_SLOTS]
    return max(slot for slot in slots if slot <= now)


def queue_crawl(conn, slot):
    conn.execute("INSERT INTO rolewatch_index.crawl_runs (slot) VALUES (%s) ON CONFLICT (slot) DO NOTHING", (slot,))


def claim_crawl(conn, worker_id):
    """Claim the oldest queued crawl, or resume one whose worker lost its lease."""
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
    conn.execute("""UPDATE rolewatch_index.crawl_runs SET lease_expires_at=clock_timestamp()+%s
                    WHERE state='running' AND worker_id=%s AND lease_expires_at>clock_timestamp()""",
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
    """Active sources this crawl has not finished, with the Workday requisitions already indexed."""
    return conn.execute("""
        SELECT s.id, s.kind, s.url, s.employer AS name, CASE WHEN s.kind='workday' THEN ARRAY(
            SELECT DISTINCT key FROM rolewatch_index.opening_sources os
            JOIN rolewatch_index.openings o ON o.id=os.opening_id AND o.state='open'
            CROSS JOIN unnest(o.identity_keys) key
            WHERE os.source_id=s.id AND os.present AND key LIKE 'ats:workday:%%') END AS known_keys
        FROM rolewatch_index.sources s
        WHERE s.state='active' AND NOT EXISTS (
            SELECT FROM rolewatch_index.crawl_steps c WHERE c.run_id=%s AND c.source_id=s.id)
        ORDER BY s.id
    """, (run_id,)).fetchall()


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
                            state='open',closed_at=NULL,last_seen=now(),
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


def close_absent(conn, source_id, present_ids):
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
    # Another source can still list the same opening.
    return conn.execute("""UPDATE rolewatch_index.openings o SET state='closed',closed_at=now()
                           WHERE id=ANY(%s) AND NOT EXISTS (SELECT FROM rolewatch_index.opening_sources os
                                                            WHERE os.opening_id=o.id AND os.present)""",
                        (absent,)).rowcount


def record_source_read(run, source, postings, *, complete, listed_keys=(), error=None, duration_ms=None):
    """Save one source read of a crawl and its step in one transaction."""
    with db(control=True) as conn:
        check_crawl_claim(conn, run, lock=True)
        present, new_openings, new_versions = set(), 0, 0
        for posting in postings:
            opening_id, opened, versioned = upsert_posting(conn, source["id"], posting)
            present.add(opening_id)
            new_openings += opened
            new_versions += versioned
        if listed_keys:
            # Requisitions listed again whose details were not refetched.
            present.update(row["id"] for row in conn.execute(
                "SELECT id FROM rolewatch_index.openings WHERE identity_keys && %s", (list(listed_keys),)))
        _mark_present(conn, source["id"], sorted(present))
        closed = close_absent(conn, source["id"], present) if complete else 0
        if complete:
            conn.execute("""UPDATE rolewatch_index.sources SET consecutive_failures=0,last_complete_read=now(),
                                last_yield=%s,updated_at=now() WHERE id=%s""", (len(present), source["id"]))
        else:
            conn.execute("""UPDATE rolewatch_index.sources SET consecutive_failures=consecutive_failures+1,
                                state=CASE WHEN consecutive_failures+1>=%s THEN 'paused' ELSE state END,
                                updated_at=now() WHERE id=%s""", (SOURCE_FAILURE_LIMIT, source["id"]))
        step = {"state": "complete" if complete else "partial" if present else "error", "seen": len(present),
                "new_openings": new_openings, "new_versions": new_versions, "closed": closed or 0}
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
