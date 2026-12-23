"""The shared index's sources: registering boards, the harvest, and each crawl from claim to report."""
import os
from concurrent.futures import CancelledError
from datetime import datetime, time, timedelta, UTC

from psycopg.types.json import Jsonb

from .boards import CASE_INSENSITIVE_KINDS, FEEDS, board_identity, board_name, validate_source
from .boards.common import host_of
from .config import workday_feed_enabled
from .store import check_worker_stopping, owner_gone

# A host listing this many active sources is a shared ATS API, such as Greenhouse's, which serves every tenant.
PLATFORM_HOST_SOURCES = 20
SOURCE_FAILURE_LIMIT = 5
# A source paused for repeated failures is read again a day after it paused, so a reader fixed since resumes, then
# every week, so a board that recovered resumes. One still broken pauses again at once.
PAUSED_FIRST_RETRY = timedelta(days=1)
PAUSED_RETRY = timedelta(days=7)
CRAWL_SLOTS = ("05:00", "17:00")
# Each slot queues a run per scope. Boards run to their end, so the index settles and is scored every slot. Sites that
# read every posting's page, often minutes to half an hour each, roll in a run of their own that hands over to the next
# slot's, and so does Workday, which paces its reads per egress IP.
CRAWL_SCOPES = ("boards", "slow", "workday")


def crawl_scopes():
    """The scopes this worker crawls: all of them, or the comma-separated ROLEWATCH_CRAWL_SCOPES (to pause one)."""
    scopes = tuple(scope.strip() for scope in os.getenv("ROLEWATCH_CRAWL_SCOPES", ",".join(CRAWL_SCOPES)).split(",")
                   if scope.strip())
    if not set(scopes) <= set(CRAWL_SCOPES):
        raise RuntimeError(f"ROLEWATCH_CRAWL_SCOPES must list scopes from {', '.join(CRAWL_SCOPES)}")
    return scopes
SLOW_KINDS = ("icims", "oracle", "taleo", "jsonld", "teamtailor", "breezy")
# A harvest whose process stopped this long ago is taken over by the next worker.
HARVEST_STALE_AFTER = timedelta(hours=1)
# A rejected board or site is not read again for this long, whichever crawl or search names it. A JobPosting site found
# to have no job sitemap is not validated again for longer.
BOARD_REJECTION_DAYS = timedelta(days=30)
SITE_REJECTION_DAYS = timedelta(days=180)
# A daily dataset file covers a site it read for this long, so scheduled Workday runs read only the sites it left out.
# A file is imported up to a day after its snapshot, so two days would hand every covered site back to our reads
# whenever one import ran late. The feed's own watchdog reports a late file at 48 hours.
FEED_COVERS = timedelta(days=3)


def feed_covers():
    """How long the daily file covers a site it read: FEED_COVERS while the file is imported, and none once it is
    turned off, so turning it off hands every site back to our reads at once."""
    return FEED_COVERS if workday_feed_enabled() else timedelta(0)


def register_source(conn, kind, url, employer, origin, *, aggregator=False):
    """Register a validated board once. A known board keeps its first URL, origin and state, so a board whose provider
    ignores case is one source however a link spells it. Returns the new source's ID, if inserted.

    An aggregator's postings are saved as leads, never as openings."""
    url = validate_source(kind, url)
    # Sources are unique by URL, and by lower-case URL where the provider ignores case (sources_board_key).
    row = conn.execute("""INSERT INTO rolewatch_index.sources (kind,url,employer,origin,aggregator)
                          VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
                       (kind, url, employer, origin, aggregator)).fetchone()
    return row["id"] if row else None


def register_feeds(conn):
    """Register every public employment-service feed. A feed paused by kind stays paused."""
    for kind, (url, publisher) in FEEDS.items():
        register_source(conn, kind, url, publisher, "feed")


def register_board(conn, kind, url, link):
    """The ID of the index source of a board a workspace gave, registered now if the index lacks it."""
    # The workspace role can only read the index. Both role changes end with the transaction.
    conn.execute("SET LOCAL ROLE NONE")
    register_source(conn, kind, url, board_name(kind, url, link), "workspace")
    conn.execute("SET LOCAL ROLE rolewatch_workspace")
    return conn.execute("""SELECT id FROM rolewatch_index.sources
                           WHERE kind=%s AND (url=%s OR kind=ANY(%s) AND lower(url)=lower(%s))
                           ORDER BY state='retired',id LIMIT 1""",
                        (kind, url, list(CASE_INSENSITIVE_KINDS), url)).fetchone()["id"]


def claim_harvest(conn, crawl):
    """Start a crawl's harvest until one completes. Retry a failed one, or take over one whose process stopped."""
    return conn.execute("""INSERT INTO rolewatch_index.harvests (crawl) VALUES (%s)
                           ON CONFLICT (crawl) DO UPDATE SET state='running',heartbeat_at=now(),finished_at=NULL
                           WHERE harvests.state='failed'
                              OR (harvests.state='running' AND harvests.heartbeat_at<now()-%s)
                           RETURNING crawl""", (crawl, HARVEST_STALE_AFTER)).fetchone() is not None


def harvest_skips(conn, crawl):
    """Registered boards by board_identity, the URLs a recent crawl rejected, and the outcome of each URL this crawl's
    unfinished run already decided."""
    known = {board_identity(row["kind"], row["url"]) for row in conn.execute("SELECT kind,url FROM rolewatch_index.sources")}
    rejected = {row["url"] for row in conn.execute(
        """SELECT url FROM rolewatch_index.harvest_rejections
           WHERE rejected_at>now()-CASE WHEN kind='jsonld' THEN %s ELSE %s END""",
        (SITE_REJECTION_DAYS, BOARD_REJECTION_DAYS))}
    decided = {row["url"]: row["outcome"] for row in conn.execute(
        "SELECT url,outcome FROM rolewatch_index.harvest_reads WHERE crawl=%s", (crawl,))}
    return known, rejected, decided


def site_publishers(conn):
    """Whether each registered JobPosting site is an aggregator, by host without www."""
    sites = {}
    for row in conn.execute("SELECT url,aggregator FROM rolewatch_index.sources WHERE kind='jsonld'"):
        host = host_of(row["url"])
        sites[host] = sites.get(host, False) or row["aggregator"]
    return sites


def renew_harvest(conn, crawl):
    conn.execute("UPDATE rolewatch_index.harvests SET heartbeat_at=now() WHERE crawl=%s", (crawl,))


def record_harvested_board(conn, crawl, board, outcome, origin):
    """Return newly registered source IDs, or record a permanent rejection."""
    renew_harvest(conn, crawl)
    conn.execute("""INSERT INTO rolewatch_index.harvest_reads (crawl,url,outcome) VALUES (%s,%s,%s)
                    ON CONFLICT (crawl,url) DO UPDATE SET outcome=EXCLUDED.outcome""", (crawl, board["url"], outcome))
    if outcome == "validated":
        # A site's validation finds its sources. A board is its own source.
        ids = [register_source(conn, source["kind"], source["url"], source["name"], origin,
                               aggregator=source.get("aggregator", False))
               for source in board.get("sources", [board])]
        source_ids = [source_id for source_id in ids if source_id is not None]
        if source_ids and (search_id := board.get("discovery_search_id")) is not None:
            conn.execute("""UPDATE rolewatch_index.discovery_searches
                            SET source_ids=source_ids || %s::bigint[], new_sources=new_sources+%s WHERE id=%s""",
                         (source_ids, len(source_ids), search_id))
        return source_ids
    if outcome not in {"failed", "unverified_lead"}:
        conn.execute("""INSERT INTO rolewatch_index.harvest_rejections (url,kind,reason,crawl) VALUES (%s,%s,%s,%s)
                        ON CONFLICT (url) DO UPDATE SET kind=EXCLUDED.kind,reason=EXCLUDED.reason,
                            crawl=EXCLUDED.crawl,rejected_at=now()""",
                     (board["url"], board["kind"], outcome, crawl))
    return []


def finish_harvest(conn, crawl, report):
    if report is not None:  # A failed run is claimed again and resumes from its decided reads.
        conn.execute("DELETE FROM rolewatch_index.harvest_reads WHERE crawl=%s", (crawl,))
    conn.execute("""UPDATE rolewatch_index.harvests SET state=%s,finished_at=now(),report=%s WHERE crawl=%s""",
                 ("failed" if report is None else "complete", None if report is None else Jsonb(report), crawl))


def harvest_complete(conn, crawl):
    return conn.execute("SELECT 1 FROM rolewatch_index.harvests WHERE crawl=%s AND state='complete'", (crawl,)).fetchone() is not None


def due_slot(now):
    """Return the latest crawl slot at or before now."""
    slots = [datetime.combine(now.date() - timedelta(days=days), time.fromisoformat(slot), UTC)
             for days in (0, 1) for slot in CRAWL_SLOTS]
    return max(slot for slot in slots if slot <= now)


def queue_crawl(conn, slot, scope):
    conn.execute("""INSERT INTO rolewatch_index.crawl_runs (slot,scope) VALUES (%s,%s)
                    ON CONFLICT (slot,scope) DO NOTHING""", (slot, scope))


def claim_crawl(conn, worker_id, scope):
    """Claim scheduled coverage, or resume a crawl whose owner process is gone."""
    return conn.execute(f"""
        WITH candidate AS (
            SELECT q.id FROM rolewatch_index.crawl_runs q
            WHERE q.scope=%(scope)s AND (q.state='queued' OR (q.state='running' AND {owner_gone("q.worker_id")}))
              AND NOT EXISTS (SELECT FROM rolewatch_index.crawl_runs a WHERE a.state='running' AND a.scope=q.scope
                              AND (a.source_ids IS NULL)=(q.source_ids IS NULL) AND NOT {owner_gone("a.worker_id")})
            ORDER BY (q.source_ids IS NOT NULL),q.slot LIMIT 1 FOR UPDATE SKIP LOCKED
        )
        UPDATE rolewatch_index.crawl_runs r SET state='running',started_at=COALESCE(r.started_at,now()),
            worker_id=%(worker)s,claim_id=gen_random_uuid()
        FROM candidate WHERE r.id=candidate.id
        RETURNING r.*
    """, {"scope": scope, "worker": worker_id}).fetchone()


def check_crawl_claim(conn, run, *, lock=False):
    """Cancel unless this process still holds the run. With lock, hold its row until the transaction commits."""
    check_worker_stopping()
    held = conn.execute("SELECT 1 FROM rolewatch_index.crawl_runs WHERE id=%s AND state='running' AND claim_id=%s"
                        + (" FOR UPDATE" if lock else ""), (run["id"], run["claim_id"])).fetchone()
    if not held:
        raise CancelledError


def finish_crawl(conn, run, state, summary=None):
    check_crawl_claim(conn, run, lock=True)
    conn.execute("""UPDATE rolewatch_index.crawl_runs
                    SET state=%s,finished_at=now(),claim_id=NULL,summary=%s
                    WHERE id=%s""", (state, None if summary is None else Jsonb(summary), run["id"]))


# The crawl whose end settles the index's coverage: every source of the boards scope, read to completion.
FULL_BOARDS_CRAWL = "source_ids IS NULL AND scope='boards' AND state='complete'"


def latest_crawl(conn):
    """The latest complete full crawl, the index's last refresh, or None. It carries how many
    openings were open once the facts pass settled it, None before, and how many sources it read."""
    return conn.execute(f"""SELECT id, finished_at, summary ? 'description_facts' AS reported,
                                  (summary#>>'{{description_facts,open}}')::int AS open_openings,
                                  (summary->>'sources')::int AS sources
                           FROM rolewatch_index.crawl_runs
                           WHERE {FULL_BOARDS_CRAWL}
                           ORDER BY finished_at DESC LIMIT 1""").fetchone()


def record_crawl_facts(conn, run_id):
    """Mark that a facts pass finished after this crawl, with how many openings were open."""
    conn.execute("""UPDATE rolewatch_index.crawl_runs
                    SET summary=summary || jsonb_build_object('description_facts',jsonb_build_object(
                        'open',(SELECT count(*) FROM rolewatch_index.open_postings)))
                    WHERE id=%s""", (run_id,))


def crawl_sources(conn, run):
    """The run's active sources it has not finished, and the ones paused for repeated failures whose retry is due,
    the least recently read in full first. A scheduled run reads its
    scope's kinds: Workday, the slow sites or every other board. A scheduled Workday run leaves out the sites the daily
    dataset covers, as our Workday capacity is a small share of what reading them all would take. A source is on a
    platform host when that host lists at least PLATFORM_HOST_SOURCES active sources, so a subset run paces its reads
    as a full crawl would."""
    return conn.execute("""
        WITH active AS (
            SELECT i.*, count(*) OVER (PARTITION BY substring(i.url FROM '^https://([^/?#:]+)')) AS host_sources
            FROM rolewatch_index.sources i
            WHERE i.state='active' OR (i.state='paused' AND i.consecutive_failures>=%(failures)s
                                       AND i.updated_at<now()-CASE WHEN i.consecutive_failures=%(failures)s
                                                                  THEN %(first)s ELSE %(retry)s END)
        )
        SELECT i.id, i.kind, i.url, i.employer AS name, i.aggregator, i.last_complete_read,
               i.host_sources>=%(platform)s AS platform,
               CASE WHEN i.kind='ashby' THEN EXISTS (
                   SELECT FROM rolewatch_index.discovery_exact_postings e WHERE e.source_id=i.id
               ) ELSE false END AS discovery_exact
        FROM active i
        WHERE CASE WHEN %(ids)s::bigint[] IS NULL
                   THEN CASE WHEN i.kind='workday' THEN 'workday' WHEN i.kind=ANY(%(slow)s) THEN 'slow' ELSE 'boards'
                        END=%(scope)s AND (i.pending_closure IS NOT NULL
                                          OR NOT coalesce(i.feed_read_at>now()-%(covered)s,false))
                   ELSE i.id=ANY(%(ids)s) END
          AND NOT EXISTS (SELECT FROM rolewatch_index.crawl_steps c WHERE c.run_id=%(run)s AND c.source_id=i.id)
        ORDER BY i.last_complete_read NULLS FIRST, i.id
    """, {"platform": PLATFORM_HOST_SOURCES, "ids": run["source_ids"],
          "failures": SOURCE_FAILURE_LIMIT, "first": PAUSED_FIRST_RETRY, "retry": PAUSED_RETRY,
          "scope": run["scope"], "slow": list(SLOW_KINDS), "run": run["id"],
          "covered": feed_covers()}).fetchall()


def start_crawl(conn, worker_id, *, kinds=(), hosts=(), source_ids=(), limit=None):
    """Claim a new run for the active sources matching every given filter, or None when none matches.

    It runs beside a scheduled crawl rather than waiting for it."""
    return conn.execute("""
        WITH chosen AS (
            SELECT id FROM rolewatch_index.sources i
            WHERE i.state='active'
              AND (cardinality(%(kinds)s::text[])=0 OR kind=ANY(%(kinds)s))
              AND (cardinality(%(hosts)s::text[])=0 OR substring(url FROM '^https://([^/?#:]+)')=ANY(%(hosts)s))
              AND (cardinality(%(ids)s::bigint[])=0 OR id=ANY(%(ids)s))
            ORDER BY random() LIMIT %(limit)s
        )
        INSERT INTO rolewatch_index.crawl_runs (slot,state,started_at,worker_id,claim_id,source_ids)
        SELECT now(),'running',now(),%(worker)s,gen_random_uuid(),array_agg(id ORDER BY id)
        FROM chosen HAVING count(*)>0
        RETURNING *
    """, {"kinds": list(kinds), "hosts": list(hosts), "ids": list(source_ids), "limit": limit, "worker": worker_id}).fetchone()


def crawl_report(conn, run_id):
    """Where a run's time went, by source kind. A read's time includes its waits for request slots."""
    return conn.execute("""
        SELECT s.kind, count(*) AS sources, count(*) FILTER (WHERE c.state<>'complete') AS failed,
               sum(c.seen) AS postings, sum(c.new_openings) AS new,
               round(sum(c.duration_ms)/1000.0,1) AS read_s, round(max(c.duration_ms)/1000.0,1) AS slowest_read_s,
               round(sum(c.write_ms)/1000.0,1) AS write_s
        FROM rolewatch_index.crawl_steps c JOIN rolewatch_index.sources s ON s.id=c.source_id
        WHERE c.run_id=%s GROUP BY s.kind ORDER BY sum(c.duration_ms) DESC
    """, (run_id,)).fetchall()


def index_summary(conn):
    return conn.execute("""
        SELECT (SELECT count(*) FROM rolewatch_index.sources WHERE state='active') AS active_sources,
               (SELECT count(*) FROM rolewatch_index.sources WHERE state='paused') AS paused_sources,
               (SELECT count(*) FROM rolewatch_index.openings WHERE state='open') AS open_openings,
               (SELECT COALESCE(sum(s.new_openings),0) FROM rolewatch_index.crawl_steps s
                WHERE s.run_id IN (SELECT DISTINCT ON (scope) id FROM rolewatch_index.crawl_runs
                                   WHERE state='complete' AND source_ids IS NULL ORDER BY scope, slot DESC))::int
               AS new_on_last_crawl
    """).fetchone()
