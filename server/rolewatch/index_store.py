"""The shared job index in schema rolewatch_index: its crawls, openings and versions, and the queries over them."""
import os
from base64 import b64decode
from collections import Counter, defaultdict
from concurrent.futures import CancelledError
from contextlib import contextmanager
from datetime import datetime, time, timedelta, UTC
from time import monotonic
from typing import NamedTuple
from uuid import UUID, uuid4
from urllib.parse import urlsplit

from psycopg.errors import DeadlockDetected
from psycopg.types.json import Jsonb

from .boards import (FEEDS, ats_identity_key, ats_lead, board_identity, board_name,
                     is_jobgether_repost_board, posting_key,
                     validate_source, with_greenhouse_pay, workday)
from .boards.common import host_of, public_url
from .config import workday_feed_enabled
from . import content_hash, description_facts, employer_names, index_text, index_version
from .index_text import MAX_DESCRIPTION_CHARS
from .employer_names import employer_key
from .posting_facts import PostingFacts
from .queues import CANONICAL_JOB, DECIDED, SAME_BOARD, SAME_NATIVE_KEY
from .screening_runs import LEASE_DURATION
from .store import (APPLICATION_STAGES, WORKDAY_PAGE, add_source,
                    check_worker_stopping, db, identity_keys, request_workday_pages)
from .telemetry import event

# A host listing this many active sources is a shared ATS API, such as Greenhouse's, which serves every tenant.
PLATFORM_HOST_SOURCES = 20
# A read that would close more than this share of a source's open openings closes none.
MAX_CLOSURE_SHARE = 0.5
FEED_MISSES_TO_CLOSE = 3  # Daily dataset files in a row that leave a posting out close it (Pedro, 2026-12-11).
EXTRACTOR_QUEUE_BATCH = 30
EXTRACTOR_SAMPLE_URLS = 5
EXTRACTOR_RETRY = timedelta(hours=12)
SOURCE_FAILURE_LIMIT = 5
# A source paused for repeated failures is read again a day after it paused, so a reader fixed since resumes, then
# every week, so a board that recovered resumes. One still broken pauses again at once.
PAUSED_FIRST_RETRY = timedelta(days=1)
PAUSED_RETRY = timedelta(days=7)
DEADLOCK_ATTEMPTS = 3
SLOW_CRAWL_WRITE_MS = 5_000
# Older openings of one employer and role that dedup compares a new opening with, the closest places first.
DEDUP_PAIRS_PER_OPENING = 20
DEDUP_RECENT_OPENINGS = 200
NEW_OPENING_LOCK = 111923  # Seeds the advisory lock ids of the identity keys a new opening claims.
BOARD_FACTS_REFRESH_LOCK = 111943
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
LISTED_LEAD_WINDOW = timedelta(days=7)
# Leads unseen this long are deleted. Source discovery reads the current ones.
LEAD_RETENTION = timedelta(days=30)
# A daily dataset file covers a site it read for this long, so scheduled Workday runs read only the sites it left out.
# A file is imported up to a day after its snapshot, so two days would hand every covered site back to our reads
# whenever one import ran late. The feed's own watchdog reports a late file at 48 hours.
FEED_COVERS = timedelta(days=3)


def feed_covers():
    """How long the daily file covers a site it read: FEED_COVERS while the file is imported, and none once it is
    turned off, so turning it off hands every site back to our reads at once."""
    return FEED_COVERS if workday_feed_enabled() else timedelta(0)
# A listed page without a posting is checked again on its refresh turn. One unchecked this long is no longer listed.
PAGE_WITHOUT_POSTING_RETENTION = timedelta(days=30)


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


def watch_board(conn, name, kind, url, link):
    """Save the private watch and register its public board in the same transaction."""
    add_source(conn, name, kind, url)
    # The workspace role can only read the index. Both role changes end with the transaction.
    conn.execute("SET LOCAL ROLE NONE")
    register_source(conn, kind, url, board_name(kind, url, link), "workspace")
    conn.execute("SET LOCAL ROLE rolewatch_workspace")


def claim_harvest(conn, crawl):
    """Start a crawl's harvest until one completes. Retry a failed one, or take over one whose process stopped."""
    return conn.execute("""INSERT INTO rolewatch_index.harvests (crawl) VALUES (%s)
                           ON CONFLICT (crawl) DO UPDATE SET state='running',heartbeat_at=now(),finished_at=NULL
                           WHERE harvests.state='failed'
                              OR (harvests.state='running' AND harvests.heartbeat_at<now()-%s)
                           RETURNING crawl""", (crawl, HARVEST_STALE_AFTER)).fetchone() is not None


def harvest_skips(conn, crawl):
    """Registered boards by board_identity, and the URLs this crawl or a recent one rejected."""
    known = {board_identity(row["kind"], row["url"]) for row in conn.execute("SELECT kind,url FROM rolewatch_index.sources")}
    rejected = {row["url"] for row in conn.execute(
        """SELECT url FROM rolewatch_index.harvest_rejections
           WHERE crawl=%s OR rejected_at>now()-CASE WHEN kind='jsonld' THEN %s ELSE %s END""",
        (crawl, SITE_REJECTION_DAYS, BOARD_REJECTION_DAYS))}
    return known, rejected


def renew_harvest(conn, crawl):
    conn.execute("UPDATE rolewatch_index.harvests SET heartbeat_at=now() WHERE crawl=%s", (crawl,))


def record_harvested_board(conn, crawl, board, outcome, origin):
    """Return newly registered source IDs, or record a permanent rejection."""
    renew_harvest(conn, crawl)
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
    conn.execute("""UPDATE rolewatch_index.harvests SET state=%s,finished_at=now(),report=%s WHERE crawl=%s""",
                 ("failed" if report is None else "complete", None if report is None else Jsonb(report), crawl))


def harvest_complete(conn, crawl):
    return conn.execute("SELECT 1 FROM rolewatch_index.harvests WHERE crawl=%s AND state='complete'", (crawl,)).fetchone() is not None


def due_slot(now):
    """Return the latest crawl slot at or before now."""
    slots = [datetime.combine(now.date() - timedelta(days=days), time.fromisoformat(slot), UTC)
             for days in (0, 1) for slot in CRAWL_SLOTS]
    return max(slot for slot in slots if slot <= now)


def next_slot(now):
    """Return the first crawl slot after now."""
    slots = (datetime.combine(now.date() + timedelta(days=days), time.fromisoformat(slot), UTC)
             for days in (0, 1) for slot in CRAWL_SLOTS)
    return min(slot for slot in slots if slot > now)


def queue_crawl(conn, slot, scope):
    conn.execute("""INSERT INTO rolewatch_index.crawl_runs (slot,scope) VALUES (%s,%s)
                    ON CONFLICT (slot,scope) DO NOTHING""", (slot, scope))


def claim_crawl(conn, worker_id, scope):
    """Claim scheduled coverage or resume a crawl whose worker lost its lease."""
    # Workers overlap during a deploy. Serialize claims so the running check sees every committed claim.
    conn.execute("SELECT pg_advisory_xact_lock(111922)")
    return conn.execute("""
        WITH candidate AS (
            SELECT q.id FROM rolewatch_index.crawl_runs q
            WHERE q.scope=%(scope)s AND (q.state='queued' OR (q.state='running' AND q.lease_expires_at<=clock_timestamp()))
              AND NOT EXISTS (SELECT FROM rolewatch_index.crawl_runs a WHERE a.state='running' AND a.scope=q.scope
                              AND (a.source_ids IS NULL)=(q.source_ids IS NULL) AND a.lease_expires_at>clock_timestamp())
            ORDER BY (q.source_ids IS NOT NULL),q.slot LIMIT 1 FOR UPDATE SKIP LOCKED
        )
        UPDATE rolewatch_index.crawl_runs r SET state='running',started_at=COALESCE(r.started_at,now()),
            worker_id=%(worker)s,claim_id=gen_random_uuid(),lease_expires_at=clock_timestamp()+%(lease)s
        FROM candidate WHERE r.id=candidate.id
        RETURNING r.*
    """, {"scope": scope, "worker": worker_id, "lease": LEASE_DURATION}).fetchone()


def renew_crawl_lease(conn, worker_id):
    # A source write locks the run row. Skip it rather than hold the workspace lease renewals waiting.
    conn.execute("""UPDATE rolewatch_index.crawl_runs SET lease_expires_at=clock_timestamp()+%s
                    WHERE id IN (SELECT id FROM rolewatch_index.crawl_runs
                                 WHERE state='running' AND worker_id=%s AND lease_expires_at>clock_timestamp()
                                 FOR UPDATE SKIP LOCKED)""",
                 (LEASE_DURATION, worker_id))


def check_crawl_claim(conn, run, *, lock=False):
    """Cancel unless this worker still holds the run. With lock, hold its row until the transaction commits and
    extend the lease, so a crawl's frequent writes, which hold the row as they commit, keep the lease renewed."""
    check_worker_stopping()
    if lock:
        held = conn.execute("""UPDATE rolewatch_index.crawl_runs SET lease_expires_at=clock_timestamp()+%s
                               WHERE id=%s AND state='running' AND claim_id=%s AND lease_expires_at>clock_timestamp()
                               RETURNING 1""", (LEASE_DURATION, run["id"], run["claim_id"])).fetchone()
    else:
        held = conn.execute("""SELECT 1 FROM rolewatch_index.crawl_runs WHERE id=%s AND state='running'
                               AND claim_id=%s AND lease_expires_at>clock_timestamp()""",
                            (run["id"], run["claim_id"])).fetchone()
    if not held:
        raise CancelledError


def finish_crawl(conn, run, state, summary=None):
    check_crawl_claim(conn, run, lock=True)
    conn.execute("""UPDATE rolewatch_index.crawl_runs
                    SET state=%s,finished_at=now(),claim_id=NULL,lease_expires_at=NULL,summary=%s
                    WHERE id=%s""", (state, None if summary is None else Jsonb(summary), run["id"]))


# The crawl whose end settles the index's coverage: every source of the boards scope, read to completion.
FULL_BOARDS_CRAWL = "source_ids IS NULL AND scope='boards' AND state='complete'"


def latest_crawl(conn):
    """The latest complete full crawl, the index's last refresh, or None. It carries the description coverage report
    and how many sources it read."""
    return conn.execute(f"""SELECT id, finished_at, summary ? 'description_facts' AS reported,
                                  (summary#>>'{{description_facts,open}}')::int AS open_openings,
                                  (summary->>'sources')::int AS sources
                           FROM rolewatch_index.crawl_runs
                           WHERE {FULL_BOARDS_CRAWL}
                           ORDER BY finished_at DESC LIMIT 1""").fetchone()


def record_crawl_facts(conn, run_id, report):
    conn.execute("""UPDATE rolewatch_index.crawl_runs
                    SET summary=summary || jsonb_build_object('description_facts',%s::jsonb)
                    WHERE id=%s""", (Jsonb(report), run_id))


def claim_description_facts(conn, claim_id):
    return conn.execute("""
        INSERT INTO rolewatch_index.description_facts_lease (claim_id,expires_at)
        VALUES (%s,clock_timestamp()+interval '5 minutes')
        ON CONFLICT (singleton) DO UPDATE SET claim_id=excluded.claim_id,expires_at=excluded.expires_at
        WHERE description_facts_lease.expires_at<=clock_timestamp()
        RETURNING true
    """, (claim_id,)).fetchone() is not None


def renew_description_facts(conn, claim_id):
    # A lapsed lease is still ours until another claim replaces it, and that replacement is what stops a stale poll.
    renewed = conn.execute("""UPDATE rolewatch_index.description_facts_lease
        SET expires_at=clock_timestamp()+interval '5 minutes'
        WHERE claim_id=%s""", (claim_id,)).rowcount
    if not renewed:
        raise CancelledError


def release_description_facts(conn, claim_id):
    conn.execute("DELETE FROM rolewatch_index.description_facts_lease WHERE claim_id=%s", (claim_id,))


def queue_extractors(conn, misses):
    """Queue long-tail candidates from the sites harvest rejected for having no job sitemap and the employers discovery recorded."""
    records = conn.execute("""
        SELECT evidence AS url,employer FROM rolewatch_index.discovery_employers
        ORDER BY retry_at DESC
    """).fetchall()
    rejected = {host_of(row["url"]) for row in conn.execute("""
        SELECT url FROM rolewatch_index.harvest_rejections
        WHERE kind='jsonld' AND reason='invalid' AND rejected_at>now()-%s
    """, (SITE_REJECTION_DAYS,))}
    known = conn.execute("""
        SELECT s.id,s.url,s.employer,x.sample_urls,x.generate_after<=now() AS generation_due
        FROM rolewatch_index.sources s LEFT JOIN rolewatch_index.extractors x
          ON x.source_id=s.id AND x.needs_generation AND s.state='active'
    """).fetchall()
    hosts = {host_of(row["url"]) for row in known}
    known_employers = {employer_key(row["employer"]) for row in known}
    pending = {(host_of(row["url"]), employer_key(row["employer"])): row
               for row in known if row["sample_urls"] is not None}
    evidence = {}
    for candidate in [*misses, *records]:
        detail, employer = public_url(candidate.get("url")), (candidate.get("employer") or "").strip()
        if not detail or not employer or ats_lead(detail):
            continue
        parts = urlsplit(detail)
        if parts.path == "/":
            continue
        host, key = group = host_of(detail), employer_key(employer)
        if group not in pending and (host not in rejected or host in hosts or key in known_employers):
            continue
        root_url = parts._replace(path="/", query="").geturl()
        _, _, urls = evidence.setdefault(group, (root_url, employer, {}))
        urls[detail] = None

    queued = 0
    for (host, key), (root_url, employer, urls) in evidence.items():
        if source := pending.get((host, key)):
            if not source["generation_due"]:
                continue
            saved = source["sample_urls"]
            candidates = list(urls)
            # Start after the previous batch so earlier misses cannot starve a later URL.
            start = candidates.index(saved[-1]) + 1 if saved and saved[-1] in urls else 0
            fresh = [url for url in candidates[start:] + candidates[:start] if url not in saved]
            samples = [*fresh, *saved][:EXTRACTOR_SAMPLE_URLS]
            if samples != saved:
                conn.execute("""
                    UPDATE rolewatch_index.extractors SET sample_urls=%s
                    WHERE source_id=%s AND needs_generation AND generate_after<=now()
                """, (samples, source["id"]))
            continue
        if queued == EXTRACTOR_QUEUE_BATCH or host in hosts or key in known_employers:
            continue
        row = conn.execute("""
            INSERT INTO rolewatch_index.sources (kind,url,employer,origin)
            VALUES ('extracted',%s,%s,'discovery') ON CONFLICT (url) DO NOTHING RETURNING id
        """, (root_url, employer)).fetchone()
        if row:
            conn.execute("INSERT INTO rolewatch_index.extractors (source_id,sample_urls) VALUES (%s,%s)",
                         (row["id"], list(urls)[:EXTRACTOR_SAMPLE_URLS]))
            hosts.add(host)
            known_employers.add(key)
            queued += 1
    return queued


def extractor_state(conn, source_id):
    return conn.execute("""
        SELECT x.sample_urls,x.spec,x.needs_generation,s.read_started_at
        FROM rolewatch_index.extractors x JOIN rolewatch_index.sources s ON s.id=x.source_id WHERE s.id=%s
    """, (source_id,)).fetchone()


def claim_extractor_generation(conn, source_id, revision):
    """Only one scheduled or subset crawl may pay to generate a given site's extractor at once."""
    return conn.execute("""
        UPDATE rolewatch_index.extractors SET generate_after=now()+%s
        WHERE source_id=%s AND needs_generation AND generate_after<=now() AND EXISTS (
            SELECT FROM rolewatch_index.sources s WHERE s.id=source_id AND s.state='active'
              AND s.read_started_at IS NOT DISTINCT FROM %s)
        RETURNING source_id
    """, (EXTRACTOR_RETRY, source_id, revision)).fetchone() is not None


def crawl_sources(conn, run, *, generate_extractors=False):
    """The run's active sources it has not finished, and the ones paused for repeated failures whose retry is due,
    the least recently read in full first. A scheduled run reads its
    scope's kinds: Workday, the slow sites or every other board. A scheduled Workday run leaves out the sites the daily
    dataset covers, as our Workday capacity is a small share of what reading them all would take. A source is on a
    platform host when that host lists at least PLATFORM_HOST_SOURCES active sources, so a subset run paces its reads
    as a full crawl would."""
    return conn.execute(f"""
        WITH active AS (
            SELECT i.*, count(*) OVER (PARTITION BY substring(i.url FROM '^https://([^/?#:]+)')) AS host_sources
            FROM rolewatch_index.sources i
            WHERE i.state='active' OR (i.state='paused' AND i.kind<>'extracted' AND i.consecutive_failures>=%(failures)s
                                       AND i.updated_at<now()-CASE WHEN i.consecutive_failures=%(failures)s
                                                                  THEN %(first)s ELSE %(retry)s END)
        )
        SELECT i.id, i.kind, i.url, i.employer AS name, i.aggregator, i.last_complete_read,
               EXISTS (SELECT FROM sources w WHERE w.watched AND {SAME_BOARD}) AS watched,
               i.host_sources>=%(platform)s AS platform,
               CASE WHEN i.kind='ashby' THEN EXISTS (
                   SELECT FROM rolewatch_index.discovery_exact_postings e WHERE e.source_id=i.id
               ) ELSE false END AS discovery_exact
        FROM active i LEFT JOIN rolewatch_index.extractors x ON x.source_id=i.id
        WHERE (i.kind<>'extracted' OR x.spec IS NOT NULL OR (%(generate)s AND x.generate_after<=now()))
          AND CASE WHEN %(ids)s::bigint[] IS NULL
                   THEN CASE WHEN i.kind='workday' THEN 'workday' WHEN i.kind=ANY(%(slow)s) THEN 'slow' ELSE 'boards'
                        END=%(scope)s AND (i.pending_closure IS NOT NULL
                                          OR NOT coalesce(i.feed_read_at>now()-%(covered)s,false))
                   ELSE i.id=ANY(%(ids)s) END
          AND NOT EXISTS (SELECT FROM rolewatch_index.crawl_steps c WHERE c.run_id=%(run)s AND c.source_id=i.id)
        ORDER BY CASE WHEN i.kind='extracted' THEN i.consecutive_failures END NULLS FIRST,
                 i.last_complete_read NULLS FIRST, i.id
    """, {"platform": PLATFORM_HOST_SOURCES, "generate": generate_extractors, "ids": run["source_ids"],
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
        INSERT INTO rolewatch_index.crawl_runs (slot,state,started_at,worker_id,claim_id,lease_expires_at,source_ids)
        SELECT now(),'running',now(),%(worker)s,gen_random_uuid(),clock_timestamp()+%(lease)s,array_agg(id ORDER BY id)
        FROM chosen HAVING count(*)>0
        RETURNING *
    """, {"kinds": list(kinds), "hosts": list(hosts), "ids": list(source_ids), "limit": limit, "worker": worker_id,
          "lease": LEASE_DURATION}).fetchone()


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


def known_postings(conn, source):
    """The saved fields a detail reader needs to reuse a listing or check its expiry, by posting key."""
    if source.get("aggregator"):
        # Every read saves the leads it lists, so an older lead is no longer listed.
        rows = conn.execute("""
            SELECT key,valid_through FROM rolewatch_index.leads WHERE source_id=%s AND last_seen>now()-%s
        """, (source["id"], LISTED_LEAD_WINDOW))
        return {row["key"]: {"key": row["key"], "raw": {"jobPosting": {"validThrough": row["valid_through"]}}}
                for row in rows}
    rows = conn.execute("""
        SELECT p.posting_key AS key,saved.url,saved.title,
               CASE WHEN %s THEN saved.raw #> '{jobPosting,validThrough}' END AS valid_through
        FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
        CROSS JOIN LATERAL jsonb_to_record(v.posting) AS saved(url text,title text,raw jsonb)
        WHERE p.source_id=%s AND p.present
    """, (source.get("kind") == "jsonld", source["id"])).fetchall()
    return {row["key"]: {"key": row["key"], "url": row["url"], "title": row["title"],
                        "raw": {"jobPosting": {"validThrough": row["valid_through"]}}} for row in rows}


def greenhouse_pay_revisions(conn, source_id):
    rows = conn.execute("""
        SELECT p.posting_key,v.posting->'raw'->>'updated_at' AS revision,
               v.posting->'raw'->'pay_input_ranges' AS ranges
        FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
        WHERE p.source_id=%s AND v.posting->'raw' ? 'pay_input_ranges'
    """, (source_id,))
    return {row["posting_key"]: (row["revision"], row["ranges"]) for row in rows}


def _published_at(raw):
    # The same fields as jobs.posting_published.
    value = raw.get("publishedAt") or raw.get("first_published")
    try:
        published = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return published if published.tzinfo else published.replace(tzinfo=UTC)


def _page_keys(posting, url):
    """Keys for the exact published page, without aliases from forms or identifiers shared across sites."""
    if not url:
        return []
    return [key for key in identity_keys({"url": url, "title": posting["title"], "company": posting["company"]})
            if key.startswith(("url:", "ats:"))]


def _posting_keys(posting):
    """A posting's identity keys. A feed ad also carries its employer link's page keys, prefixed so they match only
    the publisher of that page (see _linked_opening), never as an alias of other postings."""
    keys = {*identity_keys(posting), ats_identity_key(posting["key"])}
    if posting["key"].partition(":")[0] in FEEDS:
        keys.update("feed-lead:" + key for key in _page_keys(posting, posting.get("application_url")))
    return keys


def _linked_opening(conn, page_keys, *, feed):
    """The one opening a feed ad and the employer posting it links to share, found from either side, or None."""
    lookup = page_keys if feed else ["feed-lead:" + key for key in page_keys]
    # The openings come from the identity_keys index first, by themselves: joined in one query, the planner
    # misjudges how many openings share a key and walks every feed presence instead (~190 ms per new posting on
    # production against well under 1 ms), and most new postings have no such opening at all.
    ids = [row["id"] for row in conn.execute(
        "SELECT id FROM rolewatch_index.openings WHERE identity_keys && %s AND state<>'merged'", (lookup,))]
    if not ids:
        return None
    candidates = conn.execute("""
        SELECT o.id,o.identity_keys,v.posting
        FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_presence p ON p.opening_id=o.id
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
        JOIN rolewatch_index.sources s ON s.id=p.source_id
        WHERE o.id=ANY(%s) AND o.identity_keys && %s AND o.state<>'merged' AND p.present AND (s.kind=ANY(%s))<>%s
        ORDER BY o.id FOR UPDATE OF o
    """, (ids, lookup, list(FEEDS), feed)).fetchall()
    field = "url" if feed else "application_url"
    page_keys = set(page_keys)
    matches = {row["id"]: row for row in candidates
               if page_keys.intersection(_page_keys(row["posting"], row["posting"].get(field)))}
    return next(iter(matches.values())) if len(matches) == 1 else None


def _published_by_employers(conn, opening_ids):
    """The openings among these that an employer's own source, not a feed, lists now."""
    return {row["opening_id"] for row in conn.execute("""
        SELECT DISTINCT p.opening_id FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.sources s ON s.id=p.source_id
        WHERE p.opening_id=ANY(%s) AND p.present AND s.kind<>ALL(%s)""", (list(opening_ids), list(FEEDS)))}


def _matching_openings(conn, source_id, posting, keys, feed):
    """The openings a posting belongs to, locked: those its identity keys reach, or the one a feed link joins it to."""
    matches = conn.execute("""SELECT id,identity_keys FROM rolewatch_index.openings
                              WHERE identity_keys && %s AND state<>'merged' ORDER BY id FOR UPDATE""",
                           ([key for key in keys if not key.startswith("feed-lead:")],)).fetchall()
    page = _page_keys(posting, posting.get("application_url") if feed else posting["url"])
    if page and (not matches or feed and not _published_by_employers(conn, [row["id"] for row in matches])):
        linked = _linked_opening(conn, page, feed=feed)
        if linked and all(row["id"] != linked["id"] for row in matches):
            matches = sorted([*matches, linked], key=lambda row: row["id"])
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
    return matches


FIRST_BOARD_FACTS = """
    INSERT INTO rolewatch_index.version_board_facts (opening_id,version,revision,facts,location_digest)
    {rows}
    ON CONFLICT DO NOTHING
    RETURNING opening_id,version
"""


def upsert_posting(conn, source_id, posting, *, version, facts, seen_at=None):
    """Store a posting as a version of the opening its identity keys resolve to. seen_at is when a daily dataset saw
    it; without it, our own read saw it now. A sighting settles a closure candidate.

    A feed ad and the employer posting it links to share one opening, whichever is read first. The ad stands for the
    opening until the employer's board lists it. If both already have openings, the ad's merges with the board's, so
    the link stays reversible like any merge. An ad whose opening an employer posting already holds stays there."""
    keys = sorted(_posting_keys(posting))
    kind = posting["key"].partition(":")[0]
    feed = kind in FEEDS
    matches = _matching_openings(conn, source_id, posting, keys, feed)
    if not matches:
        # Two writers can both find no opening for one job and each open one. Matching an existing opening locks its
        # row, but a new one has no row to lock yet, so writers lock its keys until commit, in one order. A feed ad's
        # link keys are locked as the employer page keys they name.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(key,%s)) FROM unnest(%s::text[]) AS key",
                     (NEW_OPENING_LOCK, sorted({key.removeprefix("feed-lead:") for key in keys})))
        matches = _matching_openings(conn, source_id, posting, keys, feed)
    opening = matches[0] if matches else None
    # A posting whose keys reach several openings shows they are one opening. Merging before the posting moves keeps
    # the posting's former opening in the merge record, so reversing it returns the posting there.
    for duplicate in matches[1:]:
        shared = set(duplicate["identity_keys"]) & set(keys) or _page_keys(
            posting, posting.get("application_url") if feed else posting["url"])
        merge_openings(conn, duplicate["id"], opening["id"], "identity_key", {"keys": sorted(shared)})
    published = _published_at(posting.get("raw") or {})
    new_opening = opening is None
    if new_opening:
        opening = conn.execute("""
            INSERT INTO rolewatch_index.openings (identity_keys,title,current_version,published_at)
            VALUES (%s,%s,%s,%s) RETURNING id,identity_keys
        """, (keys, posting["title"], version, published)).fetchone()
    conn.execute("""INSERT INTO rolewatch_index.posting_presence AS p
                        (source_id,posting_key,opening_id,version,last_seen,feed_first_seen,read_first_seen,feed_owned)
                    VALUES (%(source)s,%(key)s,%(opening)s,%(version)s,COALESCE(%(seen)s::timestamptz,now()),
                            %(seen)s::timestamptz,CASE WHEN %(seen)s::timestamptz IS NULL THEN now() END,
                            %(seen)s::timestamptz IS NOT NULL)
                    ON CONFLICT (source_id,posting_key) DO UPDATE
                    SET opening_id=EXCLUDED.opening_id,present=true,last_seen=GREATEST(p.last_seen,EXCLUDED.last_seen),
                        version=EXCLUDED.version,feed_missing_since=NULL,feed_misses=0,check_due_at=NULL,
                        feed_first_seen=COALESCE(p.feed_first_seen,EXCLUDED.feed_first_seen),
                        read_first_seen=COALESCE(p.read_first_seen,EXCLUDED.read_first_seen),
                        feed_owned=p.feed_owned AND EXCLUDED.feed_owned""",
                 {"source": source_id, "key": posting["key"], "opening": opening["id"], "version": version,
                  "seen": seen_at})
    # The new or matched opening is already locked. Save its first board read with the posting, including
    # when the version exists but its facts were missing. A reader refresh owns replacements of saved facts.
    board = FIRST_BOARD_FACTS.format(rows="VALUES (%(opening)s,%(version)s,%(revision)s,%(facts)s,%(location)s)")
    description, = index_text.save(conn, [posting["description"]])
    new_version = conn.execute(f"""
        WITH saved AS (
            INSERT INTO rolewatch_index.posting_versions
                (opening_id,version,posting,description_digest,source_id,embedding_key,read_digest)
            VALUES (%(opening)s,%(version)s,%(posting)s,%(description)s,%(source)s,%(embedding)s,%(digest)s)
            -- Retention trims a closed opening's text; seen again, the posting has it back.
            ON CONFLICT (opening_id,version) DO UPDATE
            SET posting=EXCLUDED.posting,description_digest=EXCLUDED.description_digest
            WHERE posting_versions.posting ? 'trimmed'
            RETURNING 1
        ), board AS ({board})
        SELECT EXISTS (SELECT FROM saved) AS written
    """, {"opening": opening["id"], "version": version, "source": source_id, "description": description,
          "posting": Jsonb({key: value for key, value in posting.items() if key != "description"}),
          "embedding": index_version.embedding_key(posting), "digest": description_facts.read_key(posting),
          "revision": index_version.BOARD_FACTS_REVISION, "facts": Jsonb(facts),
          "location": location_digest(posting, facts)}).fetchone()["written"]
    if not new_opening:
        conn.execute("""UPDATE rolewatch_index.openings SET
                            identity_keys=ARRAY(SELECT DISTINCT unnest(identity_keys || %(keys)s::text[]) ORDER BY 1),
                            published_at=COALESCE(published_at,%(published)s)
                        WHERE id=%(id)s AND (NOT identity_keys @> %(keys)s::text[]
                            OR (published_at IS NULL AND %(published)s::timestamptz IS NOT NULL))""",
                     {"keys": keys, "published": published, "id": opening["id"]})
    return opening["id"], new_opening, new_version and not new_opening


def _listed_openings(conn, source_id, posting_keys):
    return {row["opening_id"] for row in conn.execute("""
        SELECT p.opening_id FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.openings o ON o.id=p.opening_id AND o.state='open'
        WHERE p.source_id=%s AND p.posting_key=ANY(%s) AND p.present""", (source_id, list(posting_keys)))}


def close_absent(conn, source_id, listed_keys, present_ids, read_keys, *, gone_keys=(), complete_read=None):
    """Close the postings whose own page this read found gone, and, when listed_keys holds what the source listed
    before a complete read, the ones the read no longer lists. Returns the count closed and whether the read's
    closures were held.

    A large drop closes only when a later complete read of a board leaves out the same postings; a change feed's
    snapshot pauses the feed for review instead. Explicitly confirmed missing pages close during the hold."""
    gone_keys = sorted(set(gone_keys) - set(read_keys))
    gone = _listed_openings(conn, source_id, gone_keys) - present_ids
    # Only openings the source listed before this read count, so new ones cannot dilute the closure share.
    linked = _listed_openings(conn, source_id, set(listed_keys) - set(gone_keys)) - gone
    absent = linked - present_ids
    held = bool(absent) and len(absent) > MAX_CLOSURE_SHARE * len(linked)
    pending = None
    if held and complete_read is None:
        # A change feed's whole snapshot: its stream moves on, so no later read can confirm the drop.
        _pause(conn, source_id)
    elif held:
        omitted = content_hash.digest(sorted(set(listed_keys) - set(read_keys) - set(gone_keys)))
        held = (omitted != complete_read["pending_closure"]
                or complete_read["read_started_at"] < complete_read["last_complete_read"])
        if held:
            pending = omitted
    if complete_read and pending != complete_read["pending_closure"]:
        conn.execute("UPDATE rolewatch_index.sources SET pending_closure=%s WHERE id=%s", (pending, source_id))
    closed = "present=false,feed_missing_since=NULL,feed_misses=0,check_due_at=NULL"
    if listed_keys and not held:
        conn.execute(f"""UPDATE rolewatch_index.posting_presence SET {closed}
                         WHERE source_id=%s AND present AND NOT (posting_key=ANY(%s))""", (source_id, read_keys))
    else:
        conn.execute(f"""UPDATE rolewatch_index.posting_presence SET {closed}
                         WHERE source_id=%s AND posting_key=ANY(%s)""", (source_id, gone_keys))
        absent = set()
    affected = sorted(absent | gone)
    count = _refresh_openings(conn, affected)
    if affected:
        conn.execute(f"""
            WITH RECURSIVE lineage(id) AS (
                SELECT unnest(%s::bigint[])
                UNION
                SELECT o.id FROM rolewatch_index.openings o JOIN lineage l ON o.merged_into=l.id
                WHERE o.state='merged'
            )
            UPDATE inbox_revision r SET revision=revision+1
            WHERE r.workspace_id IN (
                SELECT x.workspace_id FROM lineage l JOIN index_job_openings x ON x.opening_id=l.id
                JOIN sources w ON w.workspace_id=x.workspace_id AND w.watched
                JOIN rolewatch_index.sources i ON i.id=%s AND {SAME_BOARD}
            )
        """, (affected, source_id))
    return count, held


def _pause(conn, source_id, reason="mass_closure_held"):
    # A pause for review clears the failure count, so the retry of failure-paused sources leaves it alone.
    kind = conn.execute("""UPDATE rolewatch_index.sources SET state='paused',consecutive_failures=0,updated_at=now()
                           WHERE id=%s RETURNING kind""", (source_id,)).fetchone()["kind"]
    event("index_source_paused", level="warn", reason=_paused_reason(reason, kind))


def _paused_reason(reason, kind, error=None):
    """The alert names the source's kind and its error class, so the digest says what stopped and why. Tens of sources
    can pause in a day, so it counts them per kind and error rather than listing each one."""
    cause = f" ({str(error).split(':', 1)[0]})" if error else ""
    return f"{reason}: {kind}{cause}"


def close_removed(conn, source_id, removed_keys, present_ids, read_keys):
    """Close the ads a change feed reports removed. Returns the count closed and whether the batch was held.

    A batch that would close most of what the source lists is held: the source is paused for review and closes
    nothing, since a feed reporting a mass removal is more likely broken than right, and no later read repeats it."""
    removed = sorted(set(removed_keys) - set(read_keys))
    # Only ads still present count, so a removal the overlapping window replays is not counted twice.
    gone = _listed_openings(conn, source_id, removed) - present_ids
    if gone and len(gone) > MAX_CLOSURE_SHARE * conn.execute("""
            SELECT count(DISTINCT p.opening_id) AS n FROM rolewatch_index.posting_presence p
            JOIN rolewatch_index.openings o ON o.id=p.opening_id AND o.state='open'
            WHERE p.source_id=%s AND p.present""", (source_id,)).fetchone()["n"]:
        _pause(conn, source_id)
        return 0, True
    # Every removed ad is marked absent, also when another ad keeps its opening open.
    return close_absent(conn, source_id, [], present_ids, read_keys, gone_keys=removed)


def details_due(conn, source, age):
    """The keys of a source's listed postings or leads, and of its pages without a posting, last fetched longer than
    age ago."""
    listed = ("SELECT key FROM rolewatch_index.leads WHERE source_id=%(id)s" if source.get("aggregator") else
              "SELECT posting_key AS key FROM rolewatch_index.posting_presence WHERE source_id=%(id)s AND present")
    return {row["key"] for row in conn.execute(f"""
        {listed} AND detail_read_at<now()-%(age)s
        UNION ALL
        SELECT key FROM rolewatch_index.pages_without_posting WHERE source_id=%(id)s AND checked_at<now()-%(age)s
    """, {"id": source["id"], "age": age})}


def pages_without_posting(conn, source_id):
    """A source's pages without a posting, each with whether it is a page to retry, the least recently checked first."""
    return {row["key"]: row["retry"] for row in conn.execute("""
        SELECT key,retry FROM rolewatch_index.pages_without_posting WHERE source_id=%s ORDER BY checked_at,key
    """, (source_id,))}


def _record_pages_without_posting(conn, source_id, keys, posting_keys, retry=()):
    """Remember the pages this read found no posting on and the ones to retry, forget the ones that now hold one, and
    drop the ones no read has checked for a long time, which the source no longer lists."""
    conn.execute("""INSERT INTO rolewatch_index.pages_without_posting (source_id,key,retry)
                    SELECT %s,key,key=ANY(%s) FROM unnest(%s::text[]) AS key
                    ON CONFLICT (source_id,key) DO UPDATE SET checked_at=now(),retry=EXCLUDED.retry""",
                 (source_id, sorted(retry), sorted({*keys, *retry})))
    conn.execute("""DELETE FROM rolewatch_index.pages_without_posting
                    WHERE source_id=%s AND (key=ANY(%s) OR checked_at<now()-%s)""",
                 (source_id, posting_keys, PAGE_WITHOUT_POSTING_RETENTION))


def save_leads(conn, source_id, postings, gone, fetched):
    """Save fetched and reused leads, returning the saved keys and confirmed removals."""
    details, reused, saved = [], [], set()
    for posting in postings:
        key = posting["key"]
        if fetched is not None and key not in fetched:
            reused.append(key)
            continue
        expiry = posting["raw"].get("jobPosting", {}).get("validThrough")
        details.append((source_id, key, posting["url"], posting["company"], posting["title"],
                        posting.get("application_url"), expiry if isinstance(expiry, str) else None))
        saved.add(key)
    # A fresh detail can verify a key even when another URL for the same key is gone.
    gone = set(gone) - saved
    conn.cursor().executemany("""
        INSERT INTO rolewatch_index.leads (source_id,key,url,employer,title,application_url,valid_through)
        VALUES (%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (source_id,key) DO UPDATE SET url=EXCLUDED.url,employer=EXCLUDED.employer,title=EXCLUDED.title,
            application_url=EXCLUDED.application_url,valid_through=EXCLUDED.valid_through,
            last_seen=now(),detail_read_at=now()
    """, details)
    if reused:
        # An overlapping crawl can confirm removal after this read loaded its cached leads.
        saved.update(row["key"] for row in conn.execute("""
            UPDATE rolewatch_index.leads SET last_seen=now() WHERE source_id=%s AND key=ANY(%s) RETURNING key
        """, (source_id, reused)))
    conn.execute("DELETE FROM rolewatch_index.leads WHERE source_id=%s AND (last_seen<now()-%s OR key=ANY(%s))",
                 (source_id, LEAD_RETENTION, list(gone)))
    return list(saved - gone), gone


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


def _listed_keys(conn, source_id):
    return [row["posting_key"] for row in conn.execute(
        "SELECT posting_key FROM rolewatch_index.posting_presence WHERE source_id=%s AND present", (source_id,))]


def collected_posting(posting):
    """Return screening evidence, or None while the current Workday requisition cannot be verified."""
    posting = {key: value for key, value in posting.items() if key != WORKDAY_PAGE}
    if index_version.INDEX_BOARD_VERSION not in posting or not workday.needs_detail(posting, posting["board_facts"]):
        return posting
    if not (version := posting[index_version.INDEX_BOARD_VERSION]):
        return None
    current = index_version.current_listing("v.version", "%(key)s", "%(version)s")
    with db(control=True) as conn:
        row = conn.execute(f"""SELECT live.version,d.version AS requested,d.page->'posting' AS fields
            FROM ({current}) live
            LEFT JOIN rolewatch_index.workday_details d ON d.version=live.version AND d.expires_at>now()""",
            {"key": workday.native_key(posting), "version": version}).fetchone()
        if row and row["version"] == version:
            if row["fields"] is not None:
                return {**posting, **row["fields"]}
            if row["requested"] is None:
                request_workday_pages(conn, [version])


def claim_workday_detail():
    """Lease one version without holding a connection during HTTP. Only the index supplies the URL."""
    listing = index_version.version_by_digest("v.posting", "c.version")
    with db(control=True) as conn:
        return conn.execute(f"""
            WITH claimed AS (
                UPDATE rolewatch_index.workday_details SET due_at=now()+interval '2 minutes'
                WHERE version=(SELECT version FROM rolewatch_index.workday_details
                               WHERE due_at<=now() ORDER BY due_at LIMIT 1 FOR UPDATE SKIP LOCKED)
                RETURNING version,due_at
            )
            SELECT c.version,c.due_at,v.posting FROM claimed c
            LEFT JOIN LATERAL ({listing} LIMIT 1) v ON true
        """).fetchone()


def finish_workday_detail(request, detail=None, *, throttled=None):
    """Only the current lease can publish. Waiting for a lane spends no attempt."""
    page = None
    if detail is not None:
        fields = {k: detail[k] for k in ("location", "location_evidence", "workplace", "description", "board_facts")}
        source = {"title": request["posting"]["title"], **fields}
        page = Jsonb({"posting": fields, "location_digest": description_facts.read_key(source, description_facts.LOCATION_STEP),
                      "detail_digest": description_facts.read_key(source), "silent": description_facts.location_silent(source)})
    with db(control=True) as conn:
        if request["posting"] is None:
            # The current listing is recovered by workspace maintenance. Retire this version's leased request.
            conn.execute("DELETE FROM rolewatch_index.workday_details WHERE version=%s AND due_at=%s",
                         (request["version"], request["due_at"]))
            return
        conn.execute("""
            UPDATE rolewatch_index.workday_details SET page=%(page)s,
                failures=failures+%(failed)s,
                expires_at=now()+CASE WHEN %(failed)s=1 AND failures>=2 THEN interval '6 hours'
                                     ELSE interval '15 days' END,
                due_at=CASE WHEN %(rest)s::float IS NOT NULL THEN now()+%(rest)s*interval '1 second'
                            WHEN %(failed)s=1 AND failures<2 THEN now()+interval '15 minutes' END
            WHERE version=%(version)s AND due_at=%(due)s
        """, {"page": page, "failed": int(page is None and throttled is None), "rest": throttled,
              "version": request["version"], "due": request["due_at"]})


def location_digest(posting, facts):
    """Only batch a source screening can use. Unplaced listings wait for the public requisition."""
    if workday.needs_detail(posting, facts):
        return None
    return description_facts.read_key({
        "title": posting["title"], "description": posting["description"],
        "location": posting.get("location"), "board_facts": facts,
    }, description_facts.LOCATION_STEP)


def _write_board_facts(conn, facts_by_version, *, first_read=False):
    """Save versions' board facts: with first_read, only for versions that have none; otherwise over facts an older
    reader saved. Returns the versions written."""
    opening_ids, versions = map(list, zip(*facts_by_version))
    keys = [location_digest(post, facts) for post, facts in facts_by_version.values()]
    # Merges lock openings before moving their versions.
    conn.execute("SELECT 1 FROM rolewatch_index.openings WHERE id=ANY(%s) ORDER BY id FOR UPDATE", (opening_ids,))
    if first_read:
        query = FIRST_BOARD_FACTS.format(rows="""
            SELECT v.opening_id,v.version,%(revision)s,read.facts,read.digest
            FROM unnest(%(ids)s::bigint[],%(versions)s::text[],%(facts)s::jsonb[],%(digests)s::text[])
                AS read(opening_id,version,facts,digest)
            JOIN rolewatch_index.posting_versions v USING (opening_id,version)
        """)
    else:
        # Fence an older reader at publication time, after parsing, so activation only waits for writes.
        query = """
            UPDATE rolewatch_index.version_board_facts b SET facts=read.facts,revision=%(revision)s,
                location_digest=read.digest
            FROM unnest(%(ids)s::bigint[],%(versions)s::text[],%(facts)s::jsonb[],%(digests)s::text[])
                AS read(opening_id,version,facts,digest)
            WHERE (b.version,b.opening_id)=(read.version,read.opening_id) AND b.revision<>%(revision)s
              AND EXISTS (SELECT FROM rolewatch_index.board_facts_reader WHERE revision=%(revision)s FOR SHARE)
            RETURNING b.opening_id,b.version"""
    return conn.execute(query, {"ids": opening_ids, "versions": versions,
                                "facts": [Jsonb(facts) for _, facts in facts_by_version.values()], "digests": keys,
                                "revision": index_version.BOARD_FACTS_REVISION}).fetchall()


def activate_board_facts_reader():
    with db(control=True) as conn:
        changed = conn.execute("""INSERT INTO rolewatch_index.board_facts_reader (revision) VALUES (%s)
                        ON CONFLICT (singleton) DO UPDATE SET revision=EXCLUDED.revision
                        WHERE board_facts_reader.revision IS DISTINCT FROM EXCLUDED.revision""",
                               (index_version.BOARD_FACTS_REVISION,))
        if changed.rowcount:
            # Public pages include the board reader's projection and its read keys.
            conn.execute("DELETE FROM rolewatch_index.workday_details WHERE page IS NOT NULL")


def refresh_board_facts():
    """Reparse verified versions in separate transactions, starting with the open index."""
    revision = index_version.BOARD_FACTS_REVISION
    refreshed = 0
    after_opening = 0
    while True:
        check_worker_stopping()
        with db(control=True) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (BOARD_FACTS_REFRESH_LOCK,))
            reader = conn.execute("""
                SELECT COALESCE(
                    (SELECT revision FROM rolewatch_index.version_board_facts
                     WHERE revision<%(revision)s ORDER BY revision DESC LIMIT 1),
                    (SELECT revision FROM rolewatch_index.version_board_facts
                     WHERE revision>%(revision)s ORDER BY revision LIMIT 1)) AS stale_revision
                FROM rolewatch_index.board_facts_reader WHERE revision=%(revision)s
            """, {"revision": revision}).fetchone()
            if not reader or reader["stale_revision"] is None:
                return refreshed
            rows = []
            if after_opening is not None:
                rows = conn.execute(f"""
                    SELECT o.id AS opening_id,o.current_version AS version,v.posting,v.description_body,s.kind
                    FROM rolewatch_index.openings o
                    CROSS JOIN LATERAL (
                        SELECT v.posting,vt.body AS description_body,v.source_id FROM rolewatch_index.version_board_facts b
                        JOIN rolewatch_index.posting_versions v USING (version,opening_id) {index_text.TEXT_JOIN}
                        WHERE (b.version,b.opening_id)=(o.current_version,o.id) AND b.revision<>%s
                        LIMIT 1  -- Keeps a lookup per opening: unlimited, the planner hashes the whole facts table.
                    ) v
                    JOIN rolewatch_index.sources s ON s.id=v.source_id
                    WHERE o.state='open' AND o.id>%s
                    ORDER BY o.id LIMIT 1000
                """, (revision, after_opening)).fetchall()
                # Walk the open openings once instead of searching from the start for every batch.
                after_opening = rows[-1]["opening_id"] if rows else None
            if not rows:
                rows = conn.execute(f"""
                    SELECT v.opening_id,v.version,v.posting,vt.body AS description_body,s.kind
                    FROM rolewatch_index.version_board_facts b
                    JOIN rolewatch_index.posting_versions v USING (version,opening_id) {index_text.TEXT_JOIN}
                    JOIN rolewatch_index.sources s ON s.id=v.source_id
                    WHERE b.revision=%s LIMIT 1000
                """, (reader["stale_revision"],)).fetchall()
            if not rows:
                continue  # Another writer refreshed or moved the remaining versions before this read.
            # The location read key covers the description.
            index_text.describe(conn, rows)
            refreshed += len(_write_board_facts(conn, {
                (row["opening_id"], row["version"]): (row["posting"], index_version.read_board_facts(row["kind"], row["posting"]))
                for row in rows
            }))


def _seen_versions(conn, source, postings, versions):
    """Reuse listed versions, filling the board facts of a current version saved without them."""
    seen, needs_facts, pending_keys = {}, {}, {}
    for row in conn.execute("""
        SELECT p.posting_key,p.opening_id,p.version,b.revision AS board_revision
        FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.openings o ON o.id=p.opening_id AND o.state='open'
        LEFT JOIN rolewatch_index.version_board_facts b ON (b.version,b.opening_id)=(p.version,p.opening_id)
        WHERE p.source_id=%s AND p.present AND p.posting_key=ANY(%s)""", (source["id"], list(postings))):
        key = row["posting_key"]
        if key not in versions:
            seen[key] = row["opening_id"]
        elif row["version"] == versions[key]:
            if row["board_revision"] is not None:
                seen[key] = row["opening_id"]
            else:
                ref = row["opening_id"], row["version"]
                needs_facts[ref] = postings[key], index_version.read_board_facts(source["kind"], postings[key])
                pending_keys[ref] = key
    if needs_facts:
        seen.update((pending_keys[row["opening_id"], row["version"]], row["opening_id"])
                    for row in _write_board_facts(conn, needs_facts, first_read=True))
    return seen


def _save_postings(conn, source, postings, fetched=None, seen_at=None):
    """Save a read's postings. Returns the openings they belong to now, the ones to refresh, their leads, and the
    counts for the step. fetched names the fresh details on a read that can reuse stored postings.
    None means this source returned full postings directly.

    A posting the source already lists at this version on an open opening is only seen again, so its sighting is all
    that changes, since most of a crawl's postings are unchanged.
    A feed ad that links a supported board registers that board. The openings an employer's board already publishes
    for the feed's ads are its leads."""
    kind = source["kind"]
    if kind == "greenhouse" and postings:
        known = greenhouse_pay_revisions(conn, source["id"])
        postings = [with_greenhouse_pay(posting, known[posting["key"]][1])
                    if "pay_input_ranges" not in posting["raw"] and (revision := posting["raw"].get("updated_at"))
                    and revision == known.get(posting["key"], (None, None))[0] else posting for posting in postings]
    counts, feed = Counter(new_openings=0, new_versions=0, new_sources=0), kind in FEEDS
    keys = [posting["key"] for posting in postings]
    # A version is the publisher's posting, so it stays the same whatever the index stores of it.
    versions = {posting["key"]: index_version.posting_version(kind, posting) for posting in postings
                if fetched is None or posting["key"] in fetched}
    # The index keeps the text screening reads, so its read keys and stored text agree.
    postings = [{**posting, "description": (posting.get("description") or "")[:MAX_DESCRIPTION_CHARS]}
                for posting in postings]
    seen_again = _seen_versions(conn, source, {posting["key"]: posting for posting in postings}, versions)
    _seen_again(conn, source["id"], seen_again, seen_at, fetched)
    saved = set()
    for posting in postings:
        # Every ad registers its board, also an unchanged one whose link a newer adapter now reads.
        lead = ats_lead(posting.get("application_url") or "") if feed else None
        if lead and not is_jobgether_repost_board(lead[0]["url"]):
            board, _ = lead
            counts["new_sources"] += register_source(conn, board["kind"], board["url"], board["name"], "feed") is not None
        if posting["key"] in seen_again or posting["key"] not in versions:
            continue
        opening_id, opened, versioned = upsert_posting(conn, source["id"], posting, version=versions[posting["key"]],
                                                       facts=index_version.read_board_facts(kind, posting),
                                                       seen_at=seen_at and seen_at.get(posting["key"]))
        saved.add(opening_id)
        counts["new_openings"] += opened
        counts["new_versions"] += versioned
    if new_details := sorted(set(fetched or ()) - seen_again.keys()):
        conn.execute("""UPDATE rolewatch_index.posting_presence SET detail_read_at=now()
                        WHERE source_id=%s AND posting_key=ANY(%s)""", (source["id"], new_details))
    # A later posting in the read can move an earlier posting to a different opening.
    present = {row["opening_id"] for row in conn.execute("""
        SELECT DISTINCT opening_id FROM rolewatch_index.posting_presence WHERE source_id=%s AND posting_key=ANY(%s)""",
        (source["id"], keys))}
    leads = _published_by_employers(conn, present) if present and feed else set()
    # An opening with several live copies shows the one seen last, so a sighting of a copy it doesn't show refreshes it.
    shown_elsewhere = {row["opening_id"] for row in conn.execute("""
        SELECT p.opening_id FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.openings o ON o.id=p.opening_id AND o.current_version IS DISTINCT FROM p.version
        WHERE p.source_id=%s AND p.posting_key=ANY(%s)""", (source["id"], list(seen_again)))}
    return present, present - (set(seen_again.values()) - saved - shown_elsewhere), leads, counts


def _seen_again(conn, source_id, seen_keys, seen_at=None, fetched=None):
    """Refresh the sightings of a source's postings already saved at their version.
    seen_at maps a key to when a daily dataset saw it; a key it lacks was seen by our own read now. A sighting settles
    a closure candidate. Our read takes a dataset's posting over only when it read the details itself, as fetched
    names them like in _save_postings: one that reused the saved posting leaves its content to the dataset."""
    if not seen_keys:
        return
    keys = sorted(seen_keys)
    times = [seen_at.get(key) if seen_at else None for key in keys]
    detail = [fetched is not None and key in fetched for key in keys]
    read = [at is None and (fetched is None or fresh) for at, fresh in zip(times, detail, strict=True)]
    conn.execute("""UPDATE rolewatch_index.posting_presence p
                    SET last_seen=GREATEST(p.last_seen,COALESCE(s.at,now())),feed_missing_since=NULL,feed_misses=0,check_due_at=NULL,
                        feed_first_seen=COALESCE(p.feed_first_seen,s.at),
                        read_first_seen=COALESCE(p.read_first_seen,CASE WHEN s.at IS NULL THEN now() END),
                        feed_owned=p.feed_owned AND NOT s.read,
                        detail_read_at=CASE WHEN s.detail THEN now() ELSE p.detail_read_at END
                    FROM unnest(%s::text[],%s::timestamptz[],%s::boolean[],%s::boolean[]) AS s(key,at,read,detail)
                    WHERE p.source_id=%s AND p.posting_key=s.key""", (keys, times, read, detail, source_id))


def save_feed_rows(source, postings, seen_at):
    """Save a daily dataset's rows for one site as sightings of the site's own postings. Returns the counts.

    seen_at maps each posting key to when the dataset saw it. A sighting older than what the index last saw of a
    posting changes nothing, and so does one of a posting files left out that is no newer than the last file that
    read the site. A newer one replaces the content of a posting our own reads saved, since scheduled reads leave the
    sites the dataset covers, and reopens with its content a posting only the dataset closed;
    mark_feed_candidates reopens those the file lists without usable content. The rows save in one transaction, again if it deadlocked, and lock the postings they compare against, so a
    closure our read commits meanwhile wins over an older sighting. A site retired meanwhile, as a case twin, saves
    nothing: its board's other spelling gets the next file's rows."""
    def save(conn):
        if not _lock_unretired(conn, source["id"]):
            return {"seen": 0, "skipped": len(postings), "new_openings": 0, "new_versions": 0, "new_sources": 0}
        held = {row["posting_key"]: row for row in conn.execute("""
            SELECT p.posting_key,p.present,p.feed_misses,p.last_seen,s.feed_read_at
            FROM rolewatch_index.posting_presence p JOIN rolewatch_index.sources s ON s.id=p.source_id
            WHERE p.source_id=%s AND p.posting_key=ANY(%s) ORDER BY p.posting_key FOR UPDATE OF p""",
            (source["id"], [posting["key"] for posting in postings]))}

        def is_fresh(row, seen):
            # Misses count only from files newer than this sighting's, as an older file imported by hand.
            return (row["present"] or row["feed_misses"]) and seen > row["last_seen"] and not (
                row["feed_misses"] and row["feed_read_at"] and seen <= row["feed_read_at"])

        fresh = [posting for posting in postings if (row := held.get(posting["key"])) is None
                 or is_fresh(row, seen_at[posting["key"]])]
        present, changed, _, counts = _save_postings(conn, source, fresh, seen_at=seen_at)
        _refresh_openings(conn, sorted(changed))
        return {"seen": len(present), "skipped": len(postings) - len(fresh), **counts}

    return _write(save)[0]


def mark_feed_candidates(conn, source_id, listed, snapshot_at, read_at):
    """Count a miss for each of the site's present postings a dataset file left out, and record that the file read
    the site. listed holds the posting keys and URL identity keys of the file's rows for the site, snapshot_at the time
    of its oldest row and read_at of its newest. A file can carry over a site's rows from an earlier one, so its newest
    row, not its oldest, tells one file from the next.

    A left-out posting is a closure candidate, and the third file in a row to leave it out closes it, until a newer
    file lists it again, with usable content or, unless retention trimmed its saved text, without. A posting our own
    reads closed stays closed, and one they saw after the snapshot is no candidate. A file that would leave out most
    of the site's present postings, as the drop guard for our own reads, counts as not having read the site. A file
    the site already counted, as an import resumed after a stop, counts nothing again. Returns the counts of new
    candidates, closed and reopened postings, or None for a site the file did not read."""
    present = conn.execute("""
        SELECT p.posting_key,p.last_seen,p.feed_missing_since,v.posting->>'url' AS url
        FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
        WHERE p.source_id=%s AND p.present""", (source_id,)).fetchall()
    missing = [row for row in present if row["last_seen"] < snapshot_at and row["posting_key"] not in listed
               and not listed.intersection(identity_keys({"url": row["url"]}))]
    if missing and len(missing) > MAX_CLOSURE_SHARE * len(present):
        return None
    # An older file imported by hand never moves coverage back.
    counted = conn.execute("""
        SELECT feed_read_at>=%s AS counted FROM rolewatch_index.sources WHERE id=%s FOR UPDATE""",
        (read_at, source_id)).fetchone()["counted"]
    if counted:
        return {"new_candidates": 0, "feed_closed": 0, "feed_reopened": 0}
    # One whose saved text retention trimmed waits for a row with usable content, which restores it.
    reopening = [row["opening_id"] for row in conn.execute("""
        UPDATE rolewatch_index.posting_presence p SET present=true,last_seen=GREATEST(last_seen,%s),
            feed_missing_since=NULL,feed_misses=0
        FROM rolewatch_index.posting_versions v
        WHERE (v.opening_id,v.version)=(p.opening_id,p.version) AND NOT v.posting ? 'trimmed'
          AND p.source_id=%s AND NOT p.present AND p.feed_misses>0 AND p.posting_key=ANY(%s) RETURNING p.opening_id""",
        (snapshot_at, source_id, list(listed)))]
    # A posting the file lists only by its URL, under another key, was seen: its misses are no longer in a row.
    conn.execute("""UPDATE rolewatch_index.posting_presence SET feed_missing_since=NULL,feed_misses=0,check_due_at=NULL
                    WHERE source_id=%s AND present AND feed_misses>0 AND NOT (posting_key=ANY(%s))""",
                 (source_id, [row["posting_key"] for row in missing]))
    closing = [row["opening_id"] for row in conn.execute("""
        UPDATE rolewatch_index.posting_presence
        SET feed_missing_since=COALESCE(feed_missing_since,%(snapshot)s),feed_misses=feed_misses+1,
            present=feed_misses+1<%(misses)s,check_due_at=CASE WHEN feed_misses+1<%(misses)s THEN check_due_at END
        WHERE source_id=%(source)s AND posting_key=ANY(%(keys)s) AND present AND last_seen<%(snapshot)s
        RETURNING opening_id,present""", {"snapshot": snapshot_at, "misses": FEED_MISSES_TO_CLOSE, "source": source_id,
                                          "keys": [row["posting_key"] for row in missing]}) if not row["present"]]
    conn.execute("UPDATE rolewatch_index.sources SET feed_read_at=%s WHERE id=%s", (read_at, source_id))
    # The candidates were read without locks: a closure our own check committed meanwhile, or a sighting, wins.
    return {"new_candidates": sum(row["feed_missing_since"] is None for row in missing),
            "feed_closed": _refresh_openings(conn, sorted(set(closing + reopening))), "feed_reopened": len(reopening)}


def request_closure_checks(conn, opening_ids=None):
    """Make the closure candidates of these openings due an on-demand check, or, when none are given, those of the
    openings in an inbox. Returns how many became due."""
    inbox = ("SELECT x.opening_id FROM index_job_openings x JOIN jobs j ON (j.workspace_id,j.id)=(x.workspace_id,x.job_id)"
             " WHERE j.status='Not applied yet' AND j.duplicate_of IS NULL")
    return conn.execute(f"""
        UPDATE rolewatch_index.posting_presence SET check_due_at=now()
        WHERE present AND feed_missing_since IS NOT NULL AND check_due_at IS NULL
          AND opening_id IN ({inbox if opening_ids is None else "SELECT unnest(%(ids)s::bigint[])"})
    """, {"ids": list(opening_ids or ())}).rowcount


def due_closure_candidates(conn, limit):
    """Select due postings independently of which boards the crawl expects to reach."""
    return conn.execute("""
        SELECT s.id AS source_id,s.kind,s.url AS source_url,s.employer AS name,p.posting_key
        FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.sources s ON s.id=p.source_id
        WHERE s.kind='workday' AND s.state<>'retired' AND p.present
          AND p.feed_missing_since IS NOT NULL AND p.check_due_at IS NOT NULL
        ORDER BY p.check_due_at,p.posting_key,p.source_id LIMIT %s""", (limit,)).fetchall()


def unresolved_closure_candidates(conn, source_id, posting_keys):
    """Reload a board's selected checks after any sightings committed while they waited in the lane."""
    return conn.execute("""
        SELECT p.posting_key,p.version,p.feed_missing_since,p.last_seen,v.posting->>'url' AS url
        FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
        WHERE p.source_id=%s AND p.posting_key=ANY(%s) AND p.present
          AND p.feed_missing_since IS NOT NULL AND p.check_due_at IS NOT NULL
        ORDER BY p.check_due_at,p.posting_key""", (source_id, posting_keys)).fetchall()


def _lock_unretired(conn, source_id):
    """Hold a source against retirement while a save writes to it. Returns False when it is retired already: a retired
    source is never read again, so a sighting saved to it would keep its opening open for good."""
    return conn.execute("SELECT 1 FROM rolewatch_index.sources WHERE id=%s AND state<>'retired' FOR SHARE",
                        (source_id,)).fetchone() is not None


def record_closure_checks(source, candidates, checks):
    """Save page checks for postings still in the same missing-feed episode at the same version."""
    def save(conn):
        if not _lock_unretired(conn, source["id"]):
            return {}
        rows = conn.execute("""
            SELECT posting_key,version,feed_missing_since,last_seen,exact_checked_at FROM rolewatch_index.posting_presence
            WHERE source_id=%s AND posting_key=ANY(%s) AND present AND feed_missing_since IS NOT NULL
            ORDER BY posting_key FOR UPDATE
        """, (source["id"], list(checks)))
        current = {}
        for row in rows:
            key = row["posting_key"]
            started, _ = checks[key]
            if row["exact_checked_at"] is not None and row["exact_checked_at"] >= started:
                continue
            if all(row[field] == candidates[key][field] for field in ("version", "feed_missing_since", "last_seen")):
                current[key] = checks[key]
        live = {key: posting for key, (_, posting) in current.items() if posting is not None}
        present, changed, _, _ = _save_postings(conn, source, list(live.values()))
        conn.execute("""UPDATE rolewatch_index.posting_presence SET last_seen=now(),feed_missing_since=NULL,feed_misses=0,
                            check_due_at=NULL
                        WHERE source_id=%s AND posting_key=ANY(%s)""", (source["id"], list(live)))
        closed, _ = close_absent(conn, source["id"], [], present, [posting["key"] for posting in live.values()],
                                 gone_keys=current.keys() - live.keys())
        conn.execute("""UPDATE rolewatch_index.posting_presence p SET exact_checked_at=c.at
                        FROM unnest(%s::text[],%s::timestamptz[]) AS c(key,at)
                        WHERE p.source_id=%s AND p.posting_key=c.key""",
                     (list(current), [started for started, _ in current.values()], source["id"]))
        _refresh_openings(conn, sorted(changed))
        return {"checked_live": len(live), "checked_closed": closed}

    return _write(save)[0]


def _record_step(conn, run, source, step, error, duration_ms, write_ms, *, count_failure=True):
    if count_failure and step["state"] != "complete":
        # A source paused for review keeps its cleared count, so a read that started before the pause and fails after
        # it cannot make it look failure-paused.
        paused = conn.execute("""UPDATE rolewatch_index.sources SET consecutive_failures=CASE
                                WHEN state='paused' AND consecutive_failures<%s THEN consecutive_failures
                                ELSE consecutive_failures+1 END,
                            state=CASE WHEN consecutive_failures+1>=%s THEN 'paused' ELSE state END,
                            updated_at=now() WHERE id=%s RETURNING consecutive_failures=%s AS paused""",
                              (SOURCE_FAILURE_LIMIT, SOURCE_FAILURE_LIMIT, source["id"], SOURCE_FAILURE_LIMIT)
                              ).fetchone()["paused"]
        if paused:
            event("index_source_paused", level="warn", reason=_paused_reason("repeated_failures", source["kind"], error))
    # Lock the run only to commit, so the worker keeps renewing its lease during a long write.
    check_crawl_claim(conn, run, lock=True)
    conn.execute("""INSERT INTO rolewatch_index.crawl_steps
                        (run_id,source_id,state,seen,new_openings,new_versions,closed,error,duration_ms,write_ms)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                 (run["id"], source["id"], step["state"], step["seen"], step["new_openings"], step["new_versions"],
                  step["closed"], error, duration_ms, write_ms))


def _completed(conn, source_id, through, seen):
    """Move a source's cursor to a read that finished through a time. A source paused for repeated failures keeps its
    count until its whole read finishes (_resume), since a change feed completes window by window."""
    conn.execute("""UPDATE rolewatch_index.sources SET last_complete_read=%s,last_yield=%s,
                        consecutive_failures=CASE WHEN state='paused' THEN consecutive_failures ELSE 0 END,
                        updated_at=now() WHERE id=%s""", (through, seen, source_id))


def _resume(conn, source_id):
    """Resume a source paused for repeated failures once a whole read finished. A source paused for review has no
    failures counted, so it stays paused."""
    conn.execute("""UPDATE rolewatch_index.sources SET consecutive_failures=0,state='active',updated_at=now()
                    WHERE id=%s AND state='paused' AND consecutive_failures>=%s""", (source_id, SOURCE_FAILURE_LIMIT))


@contextmanager
def _crawl_write_phase(source, phase):
    started = monotonic()
    try:
        yield
    finally:
        duration_ms = round((monotonic() - started) * 1000)
        if duration_ms >= SLOW_CRAWL_WRITE_MS:
            event("index_crawl_write_slow", level="warn", source_id=source["id"], kind=source["kind"],
                  stage=phase, duration_ms=duration_ms)


def _write(save):
    """Run a source's save in one transaction, again if it deadlocked. Returns its result and its time in ms.

    The crawl saves several sources at once, and two sources listing the same openings, such as a feed and an
    employer's board, can lock them in opposite orders. PostgreSQL then aborts one transaction, which saves again."""
    started = monotonic()
    for attempt in range(DEADLOCK_ATTEMPTS):
        try:
            with db(control=True) as conn:
                result = save(conn)
            return result, round((monotonic() - started) * 1000)
        except DeadlockDetected:
            if attempt == DEADLOCK_ATTEMPTS - 1:
                raise


def _board_presence(conn, source, started, complete):
    """Read the board's prior listings and the keys protected by a newer exact check under the source lock."""
    if source["kind"] != "workday":
        return (_listed_keys(conn, source["id"]) if complete else []), set()
    rows = conn.execute("""
        SELECT posting_key,present,exact_checked_at>=%(started)s AS protected
        FROM rolewatch_index.posting_presence
        WHERE source_id=%(id)s AND ((%(complete)s AND present) OR exact_checked_at>=%(started)s)
    """, {"id": source["id"], "started": started, "complete": complete}).fetchall()
    return ([row["posting_key"] for row in rows if complete and row["present"]],
            {row["posting_key"] for row in rows if row["protected"]})


def record_source_read(run, source, postings, *, complete, started=None, error=None, duration_ms=None, gone=(),
                       without_posting=(), retry=(), fetched=None, extractor_spec=None, extractor_drift=False,
                       extractor_revision=None, generation_deferred=False, extractor_terminal=False, stopped=False):
    """Save one source read of a crawl and its step in one transaction.

    started is when the read began, now when not given. A scheduled and a subset run can read one board at once, so
    a read that began before the read this board last saved is not saved: it would replace newer postings with
    older ones.
    gone holds the keys of postings whose own page the read found gone, and without_posting the listed pages it
    found no posting on, retry the new pages whose read failed in passing, and fetched the keys of the postings whose details it fetched. A stopped read ended as its
    run stopped, so it records no step and counts as no failure of its source."""
    write_started = monotonic()

    def save(conn):
        closed, held, skipped = 0, False, set(without_posting)
        protected = set()
        empty = {"seen": 0, "new_openings": 0, "new_versions": 0, "closed": 0, "feed_leads": 0, "new_sources": 0}
        if generation_deferred and not complete:
            # Another run may be generating this extractor. A failed or skipped attempt must not supersede it.
            step = {"state": "error", **empty}
            _record_step(conn, run, source, step, error, duration_ms, 0, count_failure=False)
            return {**step, "held_for_review": False}
        with _crawl_write_phase(source, "claim_source"):
            read = conn.execute("""UPDATE rolewatch_index.sources SET last_read_complete=%(complete)s,
                               read_started_at=COALESCE(%(started)s,clock_timestamp())
                               WHERE id=%(id)s AND state<>'retired' AND (kind<>'extracted' OR (
                                 state='active' AND read_started_at IS NOT DISTINCT FROM %(revision)s))
                                 AND (read_started_at IS NULL
                                                    OR read_started_at<COALESCE(%(started)s,clock_timestamp()))
                               RETURNING read_started_at,last_complete_read,pending_closure""",
                            {"started": started, "complete": complete, "id": source["id"],
                             "revision": extractor_revision}).fetchone()
        if not read:
            step = {"state": "complete", **empty}
            if not stopped:
                _record_step(conn, run, source, step, "Superseded by a newer read of this source", duration_ms,
                             round((monotonic() - write_started) * 1000))
            return {**step, "held_for_review": False}
        extracted_source = source.get("kind") == "extracted"
        if extracted_source:
            if extractor_drift:
                conn.execute("UPDATE rolewatch_index.extractors SET needs_generation=true WHERE source_id=%s",
                             (source["id"],))
            elif complete:
                conn.execute("""
                    UPDATE rolewatch_index.extractors SET spec=COALESCE(%s,spec),needs_generation=false
                    WHERE source_id=%s
                """, (Jsonb(extractor_spec) if extractor_spec else None, source["id"]))
            elif extractor_terminal:
                _pause(conn, source["id"], "extractor_unsupported")
        if source.get("aggregator"):
            with _crawl_write_phase(source, "save_leads"):
                keys, confirmed_gone = save_leads(conn, source["id"], postings, gone, fetched)
            # A gone lead's page stays skipped like any page without a posting, so no later read revives it.
            skipped = {*without_posting, *confirmed_gone}
            seen, counts = len(keys), Counter(new_openings=0, new_versions=0, feed_leads=0, new_sources=0)
        else:
            # Extractors already checked each missing detail before reporting it gone.
            listed, protected = _board_presence(conn, source, read["read_started_at"], complete and not extracted_source)
            accepted = [posting for posting in postings if posting["key"] not in protected] if protected else postings
            keys = [posting["key"] for posting in accepted]
            gone_keys = set(gone) - protected
            fresh = set(fetched) - protected if protected and fetched is not None else fetched
            with _crawl_write_phase(source, "save_postings"):
                present, changed, leads, counts = _save_postings(conn, source, accepted, fresh)
            counts["feed_leads"] = len(leads)
            with _crawl_write_phase(source, "close_absent"):
                listed, exact = _discovery_exact_presence(conn, source, listed)
                # A protected live posting still counts toward the size of the board for the mass-drop guard.
                preserved = _listed_openings(conn, source["id"], protected) if protected else set()
                closed, held = close_absent(conn, source["id"], listed, present | preserved,
                                            [*keys, *protected, *(exact - gone_keys)],
                                            gone_keys=gone_keys, complete_read=read if complete else None)
            if source["kind"] == "workday" and (gone_keys := sorted(gone_keys - set(keys))):
                prefix = ats_identity_key(posting_key("workday", source["url"], ""))
                conn.execute(f"""
                    WITH closed AS (UPDATE job_sources s SET on_board=false,last_check_present=false
                    FROM sources w JOIN rolewatch_index.sources i ON {SAME_BOARD}
                    JOIN jobs j ON j.workspace_id=w.workspace_id
                    WHERE i.id=%s AND w.watched AND j.duplicate_of IS NULL AND j.status=ANY(%s)
                      AND j.posting->>'key'=ANY(%s) AND s.on_board AND s.last_seen_at<=%s
                      AND (s.workspace_id,s.job_id,s.source_id)=(j.workspace_id,j.id,w.id)
                      AND NOT EXISTS (SELECT FROM unnest(j.identity_keys) k WHERE starts_with(k,%s)
                          AND k<>ALL(%s) AND k<>%s||regexp_replace(
                              regexp_replace(lower(j.url), '(/apply)?[?#].*|/apply$|/$', ''), '^.*/[^/]*_|^.*/', ''))
                    RETURNING s.workspace_id)
                    UPDATE inbox_revision SET revision=revision+1 WHERE workspace_id IN (SELECT workspace_id FROM closed)
                """, (source["id"], list(APPLICATION_STAGES), gone_keys, read["read_started_at"], prefix,
                      [ats_identity_key(key) for key in gone_keys], prefix))
            with _crawl_write_phase(source, "refresh_openings"):
                _refresh_openings(conn, sorted(changed))
            seen = len(present)
        _record_pages_without_posting(conn, source["id"], skipped - protected, keys, set(retry) - protected)
        if complete:
            if source.get("discovery_exact"):
                record_discovery_exact_checks(conn, source["id"], keys, retry, gone_keys)
            _completed(conn, source["id"], datetime.now(UTC), seen)
            _resume(conn, source["id"])
        step = {"state": "complete" if complete else "partial" if seen else "error", "seen": seen, **counts,
                "closed": closed}
        if stopped:
            # No step, so a run the worker's drain stopped reads the source again, reusing the details saved here.
            check_crawl_claim(conn, run, lock=True)
            return {**step, "held_for_review": held}
        if source.get("watched"):
            conn.execute("UPDATE rolewatch_index.sources SET last_watched_read=clock_timestamp() WHERE id=%s",
                         (source["id"],))
        with _crawl_write_phase(source, "record_step"):
            _record_step(conn, run, source, step, error, duration_ms, round((monotonic() - write_started) * 1000),
                         count_failure=not (extractor_drift or extractor_terminal))
        return {**step, "held_for_review": held, "extractor_specs_accepted": bool(extractor_spec and complete)}

    with _crawl_write_phase(source, "transaction"):
        step, write_ms = _write(save)
    return {**step, "write_ms": write_ms}


def record_changes(run, source, postings, removed_keys, through, read):
    """Save one batch of a change feed in its own transaction, and close the ads it reports removed.

    A whole listing (removed_keys None) is read in batches, and its last batch closes what the listing left out of
    what the source listed before it began. read carries one read across its batches: the keys listed before it, and
    the posting keys and openings it saved. It changes only once the batch is saved. A batch that reads through a
    time advances the source to it, unless its closures were held for review."""
    batch_keys = [posting["key"] for posting in postings]

    def save(conn):
        listed = read["listed"] if removed_keys is None and "listed" in read else (
            _listed_keys(conn, source["id"]) if removed_keys is None else None)
        with _crawl_write_phase(source, "save_postings"):
            present, changed, leads, counts = _save_postings(conn, source, postings)
        with _crawl_write_phase(source, "refresh_openings"):
            _refresh_openings(conn, sorted(changed))
        saved, keys = read.get("saved", set()) | present, read.get("keys", set()) | set(batch_keys)
        with _crawl_write_phase(source, "close_absent"):
            if removed_keys is None:
                closed, held = (close_absent(conn, source["id"], listed, saved, sorted(keys)) if through else (0, False))
            else:
                closed, held = close_removed(conn, source["id"], removed_keys, present, batch_keys)
        if through is not None and not held:
            count = conn.execute("""SELECT count(*) AS n FROM rolewatch_index.posting_presence
                                    WHERE source_id=%s AND present""", (source["id"],)).fetchone()["n"]
            _completed(conn, source["id"], through, count)
        check_crawl_claim(conn, run, lock=True)
        return {"listed": listed, "saved": saved, "keys": keys, "feed_leads": read.get("feed_leads", set()) | leads,
                "batch": {"seen": len(present), **counts, "closed": closed, "held_for_review": held}}

    with _crawl_write_phase(source, "transaction"):
        result, write_ms = _write(save)
    batch = result.pop("batch")
    if result["listed"] is None:
        del result["listed"]
    read.update(result)
    return {**batch, "write_ms": write_ms}


def record_change_step(run, source, totals, *, error=None, duration_ms=None):
    """Record a change feed's step once its batches are saved. As for a board, a read held for review is complete."""
    step = {**totals, "state": "complete" if error is None else "partial" if totals["seen"] else "error"}
    with db(control=True) as conn:
        if error is None:
            _resume(conn, source["id"])
        _record_step(conn, run, source, step, error, duration_ms, totals["write_ms"])
    return step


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


def needs_description_facts(facts: PostingFacts) -> bool:
    """Whether the current evidence leaves the mode or hiring area undetermined."""
    modes = {claim.value.mode for claim in facts.work_options.claims}
    # Eligibility combines location claims for the same work mode.
    placed_modes = {claim.value.mode for claim in facts.work_options.claims if claim.value.hiring_area}
    return not modes or None in modes or bool((modes & {"remote", "hybrid"}) - placed_modes)


# Use exact posting ownership if known. An alias alone has no authority when it reaches
# multiple open openings, as can happen when an operator reverses a merge.
WORKSPACE_OPENINGS = """
    SELECT j.workspace_id, j.id AS job_id, refs.opening_id FROM workspace_jobs j
    CROSS JOIN LATERAL (
        SELECT min(p.opening_id) AS opening_id FROM rolewatch_index.posting_presence p
        WHERE p.posting_key=j.posting_key HAVING count(DISTINCT p.opening_id)=1
    ) refs
    UNION ALL
    SELECT j.workspace_id,j.id,min(o.id) FROM workspace_jobs j
    JOIN rolewatch_index.openings o ON o.identity_keys && j.identity_keys AND o.state<>'merged'
    WHERE NOT EXISTS (SELECT FROM rolewatch_index.posting_presence p WHERE p.posting_key=j.posting_key)
    GROUP BY j.workspace_id,j.id HAVING count(*)=1
"""
DECIDED_OPENINGS = f"""
    WITH workspace_jobs AS (
        SELECT j.workspace_id,j.id,j.identity_keys,j.posting->>'key' AS posting_key FROM jobs j
        WHERE {DECIDED} AND {CANONICAL_JOB}
    )
    SELECT DISTINCT opening_id FROM ({WORKSPACE_OPENINGS}) matches
    JOIN rolewatch_index.openings o ON o.id=matches.opening_id AND o.state='open'
"""


def decided_openings(conn):
    return [row["opening_id"] for row in conn.execute(DECIDED_OPENINGS)]


def repair_split_links(conn, openings, job_ids, *, ranked_column=True):
    """Keep a workspace job with the exact posting that was returned to it by an index split."""
    # Migration 38 repairs those same links before migration 60 adds their ranking provenance.
    ranked = ",ranked" if ranked_column else ""
    moved_rank = ",x.ranked" if ranked_column else ""
    rank = ",bool_or(m.ranked)" if ranked_column else ""
    conflict = "DO UPDATE SET ranked=x.ranked OR EXCLUDED.ranked" if ranked_column else "DO NOTHING"
    rows = conn.execute(f"""
        WITH linked AS (
            SELECT DISTINCT x.workspace_id,x.job_id FROM index_job_openings x
            WHERE x.opening_id=ANY(%s) OR x.job_id=ANY(%s)
        ), native AS (
            SELECT j.workspace_id,j.id AS job_id,min(p.opening_id) AS opening_id FROM linked
            JOIN jobs j ON (j.workspace_id,j.id)=(linked.workspace_id,linked.job_id)
            JOIN rolewatch_index.posting_presence p ON p.posting_key=j.posting->>'key'
            JOIN rolewatch_index.openings o ON o.id=p.opening_id AND o.state='open'
            GROUP BY j.workspace_id,j.id HAVING count(DISTINCT p.opening_id)=1
        ), moved AS (
            DELETE FROM index_job_openings x USING native n,rolewatch_index.openings o
            WHERE (x.workspace_id,x.job_id)=(n.workspace_id,n.job_id)
              AND x.opening_id<>n.opening_id AND o.id=x.opening_id AND o.state='open'
            RETURNING x.workspace_id,x.job_id{moved_rank}
        ), relink AS (
            INSERT INTO index_job_openings AS x(workspace_id,job_id,opening_id{ranked})
            SELECT n.workspace_id,n.job_id,n.opening_id{rank} FROM native n JOIN moved m USING (workspace_id,job_id)
            GROUP BY n.workspace_id,n.job_id,n.opening_id
            ON CONFLICT (workspace_id,job_id,opening_id) {conflict}
        )
        SELECT DISTINCT job_id FROM moved
    """, (openings, job_ids))
    return {row["job_id"] for row in rows}


def watched_refresh_state(conn, started):
    rows = conn.execute(f"""
        SELECT i.id,
               i.state='active' AND
                   (i.last_watched_read IS NULL OR i.last_watched_read < LEAST(now()-interval '1 minute',%s)) AS due,
               i.state='paused' OR i.last_read_complete IS NOT TRUE AS failed
        FROM rolewatch_index.sources i WHERE EXISTS (SELECT FROM sources w WHERE w.watched AND {SAME_BOARD})
    """, (started,)).fetchall()
    return [row["id"] for row in rows if row["due"]], any(row["failed"] for row in rows if not row["due"])


def watched_applications(conn, source):
    """Use only the public paths of saved Workday applications to resolve listing IDs without URLs."""
    host = urlsplit(source["url"]).hostname
    urls = conn.execute(f"""
        SELECT DISTINCT j.url,j.posting->>'key' AS posting_key FROM sources w JOIN jobs j USING (workspace_id)
        JOIN rolewatch_index.sources i ON i.id=%(id)s AND {SAME_BOARD}
        WHERE w.watched
          AND j.duplicate_of IS NULL AND j.status=ANY(%(stages)s)
          AND j.url LIKE %(host)s
    """, {**source, "stages": list(APPLICATION_STAGES), "host": f"https://{host}/%"})
    return [(row["posting_key"], {"url": urlsplit(row["url"])._replace(query="", fragment="").geturl()})
            for row in urls if row["posting_key"] and public_url(row["url"])]


def watched_ads(conn):
    """Include every watched opening. Only a complete board read supplies repost evidence."""
    ads = conn.execute(f"""
        SELECT i.id AS source_id,i.read_started_at,o.id,o.current_version,v.posting,vt.body AS description_body
        FROM rolewatch_index.sources i
        LEFT JOIN rolewatch_index.posting_presence p ON p.source_id=i.id AND p.present
        LEFT JOIN rolewatch_index.openings o ON o.id=p.opening_id AND o.state='open'
        LEFT JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,p.version)
            AND i.state='active' AND i.last_read_complete AND i.pending_closure IS NULL
        {index_text.TEXT_JOIN}
        WHERE EXISTS (SELECT FROM sources w WHERE w.watched AND {SAME_BOARD})
        ORDER BY o.id
    """).fetchall()
    # A repost is told by its text (store.review_fingerprint).
    index_text.describe(conn, ads)
    watched = {ad["id"]: ad["current_version"] for ad in ads if ad["id"] is not None}
    listings, reposts = defaultdict(set), defaultdict(list)
    for ad in ads:
        if posting := ad["posting"]:
            urls = listings[ad["source_id"]]
            urls.add(posting["url"])
            reposts[ad["id"]].append((posting, urls, ad["source_id"], ad["read_started_at"]))
    return bool(ads), watched, reposts


def lock_watched_openings(conn, openings):
    return conn.execute(f"""
        SELECT p.opening_id,i.id AS source_id,CASE WHEN i.state='active' AND i.last_read_complete
                 AND i.pending_closure IS NULL THEN i.read_started_at END AS complete_read
        FROM sources w JOIN rolewatch_index.sources i ON {SAME_BOARD}
        JOIN rolewatch_index.posting_presence p ON p.source_id=i.id AND p.present
        WHERE w.watched AND p.opening_id=ANY(%s) ORDER BY w.id FOR SHARE OF w
    """, (openings,)).fetchall()


def retire_watched_sightings(conn):
    """Transfer historical sightings only after verified shared posting evidence."""
    return conn.execute(f"""
        UPDATE job_sources s SET on_board=false,last_check_present=false
        FROM jobs j JOIN sources w ON w.workspace_id=j.workspace_id
        JOIN rolewatch_index.sources i ON {SAME_BOARD} AND i.state='active' AND NOT i.aggregator
        JOIN rolewatch_index.posting_presence p ON p.source_id=i.id
        JOIN rolewatch_index.openings o ON o.id=p.opening_id
        WHERE (s.workspace_id,s.job_id,s.source_id)=(j.workspace_id,j.id,w.id)
          AND s.on_board AND w.watched AND p.feed_missing_since IS NULL
          AND ('ats:' || lower(p.posting_key))=ANY(j.identity_keys)
          AND NOT EXISTS (
              SELECT FROM rolewatch_index.posting_presence other
              WHERE other.posting_key=p.posting_key AND other.opening_id<>p.opening_id
          )
          AND (
              ({SAME_NATIVE_KEY} AND NOT p.present
                  AND i.last_read_complete AND i.read_started_at>s.last_seen_at)
              OR (p.present AND o.state='open' AND EXISTS (
                      SELECT FROM index_job_openings x WHERE (x.workspace_id,x.job_id,x.opening_id)=(j.workspace_id,j.id,o.id)
                  ) AND ({SAME_NATIVE_KEY} OR (
                      i.last_read_complete AND i.pending_closure IS NULL AND NOT EXISTS (
                          SELECT FROM rolewatch_index.posting_presence old
                          WHERE old.source_id=i.id AND old.posting_key=j.posting->>'key' AND old.present
                      )
                  )))
          )
    """).rowcount


def match_postings(conn, refs, *, lock=False):
    if not refs:
        return []
    ids, versions = zip(*refs)
    rows = conn.execute(f"""
        SELECT o.id,v.version,v.posting,vt.body AS description_body,{index_version.BOARD_FACTS_COLUMNS},
               -- Workspaces show the employer by its registry name, whichever board's spelling the posting has, and
               -- find it by its key, once dedup has signed this version; until then by its own company.
               COALESCE(e.name,v.posting->>'company') AS company,
               CASE WHEN o.signed_version=o.current_version THEN o.employer_key END AS employer_key,ARRAY(
            SELECT key FROM unnest(o.identity_keys) AS key
            WHERE key NOT LIKE 'feed-lead:%%' AND NOT EXISTS (
                SELECT FROM rolewatch_index.openings other WHERE other.id<>o.id AND other.state='open'
                  AND other.identity_keys @> ARRAY[key]
            )
        ) AS identity_keys
        FROM unnest(%(ids)s::bigint[],%(versions)s::text[]) WITH ORDINALITY wanted(id,version,position)
        JOIN rolewatch_index.openings o ON (o.id,o.current_version)=(wanted.id,wanted.version)
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(wanted.id,wanted.version)
        {index_text.TEXT_JOIN}
        {index_version.BOARD_FACTS_JOIN}
        LEFT JOIN rolewatch_index.employers e ON e.key=o.employer_key AND o.signed_version=o.current_version
        WHERE o.state='open' ORDER BY wanted.position
    """ + (" FOR SHARE OF o" if lock else ""), {"ids": list(ids), "versions": list(versions),
                                              "board_revision": index_version.BOARD_FACTS_REVISION}).fetchall()
    index_text.describe(conn, rows)
    return [{"id": row["id"], "version": row["version"], "identity_keys": row["identity_keys"],
             "posting": row["posting"] | {"company": row["company"], "employer_key": row["employer_key"],
                                          index_version.INDEX_BOARD_VERSION: row["version"],
                                          "board_facts": index_version.board_facts_of(row)}}
            for row in rows]


# Look up exactly the keys the two readers wrote. A cross product of steps and digests
# can scan every answer for a step.
MATCH_READS = """FROM (VALUES (%(step)s::text, {location}), (%(detail)s::text, {detail})) inputs(step_digest, read_digest)
    CROSS JOIN LATERAL (
        SELECT facts,saved_at FROM rolewatch_index.saved_facts f
        WHERE (f.step_digest,f.read_digest)=(inputs.step_digest,inputs.read_digest) LIMIT 1
    ) answer"""


def match_facts(conn, opening_ids, step_digests):
    """Use batch answers for complete listings. For a provisional source use only fresh
    requisition evidence. Its reads must never outlive the page as persistent location keys."""
    location, detail = step_digests
    rows = conn.execute(f"""
        SELECT o.id,v.version,{index_version.BOARD_FACTS_COLUMNS},reads.facts,reads.saved,
               b.location_digest IS NOT NULL AS batchable, verified.page->'posting'->'board_facts' AS verified_facts,
               verified.page->'silent' AS silent,
               array_remove(ARRAY[digests.location,digests.full],NULL) AS read_digests
        FROM unnest(%(ids)s::bigint[]) WITH ORDINALITY ranked(id,position)
        JOIN rolewatch_index.openings o ON o.id=ranked.id AND o.state='open'
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
        {index_version.BOARD_FACTS_JOIN} AND b.revision=%(board_revision)s
        LEFT JOIN rolewatch_index.workday_details verified
            ON b.location_digest IS NULL AND b.version=verified.version AND verified.expires_at>now()
        CROSS JOIN LATERAL (
            SELECT COALESCE(b.location_digest,verified.page->>'location_digest') AS location,
                   CASE WHEN b.location_digest IS NOT NULL OR b.version IS NULL THEN v.read_digest
                        ELSE verified.page->>'detail_digest' END AS full
        ) digests
        LEFT JOIN LATERAL (
            SELECT jsonb_object_agg(step_digest,facts) AS facts,
                   array_agg(saved_at ORDER BY step_digest,read_digest) AS saved
            {MATCH_READS.format(location="digests.location", detail="digests.full")}
        ) reads ON true
        ORDER BY ranked.position
    """, {"ids": list(opening_ids), "step": location, "detail": detail,
          "board_revision": index_version.BOARD_FACTS_REVISION})
    for row in rows:
        fields = row["verified_facts"]
        if fields is None:
            fields = index_version.board_facts_of(row)
        board = index_version.validate_facts(fields)
        # Before the board refresh reaches a version, only the posting itself can tell
        # whether an existing detail answer describes the full source.
        if row["board_posting"] is not None and workday.needs_detail(row["board_posting"], fields):
            yield row, board, {}
            continue
        saved = {step: facts for step, value in (row["facts"] or {}).items()
                 if (facts := index_version.saved_facts(value)) is not None}
        if row["silent"]:
            saved[location] = PostingFacts()
        yield row, board, saved


def unread_versions(conn, step_digest, limit=None):
    """Stream the first `limit` (all when None) of the open index's current versions with no saved read at the step:
    the ones a search ranked, most recently demanded first, then every one newest first, with whether each was
    demanded and the board facts that order the reads. A demanded version comes again in the second part; callers
    keep its first appearance. The board refresh publishes the read key with the labels.
    Until then screening can still read a version directly from its frozen payload.

    Read demand separately so a misestimate of the open versions cannot rescan read_demand for each opening.
    Sort the combined keys once. The ordered lookup adds board facts after the cut without sorting those facts."""
    unread = """o.state='open' AND b.revision=%(board_revision)s AND b.location_digest IS NOT NULL
                AND NOT EXISTS (SELECT FROM rolewatch_index.saved_facts f
                                WHERE f.step_digest=%(step)s AND f.read_digest=b.location_digest)"""
    with conn.cursor("unread_versions") as cursor:
        cursor.execute(f"""
            WITH picked AS (
                SELECT v.opening_id,v.version,b.location_digest,true AS demanded,d.demanded_at,NULL::timestamptz AS seen_at
                FROM rolewatch_index.read_demand d
                JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(d.opening_id,d.version)
                JOIN rolewatch_index.openings o ON o.id=v.opening_id AND o.current_version=v.version
                JOIN rolewatch_index.version_board_facts b ON (b.opening_id,b.version)=(v.opening_id,v.version)
                WHERE {unread}
                UNION ALL
                SELECT v.opening_id,v.version,b.location_digest,false,NULL,v.seen_at
                FROM rolewatch_index.openings o
                JOIN rolewatch_index.posting_versions v ON v.opening_id=o.id AND v.version=o.current_version
                JOIN rolewatch_index.version_board_facts b ON (b.opening_id,b.version)=(v.opening_id,v.version)
                WHERE {unread}
                ORDER BY demanded DESC,demanded_at DESC,seen_at DESC,opening_id DESC
                LIMIT %(limit)s
            )
            SELECT p.opening_id,p.version,p.location_digest,p.demanded,b.facts AS board_facts
            FROM picked p JOIN LATERAL (
                SELECT facts FROM rolewatch_index.version_board_facts b
                WHERE (b.opening_id,b.version)=(p.opening_id,p.version) LIMIT 1
            ) b ON true
            ORDER BY p.demanded DESC,p.demanded_at DESC,p.seen_at DESC,p.opening_id DESC
        """, {"step": step_digest, "limit": limit, "board_revision": index_version.BOARD_FACTS_REVISION})
        for row in cursor:
            yield row, PostingFacts.model_validate(row["board_facts"]) if row["board_facts"] is not None else None


def demand_reads(conn, versions, *, detail=()):
    """Prioritize versions a search ranked, including remote details still due after a location read.
    Acquire row locks in the same key order as the worker completing demand."""
    detail = set(detail)
    with conn.cursor() as cursor:
        cursor.executemany("""INSERT INTO rolewatch_index.read_demand (opening_id,version,detail_due) VALUES (%s,%s,%s)
                              ON CONFLICT (opening_id,version) DO UPDATE SET demanded_at=now(),
                                  detail_due=read_demand.detail_due OR EXCLUDED.detail_due""",
                           [(opening, version, (opening, version) in detail)
                            for opening, version in sorted(set(versions) | detail)])


def free_read_demand(conn, step_digest, detail_digest, limit):
    """Pick a bounded page before joining the current openings. Repeated ranking does not reset the free pass."""
    return conn.execute("""
        WITH page AS MATERIALIZED (
            SELECT opening_id,version,free_checked_at,detail_due FROM rolewatch_index.read_demand
            ORDER BY free_checked_at NULLS FIRST,opening_id,version
            LIMIT %(limit)s
        )
        SELECT p.opening_id,p.version,b.location_digest,v.version IS NOT NULL AS active,f.read_digest IS NOT NULL AS saved,
               p.detail_due AND NOT EXISTS (
                   SELECT FROM rolewatch_index.saved_facts
                   WHERE step_digest=%(detail)s AND read_digest=v.read_digest) AS detail_pending
        FROM page p
        LEFT JOIN rolewatch_index.openings o ON (o.id,o.current_version)=(p.opening_id,p.version) AND o.state='open'
        LEFT JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
        LEFT JOIN rolewatch_index.version_board_facts b ON (b.opening_id,b.version)=(v.opening_id,v.version)
        LEFT JOIN rolewatch_index.saved_facts f ON f.read_digest=b.location_digest AND f.step_digest=%(step)s
        WHERE p.free_checked_at IS NULL OR p.free_checked_at <= now() - interval '1 hour'
        ORDER BY p.free_checked_at NULLS FIRST,p.opening_id,p.version
    """, {"step": step_digest, "detail": detail_digest, "limit": limit}).fetchall()


def detail_read_demand(conn, detail, limit):
    """Rotate the selected versions to the back even if their paid detail read fails or shares another version's read."""
    rows = conn.execute(f"""
        WITH picked AS MATERIALIZED (
            SELECT d.opening_id,d.version,d.detail_selected_at
            FROM rolewatch_index.read_demand d
            JOIN rolewatch_index.openings o ON (o.id,o.current_version)=(d.opening_id,d.version) AND o.state='open'
            JOIN rolewatch_index.posting_versions v USING (opening_id,version)
            JOIN rolewatch_index.version_board_facts b USING (opening_id,version)
            WHERE d.detail_due AND b.revision=%(board_revision)s AND b.location_digest IS NOT NULL AND NOT EXISTS (
                SELECT FROM rolewatch_index.saved_facts WHERE read_digest=v.read_digest AND step_digest=%(detail)s)
            ORDER BY d.detail_selected_at NULLS FIRST,d.opening_id,d.version
            LIMIT %(limit)s
        ), locked AS MATERIALIZED (
            SELECT d.opening_id,d.version FROM picked
            JOIN rolewatch_index.read_demand d USING (opening_id,version)
            ORDER BY d.opening_id,d.version
            FOR UPDATE OF d
        ), marked AS (
            UPDATE rolewatch_index.read_demand d SET detail_selected_at=now() FROM locked
            WHERE (d.opening_id,d.version)=(locked.opening_id,locked.version)
            RETURNING d.opening_id,d.version
        )
        SELECT v.read_digest,jsonb_build_object('title',v.posting->'title') AS posting,vt.body AS description_body
        FROM marked JOIN picked USING (opening_id,version)
        JOIN rolewatch_index.posting_versions v USING (opening_id,version) {index_text.TEXT_JOIN}
        ORDER BY picked.detail_selected_at NULLS FIRST,picked.opening_id,picked.version
    """, {"detail": detail, "limit": limit, "board_revision": index_version.BOARD_FACTS_REVISION}).fetchall()
    return {row["read_digest"]: row["posting"] for row in index_text.describe(conn, rows)}


LOCATION_READS_SAVED = f"""SELECT array_agg(saved_at ORDER BY step_digest,read_digest)
    {MATCH_READS.format(location="b.location_digest", detail="v.read_digest")}"""


def finish_free_read_demand(conn, page, ready, step_digest, detail_digest, keys_revision):
    """Retire completed versions and cool down the rest of the page, in the matcher's lock order."""
    conn.execute(f"""
        WITH checked AS MATERIALIZED (
            SELECT d.opening_id,d.version,d.detail_due
            FROM unnest(%(ids)s::bigint[],%(versions)s::text[]) p(opening_id,version)
            JOIN rolewatch_index.read_demand d USING (opening_id,version)
            ORDER BY d.opening_id,d.version
            FOR UPDATE OF d
        ), done AS MATERIALIZED (
            SELECT d.opening_id,d.version FROM checked d
            LEFT JOIN rolewatch_index.openings o ON (o.id,o.current_version)=(d.opening_id,d.version) AND o.state='open'
            LEFT JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
            {index_version.BOARD_FACTS_JOIN}
            WHERE o.id IS NULL OR b.location_digest IS NULL OR (
                d.opening_id=ANY(%(ready)s) AND EXISTS (
                    SELECT FROM rolewatch_index.saved_facts WHERE step_digest=%(step)s AND read_digest=b.location_digest)
                AND (NOT d.detail_due OR EXISTS (
                    SELECT FROM rolewatch_index.saved_facts WHERE step_digest=%(detail)s AND read_digest=v.read_digest))
                AND EXISTS (
                    SELECT FROM rolewatch_index.location_keys k
                    WHERE (k.opening_id,k.version)=(v.opening_id,v.version) AND k.revision=%(keys_revision)s
                      AND k.reads_saved=({LOCATION_READS_SAVED})))
        ), removed AS (
            DELETE FROM rolewatch_index.read_demand d USING done
            WHERE (d.opening_id,d.version)=(done.opening_id,done.version)
        )
        UPDATE rolewatch_index.read_demand d
        SET free_checked_at=CASE WHEN d.opening_id=ANY(%(ready)s) THEN NULL ELSE now() END
        FROM checked
        WHERE (d.opening_id,d.version)=(checked.opening_id,checked.version)
          AND NOT EXISTS (SELECT FROM done WHERE (done.opening_id,done.version)=(d.opening_id,d.version))
    """, {"ids": [row["opening_id"] for row in page], "versions": [row["version"] for row in page],
          "ready": list(ready), "step": step_digest, "detail": detail_digest, "keys_revision": keys_revision})


def coverage_rows(conn, step_digest):
    """Stream each open current version's source kind and its saved read at the step, None when unread."""
    check_worker_stopping()
    # The report consumes the entire cursor, so let PostgreSQL plan for the full scan.
    conn.execute("SET LOCAL cursor_tuple_fraction = 1.0")
    with conn.cursor("coverage_rows") as cursor:
        cursor.execute("""
            SELECT s.kind,f.facts,b.revision=%s AND b.location_digest IS NULL AS on_demand
            FROM rolewatch_index.openings o
            JOIN rolewatch_index.posting_versions v ON v.opening_id=o.id AND v.version=o.current_version
            JOIN rolewatch_index.sources s ON s.id=v.source_id
            LEFT JOIN rolewatch_index.version_board_facts b USING (version,opening_id)
            LEFT JOIN rolewatch_index.saved_facts f ON f.step_digest=%s AND f.read_digest=b.location_digest
            WHERE o.state='open'
        """, (index_version.BOARD_FACTS_REVISION, step_digest))
        yield from cursor


def keys_due_versions(conn, step_digest, detail_digest, keys_revision, limit, opening_ids=None):
    """Stream the open index's current versions with a saved read at the step whose location keys are missing or no
    longer match their rules or saved location and detail reads, newest first."""
    scope = "o.id=ANY(%(ids)s) AND" if opening_ids is not None else ""
    with conn.cursor("keys_due_versions") as cursor:
        cursor.execute(f"""
            SELECT v.opening_id
            FROM rolewatch_index.openings o
            JOIN rolewatch_index.posting_versions v ON v.opening_id=o.id AND v.version=o.current_version
            JOIN rolewatch_index.version_board_facts b USING (version,opening_id)
            JOIN rolewatch_index.saved_facts f ON f.step_digest=%(step)s AND f.read_digest=b.location_digest
            WHERE o.state='open' AND b.revision=%(board_revision)s AND {scope} NOT EXISTS (
                SELECT FROM rolewatch_index.location_keys k
                WHERE (k.opening_id,k.version)=(v.opening_id,v.version) AND k.revision=%(keys_revision)s
                  AND k.reads_saved=({LOCATION_READS_SAVED}))
            ORDER BY v.seen_at DESC,v.opening_id DESC
            LIMIT %(limit)s
        """, {"step": step_digest, "detail": detail_digest, "keys_revision": keys_revision,
              "limit": limit, "ids": opening_ids, "board_revision": index_version.BOARD_FACTS_REVISION})
        yield from cursor


# Openings with reads newer than both the complete scan and the scan that wrote their own keys.
# Give PostgreSQL an index in either join order. @> finds keys for a new read via GIN. While a revision
# has few keys, ANY finds reads by primary key instead of scanning all saved facts for each key.
STALE_KEY_OPENINGS = """
    SELECT DISTINCT k.opening_id FROM rolewatch_index.saved_facts f
    JOIN rolewatch_index.location_keys k ON k.read_digests @> ARRAY[f.read_digest]
                                       AND f.read_digest=ANY(k.read_digests)
    WHERE f.step_digest=ANY(%(steps)s) AND f.saved_xid >= %(horizon)s
      AND k.revision=%(revision)s AND f.saved_xid >= k.snapshot_xmin
"""


class LocationKeys(NamedTuple):
    """A scan's keys and snapshot horizon. Only a complete scan advances the horizon for all rows."""
    scan_id: UUID
    horizon: str
    rows: list
    complete: bool


def start_location_keys_scan(conn):
    """Register a new facts scan as the only one that may publish. Commit this before the scan reads, so a scan that
    publishes before it read nothing this one cannot see. Until a first publish, the horizon holds every read stale."""
    scan_id = uuid4()
    conn.execute("""INSERT INTO rolewatch_index.location_keys_scan (scan_id,snapshot_xmin) VALUES (%s,'0')
                    ON CONFLICT (id) DO UPDATE SET scan_id=EXCLUDED.scan_id""", (scan_id,))
    return scan_id


def save_location_keys(conn, keys, revision):
    """Publish the latest scan. Each computed row holds every read saved before the scan's horizon."""
    if not conn.execute("""UPDATE rolewatch_index.location_keys_scan
                           SET snapshot_xmin=COALESCE(%s,snapshot_xmin)
                           WHERE scan_id=%s RETURNING 1""",
                        (keys.horizon if keys.complete else None, keys.scan_id)).fetchone():
        return False
    with conn.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO rolewatch_index.location_keys
                (opening_id,version,revision,read_digests,reads_saved,keys,confirmed,snapshot_xmin)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (opening_id,version) DO UPDATE SET revision=EXCLUDED.revision,
                read_digests=EXCLUDED.read_digests,reads_saved=EXCLUDED.reads_saved,keys=EXCLUDED.keys,
                confirmed=EXCLUDED.confirmed,snapshot_xmin=EXCLUDED.snapshot_xmin
        """, [(opening_id, version, revision, *rest, keys.horizon) for opening_id, version, *rest in keys.rows])
    return True


def prune_location_keys(conn):
    """Drop the keys of versions that are no longer an open opening's current version."""
    return conn.execute("""
        DELETE FROM rolewatch_index.location_keys k WHERE NOT EXISTS (
            SELECT FROM rolewatch_index.openings o WHERE (o.id,o.current_version)=(k.opening_id,k.version) AND o.state='open'
        )""").rowcount


def saved_reads(conn, step_digest, read_digests):
    """The given read digests that have a saved read at the step."""
    return {row["read_digest"] for row in conn.execute(
        "SELECT read_digest FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=ANY(%s)",
        (step_digest, read_digests))}


def counted_input_tokens(conn, step_digest, read_digests):
    """The provider's saved input count for each given read's request, None where it rejected the request."""
    return {row["read_digest"]: row["input_tokens"] for row in conn.execute(
        """SELECT read_digest,input_tokens FROM rolewatch_index.read_input_tokens
           WHERE step_digest=%s AND read_digest=ANY(%s)""", (step_digest, read_digests))}


def save_input_tokens(conn, step_digest, counts):
    conn.cursor().executemany("""INSERT INTO rolewatch_index.read_input_tokens (step_digest,read_digest,input_tokens)
                                 VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
                              [(step_digest, key, tokens) for key, tokens in counts.items()])


def postings_for_facts(conn, refs, *, active=False, board=False):
    """Each version's posting, keyed by (opening ID, version). With `board`, project the location reader input."""
    opening_ids, versions = zip(*refs)
    columns = (f"""jsonb_build_object('title',v.posting->'title','location',v.posting->'location') AS posting,
                {index_version.BOARD_FACTS_COLUMNS}""" if board else "v.posting")
    rows = conn.execute(f"""
        SELECT v.opening_id,v.version,vt.body AS description_body,{columns}
        FROM unnest(%(ids)s::bigint[],%(versions)s::text[]) ids(opening_id,version)
        JOIN rolewatch_index.posting_versions v USING (opening_id,version) {index_text.TEXT_JOIN}
        {index_version.BOARD_FACTS_JOIN if board else ""}
        JOIN rolewatch_index.openings o ON o.id=v.opening_id
        WHERE NOT %(active)s OR (o.current_version=v.version AND o.state='open')
    """, {"ids": list(opening_ids), "versions": list(versions), "active": active,
          "board_revision": index_version.BOARD_FACTS_REVISION}).fetchall()
    index_text.describe(conn, rows)
    return {(row["opening_id"], row["version"]): row["posting"] | (
        {"board_facts": index_version.board_facts_of(row)} if board else {}) for row in rows}


def save_coverage_scorecard(conn, sample, scorecard, crawl_run_id=None):
    conn.execute("""INSERT INTO rolewatch_index.coverage_scorecards (sample,crawl_run_id,scorecard)
                    VALUES (%s,%s,%s)""", (sample, crawl_run_id, Jsonb(scorecard)))


def last_coverage_scorecard(conn, sample):
    return conn.execute("""SELECT created_at FROM rolewatch_index.coverage_scorecards WHERE sample=%s
                           ORDER BY created_at DESC LIMIT 1""", (sample,)).fetchone()


def coverage_misses(conn, samples):
    """The misses of each sample's latest scorecard, in the samples' order."""
    latest = {row["sample"]: row["misses"] or [] for row in conn.execute("""
        SELECT DISTINCT ON (sample) sample, scorecard->'misses' AS misses FROM rolewatch_index.coverage_scorecards
        WHERE sample=ANY(%s) ORDER BY sample, created_at DESC""", (list(samples),))}
    return [miss for sample in samples for miss in latest.get(sample, ())]


# The active sources that list an employer's jobs: any active source holding an opening under its registry key, open
# or closed, so a board between openings still covers it. A board registered but not yet read covers it after its first
# read. Format it with the SQL that gives the key.
EMPLOYER_SOURCES = """
    SELECT DISTINCT i.id FROM rolewatch_index.openings o
    JOIN rolewatch_index.posting_presence p ON p.opening_id=o.id
    JOIN rolewatch_index.sources i ON i.id=p.source_id AND i.state='active'
    WHERE o.employer_key={} AND o.state<>'merged'"""


def uncovered_companies(conn):
    """Companies a workspace asked to cover that no active source lists, read across workspaces in a control transaction.

    A paused board does not count: the crawl no longer reads it, so discovery may find its replacement."""
    return [(row["key"], row["name"]) for row in conn.execute(f"""
        SELECT DISTINCT ON (c.key) c.key, c.name FROM covered_companies c
        JOIN rolewatch_control.workspaces w ON w.id=c.workspace_id AND w.blocked_at IS NULL
        WHERE NOT EXISTS ({EMPLOYER_SOURCES.format("c.key")})
        ORDER BY c.key, c.added_at""")]


def employers_waiting(conn):
    """Employer keys discovery looked up recently and retries only after their backoff."""
    return {row["employer_key"] for row in conn.execute(
        "SELECT employer_key FROM rolewatch_index.discovery_employers WHERE retry_at>now()")}


def record_employer_lookups(conn, employers, backoff_days):
    """Record one more lookup of each employer. The wait before the next one doubles with each lookup."""
    conn.cursor().executemany("""
        INSERT INTO rolewatch_index.discovery_employers (employer_key,employer,evidence,retry_at)
        VALUES (%(key)s,%(employer)s,%(url)s,now() + make_interval(days => %(first)s))
        ON CONFLICT (employer_key) DO UPDATE SET evidence=COALESCE(NULLIF(EXCLUDED.evidence,''),discovery_employers.evidence),
            attempts=discovery_employers.attempts+1,
            retry_at=now() + make_interval(days => least(%(first)s * 2 ^ discovery_employers.attempts, %(last)s)::int)
    """, [{**employer, "first": backoff_days[0], "last": backoff_days[1]} for employer in employers])


def employer_source_urls(conn):
    """Registered sources that publish employers' own postings, by board_identity. An aggregator's postings are only
    leads."""
    return {board_identity(row["kind"], row["url"]) for row in conn.execute("""
        SELECT kind,url FROM rolewatch_index.sources WHERE NOT aggregator
        AND (kind<>'extracted' OR last_complete_read IS NOT NULL)
    """)}


def saved_discovery_queries(conn, crawl, scope):
    return {row["query"] for row in conn.execute("""SELECT query FROM rolewatch_index.discovery_searches
                                                    WHERE crawl=%s AND scope=%s""", (crawl, scope))}


def save_discovery_search(conn, crawl, scope, query, urls, links, *, demand=None, parent=None, result_count=None):
    return conn.execute("""INSERT INTO rolewatch_index.discovery_searches
                            (crawl,query,scope,results,candidates,new_sources,source_ids,pending_links,
                             demand,result_urls,parent_search_id)
                            VALUES (%s,%s,%s,%s,0,0,'{}',%s,%s,%s,%s)
                            RETURNING id,scope,candidates,pending_links""",
                        (crawl, query, scope, len(urls) if result_count is None else result_count,
                         Jsonb({"urls": urls, "links": links}),
                         Jsonb(demand) if demand is not None else None, urls if demand is not None else None,
                         parent)).fetchone()


_DISCOVERY_READ_READY = """q.pending_links IS NULL AND NOT EXISTS (
                                      SELECT FROM rolewatch_index.sources s WHERE s.id=ANY(q.source_ids)
                                      AND s.state='active' AND NOT s.aggregator AND s.last_complete_read IS NULL
                                      AND (s.feed_read_at IS NULL OR s.feed_read_at < q.searched_at)
                                  ) AND NOT EXISTS (
                                      SELECT FROM rolewatch_index.discovery_exact_postings e
                                      JOIN rolewatch_index.sources s ON s.id=e.source_id
                                      WHERE e.search_id=q.id AND e.checked_at IS NULL AND s.state='active'
                                  )"""


def pending_discovery_cycles(conn, since):
    return conn.execute(f"""SELECT q.id,q.query,q.result_urls,q.source_ids,q.searched_at,q.agent_run_id,q.parent_search_id,
                                  COALESCE(q.demand,p.demand) AS demand,{_DISCOVERY_READ_READY} AS ready
        FROM rolewatch_index.discovery_searches q LEFT JOIN rolewatch_index.discovery_searches p ON p.id=q.parent_search_id
        WHERE q.searched_at>now()-%s AND q.verified_employers IS NULL
          AND (q.demand IS NOT NULL OR q.parent_search_id IS NOT NULL)
        ORDER BY q.id""", (since,)).fetchall()


def record_discovery_yield(conn, search_id, count):
    conn.execute("UPDATE rolewatch_index.discovery_searches SET verified_employers=%s WHERE id=%s", (count, search_id))


def discovery_cooled_groups(conn, since):
    return {row["key"] for row in conn.execute("""SELECT p.demand->>'key' AS key
        FROM rolewatch_index.discovery_searches p
        LEFT JOIN rolewatch_index.discovery_searches q ON q.parent_search_id=p.id
        WHERE p.searched_at>now()-%s AND p.demand IS NOT NULL
          AND p.verified_employers=0 AND (q.id IS NULL OR q.verified_employers=0)""", (since,))}


def discovery_groups_started(conn, label):
    return {row["key"] for row in conn.execute("""SELECT COALESCE(q.demand,p.demand)->>'key' AS key
               FROM rolewatch_index.discovery_searches q
               LEFT JOIN rolewatch_index.discovery_searches p ON p.id=q.parent_search_id
               WHERE q.crawl=%s AND (q.demand IS NOT NULL OR p.demand IS NOT NULL)""", (label,))}


def save_discovery_agent(conn, search_id, run_id):
    conn.execute("UPDATE rolewatch_index.discovery_searches SET agent_run_id=%s WHERE id=%s", (run_id, search_id))


def queue_discovery_exact(conn, leads):
    if leads:
        conn.execute("""INSERT INTO rolewatch_index.discovery_exact_postings(source_id,posting_key,search_id)
            SELECT s.id,e.posting_key,e.search_id
            FROM unnest(%s::text[],%s::bigint[],%s::text[],%s::text[])
                WITH ORDINALITY AS e(posting_key,search_id,board,identity,position)
            JOIN rolewatch_index.sources s ON s.kind='ashby' AND lower(s.url)=lower(e.board)
            WHERE s.state='active' AND NOT s.aggregator
            AND NOT EXISTS (SELECT FROM rolewatch_index.openings o
                            WHERE o.state='open' AND o.identity_keys @> ARRAY[e.identity])
            ORDER BY e.position ON CONFLICT DO NOTHING""", tuple(map(list, zip(*leads, strict=True))))


def discovery_exact_targets(conn, source_id, listed, limit):
    return conn.execute("""SELECT posting_key FROM rolewatch_index.discovery_exact_postings
        WHERE source_id=%s AND posting_key<>ALL(%s::text[])
        ORDER BY attempted_at NULLS FIRST,posting_key LIMIT %s""", (source_id, listed, limit)).fetchall()


def _discovery_exact_presence(conn, source, listed):
    """Feed omissions do not close requisitions that this board reads by exact page."""
    if not source.get("discovery_exact"):
        return listed, set()
    exact = {row["posting_key"] for row in conn.execute("""
        SELECT posting_key FROM rolewatch_index.discovery_exact_postings WHERE source_id=%s
    """, (source["id"],))}
    return set(listed) - exact, exact


def record_discovery_exact_checks(conn, source_id, keys, retry, gone):
    conn.execute("""UPDATE rolewatch_index.discovery_exact_postings
        SET checked_at=CASE WHEN posting_key=ANY(%s) THEN now() ELSE checked_at END,attempted_at=now()
        WHERE source_id=%s AND posting_key=ANY(%s)""", (keys, source_id, sorted(set(keys) | set(retry))))
    conn.execute("""DELETE FROM rolewatch_index.discovery_exact_postings
        WHERE source_id=%s AND posting_key=ANY(%s)""", (source_id, sorted(gone)))


def discovery_feedback(conn, cycle, url_keys, limit):
    # Read source-local posting presence first. Joining versions by their primary
    # key keeps the feedback read independent of the size of the shared index.
    recent = conn.execute(f"""WITH observed AS (
        SELECT p.opening_id FROM unnest(%s::bigint[]) a(source_id)
        JOIN rolewatch_index.sources s ON s.id=a.source_id AND NOT s.aggregator
        JOIN rolewatch_index.posting_presence p ON p.source_id=s.id AND p.present
        UNION SELECT p.opening_id FROM rolewatch_index.discovery_exact_postings e
        JOIN rolewatch_index.posting_presence p USING (source_id,posting_key)
        WHERE e.search_id=%s AND p.present
      )
        SELECT DISTINCT ON (o.employer_key) o.employer_key,v.posting->>'url' AS url
        FROM observed p JOIN rolewatch_index.openings o ON o.id=p.opening_id
        JOIN rolewatch_index.posting_versions v ON v.opening_id=o.id AND v.version=o.current_version
        {index_version.BOARD_FACTS_JOIN}
        WHERE o.state='open' AND o.first_seen>=%s AND o.role_key=%s AND o.employer_key IS NOT NULL AND EXISTS (
            SELECT FROM jsonb_array_elements(b.facts#>'{{work_options,claims}}') c
            CROSS JOIN LATERAL (SELECT c->'value' AS option) w
            WHERE NOT COALESCE((w.option->>'uncertain')::boolean,false)
              AND (cardinality(%s::text[])=0 OR w.option->>'mode'=ANY(%s::text[]))
              AND (w.option->>'hiring_area'='anywhere' OR w.option->'hiring_area' ? %s
                   OR (w.option->>'hiring_area' IS NULL AND w.option->>'mode' IN ('onsite','hybrid')
                       AND w.option->'worksite_countries' ? %s))
        )
        ORDER BY o.employer_key,o.id LIMIT %s""",
        (cycle["source_ids"], cycle["id"], cycle["searched_at"], cycle["demand"]["title"],
         cycle["demand"]["work_arrangements"], cycle["demand"]["work_arrangements"],
         cycle["demand"]["residence"], cycle["demand"]["residence"], limit)).fetchall()
    indexed = conn.execute("""SELECT identity_keys,state FROM rolewatch_index.openings
                            WHERE identity_keys && %s::text[] AND state IN ('open','closed')""",
                           (list(url_keys),)).fetchall() if url_keys else []
    return recent, indexed


def pending_discovery_searches(conn, *, new_only=False):
    # Retry validation for a week. Keep unread paid responses until they have been processed once.
    if not new_only:
        conn.execute("""UPDATE rolewatch_index.discovery_searches SET pending_links=NULL
                    WHERE pending_links ? 'boards' AND searched_at <= now() - %s""", (timedelta(days=7),))
    return conn.execute("""SELECT id,scope,candidates,pending_links FROM rolewatch_index.discovery_searches
                           WHERE pending_links IS NOT NULL AND (NOT %s OR pending_links ? 'urls') ORDER BY id""",
                        (new_only,)).fetchall()


def record_discovery_validation(conn, counts, retryable):
    conn.cursor().executemany("""UPDATE rolewatch_index.discovery_searches
                                 SET candidates=%s,pending_links=%s WHERE id=%s""",
                              [(count, Jsonb({"boards": retryable[search_id]}) if search_id in retryable else None,
                                search_id) for search_id, count in counts.items()])


def public_discovery_roles(conn, keys):
    return {row["role"] for row in conn.execute("""SELECT k.role FROM unnest(%s::text[]) k(role)
                                                   WHERE EXISTS (SELECT 1 FROM rolewatch_index.openings o
                                                                 WHERE o.role_key=k.role AND o.state<>'merged')""",
                                                (sorted(keys),))}


def recent_discovery_searches(conn, since, limit):
    return conn.execute("""SELECT q.query,q.results,q.candidates,q.new_sources,q.verified_employers,
                                  COALESCE(q.demand,p.demand)-'key' AS demand
                           FROM rolewatch_index.discovery_searches q
                           LEFT JOIN rolewatch_index.discovery_searches p ON p.id=q.parent_search_id
                           WHERE q.scope='demand' AND q.searched_at>now()-%s ORDER BY q.id DESC LIMIT %s""",
                        (since, limit)).fetchall()


def merge_repeat(conn, opening_id, into_id, method, evidence):
    """Merge an opening dedup found to repeat an older one, unless a board now lists both: dedup runs beside the
    crawls, and two openings one board lists at once are two roles. Returns whether it merged."""
    conn.execute("SELECT 1 FROM rolewatch_index.openings WHERE id IN (%s,%s) ORDER BY id FOR UPDATE",
                 (opening_id, into_id))
    if conn.execute("""SELECT EXISTS (SELECT FROM rolewatch_index.posting_presence a
                                      JOIN rolewatch_index.posting_presence b USING (source_id)
                                      WHERE a.opening_id=%s AND b.opening_id=%s AND a.present AND b.present)
                       AS shared""", (opening_id, into_id)).fetchone()["shared"]:
        return False
    return merge_openings(conn, opening_id, into_id, method, evidence)


def merge_openings(conn, opening_id, into_id, method, evidence):
    """Move a newer opening's postings, sources, and identity keys to an older opening. Returns whether it merged."""
    rows = conn.execute("""SELECT id,state,identity_keys FROM rolewatch_index.openings
                           WHERE id IN (%s,%s) ORDER BY id FOR UPDATE""", (opening_id, into_id)).fetchall()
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
    conn.execute("""UPDATE rolewatch_index.openings o SET
                        identity_keys=ARRAY(SELECT DISTINCT unnest(o.identity_keys || n.identity_keys) ORDER BY 1),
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
    """Show the latest live posting, or retain the last observation for a closed opening.

    Writers save several sources at once. Each locks the openings first, so it decides from the postings the other
    writers have committed, and two boards removing one opening at once cannot both leave it open."""
    if not opening_ids:
        return 0
    conn.execute("SELECT 1 FROM rolewatch_index.openings WHERE id=ANY(%s) ORDER BY id FOR UPDATE", (opening_ids,))
    rows = conn.execute("""
        WITH latest AS (
            SELECT DISTINCT ON (p.opening_id) p.opening_id,p.version,p.present,v.posting
            FROM rolewatch_index.posting_presence p
            JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
            JOIN rolewatch_index.sources s ON s.id=p.source_id
            WHERE p.opening_id=ANY(%s)
            -- An employer's own posting shows ahead of a feed ad for the same opening.
            ORDER BY p.opening_id,p.present DESC,(s.kind=ANY(%s)),p.last_seen DESC,p.version
        )
        UPDATE rolewatch_index.openings o SET
            current_version=COALESCE(latest.version,o.current_version),
            title=COALESCE(latest.posting->>'title',o.title),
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
    # A workspace job found from a returned posting follows it, so its state is that posting's opening's.
    conn.execute("""WITH moved AS (
                        DELETE FROM index_job_openings x USING jobs j
                        WHERE x.opening_id=%(into)s AND (j.workspace_id,j.id)=(x.workspace_id,x.job_id)
                          AND j.posting->>'key'=ANY(%(keys)s)
                        RETURNING x.workspace_id,x.job_id,x.ranked)
                    INSERT INTO index_job_openings AS x(workspace_id,job_id,opening_id,ranked)
                    SELECT workspace_id,job_id,%(opening)s,ranked FROM moved
                    ON CONFLICT (workspace_id,job_id,opening_id) DO UPDATE SET ranked=x.ranked OR EXCLUDED.ranked""",
                 {"into": into_id, "keys": merge["posting_keys"], "opening": opening_id})
    returned = {key for row in moved for key in _posting_keys(row["posting"])}
    held = [row["posting"] for row in conn.execute(
        "SELECT posting FROM rolewatch_index.posting_versions WHERE opening_id=%s", (into_id,))]
    kept = {key for posting in held for key in _posting_keys(posting)}
    # The older opening dates from its earliest remaining posting, so the postings of its other merges keep theirs.
    published = min(filter(None, (_published_at(posting.get("raw") or {}) for posting in held)), default=None)
    conn.execute("""UPDATE rolewatch_index.openings SET published_at=%s,identity_keys=ARRAY(
                        SELECT unnest(identity_keys) EXCEPT SELECT unnest(%s::text[]) ORDER BY 1) WHERE id=%s""",
                 (published, sorted((set(merge["keys_added"]) | returned) - kept), into_id))
    conn.execute("""UPDATE rolewatch_index.openings SET merged_into=NULL,
                        identity_keys=ARRAY(SELECT DISTINCT unnest(identity_keys || %s::text[]) ORDER BY 1)
                    WHERE id=%s""", (sorted(returned), opening_id))
    _refresh_openings(conn, [into_id, opening_id])
    conn.execute("UPDATE rolewatch_index.opening_merges SET reversed_at=now() WHERE id=%s", (merge["id"],))
    return True


def dedup_merges(conn):
    """Each merge an earlier dedup made that still stands, newest first, with the merged posting's latest version and
    the survivor's own latest posting, none another merge brought, in the fields dedup compares, each with the sources
    that list it now. A survivor merged on since has no posting here. Today's dedup records a "same" decision for every merge it makes, so only survivors
    holding a merge without one are rechecked, with all their merges: today's merges into them were compared
    against postings an earlier merge may have brought."""
    fields = """jsonb_build_object('board_facts',jsonb_build_object('work_options',work_options),
                'unread_posting',unread_posting,'kind',kind,'description_body',encode(description_body,'base64'),
                'posting',jsonb_build_object('title',v.posting->'title','company',v.posting->'company',
                                             'location',v.posting->'location'))"""
    merges = conn.execute(f"""
        SELECT m.opening_id,m.into_id,m.method,
               (SELECT {fields} FROM (SELECT v.posting,vt.body AS description_body,b.facts->'work_options' AS work_options,{_UNREAD_POSTING}
                    FROM rolewatch_index.posting_versions v {index_text.TEXT_JOIN}
                    {index_version.BOARD_FACTS_JOIN} JOIN rolewatch_index.sources s ON s.id=v.source_id
                    WHERE v.opening_id=m.into_id AND v.posting->>'key'=ANY(m.posting_keys)
                    ORDER BY v.seen_at DESC LIMIT 1) v) AS merged,
               (SELECT {fields} FROM (SELECT v.posting,vt.body AS description_body,b.facts->'work_options' AS work_options,{_UNREAD_POSTING}
                    FROM rolewatch_index.posting_versions v {index_text.TEXT_JOIN}
                    {index_version.BOARD_FACTS_JOIN} JOIN rolewatch_index.sources s ON s.id=v.source_id
                    WHERE v.opening_id=m.into_id AND NOT EXISTS (
                        SELECT 1 FROM rolewatch_index.opening_merges other
                        WHERE other.into_id=m.into_id AND other.reversed_at IS NULL
                          AND v.posting->>'key'=ANY(other.posting_keys))
                    ORDER BY v.seen_at DESC LIMIT 1) v) AS survivor,
               ARRAY(SELECT DISTINCT p.source_id FROM rolewatch_index.posting_presence p
                     WHERE p.opening_id=m.into_id AND p.present AND p.posting_key=ANY(m.posting_keys)) AS merged_sources,
               ARRAY(SELECT DISTINCT p.source_id FROM rolewatch_index.posting_presence p
                     WHERE p.opening_id=m.into_id AND p.present AND NOT EXISTS (
                         SELECT 1 FROM rolewatch_index.opening_merges other
                         WHERE other.into_id=m.into_id AND other.reversed_at IS NULL
                           AND p.posting_key=ANY(other.posting_keys))) AS survivor_sources
        FROM rolewatch_index.opening_merges m JOIN rolewatch_index.openings i ON i.id=m.into_id AND i.state<>'merged'
        WHERE m.reversed_at IS NULL AND m.method<>'identity_key' AND EXISTS (
            SELECT FROM rolewatch_index.opening_merges past
            WHERE past.into_id=m.into_id AND past.method<>'identity_key' AND NOT EXISTS (
                SELECT FROM rolewatch_index.dedup_decisions d
                WHERE (d.opening_id,d.other_id,d.verdict)=(past.opening_id,past.into_id,'same')))
        ORDER BY m.id DESC""").fetchall()
    sides = [side for merge in merges for side in (merge["merged"], merge["survivor"]) if side]
    for side in sides:
        side["description_body"] = side["description_body"] and b64decode(side["description_body"])
    index_text.describe(conn, sides)
    return merges


# The payload the board reader reads a version's work options from when the version saved none.
_UNREAD_POSTING = """CASE WHEN b.facts->'work_options' IS NULL THEN jsonb_build_object(
    'raw',v.posting->'raw','url',v.posting->'url','company',v.posting->'company') END AS unread_posting,s.kind"""


def unsigned_openings(conn, after, limit):
    """Openings whose current version dedup has not signed, after an ID, with the fields signing reads: the title,
    company and any employer name the payload states, the account its source is listed under, and the work
    options, or the payload the board reader reads them from when the version saved none. The batch is picked
    from openings alone first: joined straight to the versions, the planner misjudges how few rows match and reads
    every version for each batch."""
    return conn.execute(f"""
        WITH batch AS MATERIALIZED (
            SELECT id,current_version FROM rolewatch_index.openings
            WHERE signed_version IS DISTINCT FROM current_version AND state<>'merged' AND id>%s
            ORDER BY id LIMIT %s)
        SELECT o.id,o.current_version AS version,s.employer AS board_name,jsonb_build_object('work_options',b.facts->'work_options') AS board_facts,
               {_UNREAD_POSTING},
               jsonb_build_object('title',v.posting->'title','company',v.posting->'company',
                                  'raw',jsonb_strip_nulls(jsonb_build_object(
                                      'company_name',v.posting#>'{{raw,company_name}}','company',v.posting#>'{{raw,company}}'
                                  ))) AS posting
        FROM batch o
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
        {index_version.BOARD_FACTS_JOIN}
        JOIN rolewatch_index.sources s ON s.id=v.source_id
        ORDER BY o.id""", (after, limit)).fetchall()


def opening_descriptions(conn, opening_ids):
    """The start of each opening's current description, where a slug's spelling is looked for."""
    if not opening_ids:
        return {}
    return {row["id"]: (row["posting"].get("description") or "")[:employer_names.SPELLING_TEXT_CHARS] or None
            for row in index_text.describe(conn, conn.execute(f"""
        SELECT o.id,'{{}}'::jsonb AS posting,vt.body AS description_body FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
        {index_text.TEXT_JOIN}
        WHERE o.id=ANY(%s)""", (list(opening_ids),)))}


def sign_openings(conn, signatures):
    """Save each opening's keys for its current version. When an opening's employer or role key changes, it is compared
    again, and so are the newer openings under its new keys: dedup looks only from newer to older, and those were
    compared while this one stood under other keys."""
    changed = conn.execute("""
        WITH r AS (SELECT r.*,x.employer_key AS old_employer,x.role_key AS old_role
                   FROM jsonb_to_recordset(%s) AS r(id bigint,version text,employer_key text,role_key text,
                                                    cities text[],countries text[])
                   JOIN rolewatch_index.openings x ON x.id=r.id)
        UPDATE rolewatch_index.openings o
        SET employer_key=r.employer_key,role_key=r.role_key,city_keys=r.cities,country_keys=r.countries,
            signed_version=r.version,
            dedup_checked_at=CASE WHEN (r.old_employer,r.old_role) IS NOT DISTINCT FROM (r.employer_key,r.role_key)
                                  THEN o.dedup_checked_at END
        FROM r
        -- A version published while signing waits for the next pass rather than taking another's keys.
        WHERE o.id=r.id AND o.current_version=r.version
        RETURNING o.id,o.employer_key,o.role_key,
                  (r.old_employer,r.old_role) IS DISTINCT FROM (r.employer_key,r.role_key) AS changed""",
                           (Jsonb(signatures),)).fetchall()
    if moved := [{"id": row["id"], "employer_key": row["employer_key"], "role_key": row["role_key"]}
                 for row in changed if row["changed"] and row["employer_key"] is not None]:
        conn.execute("""
            UPDATE rolewatch_index.openings n SET dedup_checked_at=NULL
            FROM jsonb_to_recordset(%s) AS m(id bigint,employer_key text,role_key text)
            WHERE (n.employer_key,n.role_key)=(m.employer_key,m.role_key) AND n.id>m.id
              AND n.state<>'merged' AND n.dedup_checked_at IS NOT NULL""", (Jsonb(moved),))


# A merge the recheck of past merges reversed keeps the pair apart for good. Other verdicts judged the postings as they
# were, so a pair compared again after its keys change is decided afresh.
_KEPT_APART = "d.verdict='different' AND d.method LIKE 'recheck%%'"


def kept_apart(conn, opening_ids):
    """The pairs, newer opening first, that a reversed merge keeps apart, among those of the given newer openings."""
    return {(row["opening_id"], row["other_id"]) for row in conn.execute(
        f"SELECT opening_id,other_id FROM rolewatch_index.dedup_decisions d WHERE opening_id=ANY(%s) AND {_KEPT_APART}",
        (list(opening_ids),))}


def dedup_pending(conn, after, limit):
    """Signed openings dedup has not compared yet, after an ID, oldest first."""
    return [row["id"] for row in conn.execute("""
        SELECT id FROM rolewatch_index.openings
        WHERE dedup_checked_at IS NULL AND state<>'merged' AND role_key IS NOT NULL AND id>%s
        ORDER BY id LIMIT %s""", (after, limit))]


# Places agree when either side names none, both name cities and share one, or else they share a country.
_PLACES_AGREE = """(cardinality(n.city_keys)+cardinality(n.country_keys)=0
    OR cardinality(o.city_keys)+cardinality(o.country_keys)=0
    OR CASE WHEN cardinality(n.city_keys)>0 AND cardinality(o.city_keys)>0 THEN n.city_keys && o.city_keys
            ELSE n.country_keys && o.country_keys END)"""


def dedup_pairs(conn, opening_ids, closed_within):
    """Each opening's older openings of the same employer and role whose places agree, that are open, recently
    closed or not compared yet, and that no board lists beside it, at most DEDUP_PAIRS_PER_OPENING: same places first, then openings with no place,
    then the role's DEDUP_RECENT_OPENINGS newest openings. Only index lookups, so a role with thousands of
    openings in other cities costs no more than a small one."""
    # A board that lists both at once keeps them apart, and so does a merge the recheck reversed, so such openings
    # take no place in the budget.
    live = """o.state<>'merged' AND o.id<n.id AND (o.state='open' OR o.closed_at>now()-%(closed)s OR o.dedup_checked_at IS NULL)
        AND NOT EXISTS (SELECT FROM rolewatch_index.posting_presence p
                        WHERE p.opening_id=o.id AND p.present AND p.source_id=ANY(ns.sources))
        AND NOT EXISTS (SELECT FROM rolewatch_index.dedup_decisions d WHERE (d.opening_id,d.other_id)=(n.id,o.id)
                        AND """ + _KEPT_APART + ")"
    return [(row["new"], row["old"]) for row in conn.execute(f"""
        SELECT n.id AS new,o.id AS old FROM rolewatch_index.openings n
        CROSS JOIN LATERAL (SELECT ARRAY(SELECT source_id FROM rolewatch_index.posting_presence
                                         WHERE opening_id=n.id AND present) AS sources) ns
        CROSS JOIN LATERAL (
            SELECT c.id FROM (
                (SELECT o.id,0 AS rank FROM rolewatch_index.openings o
                 WHERE (o.employer_key,o.role_key,COALESCE(o.city_keys[1],''),COALESCE(o.country_keys[1],''))
                       =(n.employer_key,n.role_key,COALESCE(n.city_keys[1],''),COALESCE(n.country_keys[1],''))
                   AND (o.city_keys,o.country_keys)=(n.city_keys,n.country_keys) AND {live} ORDER BY o.id DESC LIMIT %(pairs)s)
                UNION ALL
                (SELECT o.id,1 FROM rolewatch_index.openings o
                 WHERE (o.employer_key,o.role_key,COALESCE(o.city_keys[1],''),COALESCE(o.country_keys[1],''))
                       =(n.employer_key,n.role_key,'','') AND (o.city_keys,o.country_keys)=('{{}}','{{}}')
                   AND cardinality(n.city_keys)+cardinality(n.country_keys)>0 AND {live} ORDER BY o.id DESC LIMIT %(pairs)s)
                UNION ALL
                (SELECT o.id,2 FROM (
                    SELECT o.id,o.city_keys,o.country_keys FROM rolewatch_index.openings o
                    WHERE (o.employer_key,o.role_key)=(n.employer_key,n.role_key) AND {live}
                    ORDER BY o.id DESC LIMIT %(recent)s) o
                 WHERE {_PLACES_AGREE})
            ) c GROUP BY c.id ORDER BY min(c.rank),c.id DESC LIMIT %(pairs)s
        ) o
        WHERE n.id=ANY(%(ids)s) AND n.employer_key IS NOT NULL AND n.role_key<>''
        ORDER BY n.id,o.id""", {"closed": closed_within, "pairs": DEDUP_PAIRS_PER_OPENING,
                                "recent": DEDUP_RECENT_OPENINGS, "ids": list(opening_ids)})]


def dedup_postings(conn, opening_ids):
    """The fields dedup compares from each opening's current posting, with the sources that list it now."""
    rows = conn.execute(f"""
        SELECT o.id,jsonb_build_object('work_options',b.facts->'work_options') AS board_facts,
               {_UNREAD_POSTING},
               jsonb_build_object('title',v.posting->'title','company',COALESCE(to_jsonb(e.name),v.posting->'company'),
                                  'location',v.posting->'location') AS posting,vt.body AS description_body,
               ARRAY(SELECT DISTINCT source_id FROM rolewatch_index.posting_presence
                     WHERE opening_id=o.id AND present ORDER BY 1) AS sources
        FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
        {index_text.TEXT_JOIN}
        {index_version.BOARD_FACTS_JOIN}
        JOIN rolewatch_index.sources s ON s.id=v.source_id
        LEFT JOIN rolewatch_index.employers e ON e.key=o.employer_key
        WHERE o.id=ANY(%s)""", (list(opening_ids),)).fetchall()
    return index_text.describe(conn, rows)


def record_dedup_decisions(conn, opening_id, decisions):
    """Save the verdict dedup reached on each pair, with its method and evidence."""
    if decisions:
        conn.execute("""
            INSERT INTO rolewatch_index.dedup_decisions (opening_id,other_id,verdict,method,evidence)
            SELECT %s,other_id,verdict,method,evidence
            FROM jsonb_to_recordset(%s) AS r(other_id bigint,verdict text,method text,evidence jsonb)
            ON CONFLICT (opening_id,other_id) DO UPDATE
            SET verdict=EXCLUDED.verdict,method=EXCLUDED.method,evidence=EXCLUDED.evidence,decided_at=now()""",
                     (opening_id, Jsonb([{"other_id": other, "verdict": verdict, "method": evidence["method"],
                                          "evidence": {k: v for k, v in evidence.items() if k != "method"}}
                                         for other, verdict, evidence in decisions])))


def mark_dedup_checked(conn, opening_ids):
    conn.execute("UPDATE rolewatch_index.openings SET dedup_checked_at=now() WHERE id=ANY(%s)", (list(opening_ids),))
