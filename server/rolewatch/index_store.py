"""Writing what crawls read to the shared job index: postings, versions, leads, closures and board facts."""
import re
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, UTC
from itertools import batched
from time import monotonic
from urllib.error import HTTPError

from psycopg.errors import DeadlockDetected
from psycopg.types.json import Jsonb

from .boards import FEEDS, ats_lead, is_jobgether_repost_board, workday
from . import content_hash, description_facts, index_text, index_version
from .index_text import MAX_DESCRIPTION_CHARS
from .job_store import WORKDAY_PAGE, identity_keys, request_workday_pages, revise_inboxes
from .store import check_worker_stopping, db
from .telemetry import error_detail, event
from .discovery_store import discovery_exact_presence, record_discovery_exact_checks
from .index_openings import LAST_SEEN, merge_openings, page_identity_keys, posting_identity_keys, published_time, refresh_openings
from .index_sources import SOURCE_FAILURE_LIMIT, check_crawl_claim, register_source

# A read that would close more than this share of a source's open openings closes none.
MAX_CLOSURE_SHARE = 0.5
FEED_MISSES_TO_CLOSE = 3  # Daily dataset files in a row that leave a posting out close it (Pedro, 2026-12-11).
# While at least this many active boards of a kind, and half of them, fail, its platform is down. Failures then never add
# up to a pause, and a paused board that fails its retry resumes, so all are read at the first crawl after it recovers.
# The alert in stops.py fires at a tenth, but that few can also be boards that closed, which should still pause.
PLATFORM_DOWN_BOARDS = 10
# The pause, the retry a day later and one weekly retry: a board still gone then has been gone for over a week.
SOURCE_RETIRE_FAILURES = SOURCE_FAILURE_LIMIT + 2
DEADLOCK_ATTEMPTS = 3
SLOW_CRAWL_WRITE_MS = 5_000
NEW_OPENING_LOCK = 111923  # Seeds the advisory lock ids of the identity keys a new opening claims.
BOARD_FACTS_PAGE = 1000
LISTED_LEAD_WINDOW = timedelta(days=7)
# A listed lead's date is saved again once it is this old, not at every read.
LEAD_SEEN_AGAIN = timedelta(days=3)
# Leads unseen this long are deleted. Source discovery reads the current ones.
LEAD_RETENTION = timedelta(days=30)
# A listed page without a posting is checked again on its refresh turn. One unchecked this long is no longer listed.
PAGE_WITHOUT_POSTING_RETENTION = timedelta(days=30)


def known_postings(conn, source):
    """The saved fields a detail reader needs to reuse a listing or check its expiry, by posting key."""
    if source.get("aggregator"):
        # Every read saves the leads it lists, so an older lead is no longer listed.
        rows = conn.execute("""
            SELECT key,valid_through FROM rolewatch_index.leads WHERE source_id=%s AND last_seen>now()-%s
        """, (source["id"], LISTED_LEAD_WINDOW))
        return {row["key"]: {"key": row["key"], "raw": {"jobPosting": {"validThrough": row["valid_through"]}}}
                for row in rows}
    jsonld, known = source.get("kind") == "jsonld", {}
    for row in index_text.describe(conn, conn.execute("""
        SELECT p.posting_key AS key,v.posting FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.posting_versions v ON v.id=p.version_id
        WHERE p.source_id=%s AND p.present
    """, (source["id"],))):
        posting = row["posting"]
        expiry = ((posting.get("raw") or {}).get("jobPosting") or {}).get("validThrough") if jsonld else None
        known[row["key"]] = {"key": row["key"], "url": posting.get("url"), "title": posting.get("title"),
                             "raw": {"jobPosting": {"validThrough": expiry}}}
    return known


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
    candidates = index_text.describe(conn, conn.execute("""
        SELECT o.id,o.identity_keys,v.posting
        FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_presence p ON p.opening_id=o.id
        JOIN rolewatch_index.posting_versions v ON v.id=p.version_id
        JOIN rolewatch_index.sources s ON s.id=p.source_id
        WHERE o.id=ANY(%s) AND o.identity_keys && %s AND o.state<>'merged' AND p.present AND (s.kind=ANY(%s))<>%s
        ORDER BY o.id FOR UPDATE OF o
    """, (ids, lookup, list(FEEDS), feed)))
    field = "url" if feed else "application_url"
    page_keys = set(page_keys)
    matches = {row["id"]: row for row in candidates
               if page_keys.intersection(page_identity_keys(row["posting"], row["posting"].get(field)))}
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
    page = page_identity_keys(posting, posting.get("application_url") if feed else posting["url"])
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


def upsert_posting(conn, source_id, posting, *, version, facts, seen_at=None, revisions=None):
    """Store a posting as a version of the opening its identity keys resolve to. seen_at is when a daily dataset saw
    it; without it, our own read saw it now. A sighting settles a closure candidate.

    A feed ad and the employer posting it links to share one opening, whichever is read first. The ad stands for the
    opening until the employer's board lists it. If both already have openings, the ad's merges with the board's, so
    the link stays reversible like any merge. An ad whose opening an employer posting already holds stays there."""
    keys = sorted(posting_identity_keys(posting))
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
        shared = set(duplicate["identity_keys"]) & set(keys) or page_identity_keys(
            posting, posting.get("application_url") if feed else posting["url"])
        merge_openings(conn, duplicate["id"], opening["id"], "identity_key", {"keys": sorted(shared)}, revisions=revisions)
    published = published_time(posting.get("raw") or {})
    new_opening = opening is None
    if new_opening:
        opening = conn.execute("""
            INSERT INTO rolewatch_index.openings (identity_keys,title,current_version_id,published_at)
            VALUES (%s,%s,nextval('rolewatch_index.posting_versions_id_seq'),%s) RETURNING id,current_version_id
        """, (keys, posting["title"], published)).fetchone()
        version_id, stored = opening["current_version_id"], None
    else:
        stored = conn.execute("""SELECT id,trimmed FROM rolewatch_index.posting_versions
                                 WHERE (version,opening_id)=(decode(%s,'hex'),%s)""", (version, opening["id"])).fetchone()
        version_id = stored and stored["id"]
    new_version = stored is None or stored["trimmed"] is not None
    if new_version:
        # The new or matched opening is already locked, so no other writer saves this version meanwhile. Retention
        # trims a closed opening's text; seen again, the posting has it back.
        description, = index_text.save(conn, [posting["description"]])
        location = location_digest(posting, facts)
        version_id = conn.execute("""
            INSERT INTO rolewatch_index.posting_versions
                (id,opening_id,source_id,version,posting,facts,description_digest,location_digest,read_digest,embedding_key)
            VALUES (COALESCE(%(id)s,nextval('rolewatch_index.posting_versions_id_seq')),%(opening)s,%(source)s,
                    decode(%(version)s,'hex'),%(posting)s,%(facts)s,%(description)s,decode(%(location)s,'hex'),
                    decode(%(read)s,'hex'),decode(%(embedding)s,'hex'))
            ON CONFLICT (id) DO UPDATE SET posting=EXCLUDED.posting,facts=EXCLUDED.facts,trimmed=NULL,
                description_digest=EXCLUDED.description_digest,location_digest=EXCLUDED.location_digest
            RETURNING id
        """, {"id": version_id, "opening": opening["id"], "source": source_id, "version": version,
              "posting": index_text.pack(conn, index_text.POSTING, {k: v for k, v in posting.items() if k != "description"}),
              "facts": index_text.pack(conn, index_text.FACTS, facts), "description": description, "location": location,
              "read": description_facts.read_key(posting), "embedding": index_version.embedding_key(posting)}).fetchone()["id"]
    conn.execute("""INSERT INTO rolewatch_index.posting_presence AS p
                        (source_id,posting_key,opening_id,version_id,last_seen,feed_first_seen,read_first_seen,feed_owned)
                    VALUES (%(source)s,%(key)s,%(opening)s,%(version)s,COALESCE(%(seen)s::timestamptz,now()),
                            %(seen)s::timestamptz,CASE WHEN %(seen)s::timestamptz IS NULL THEN now() END,
                            %(seen)s::timestamptz IS NOT NULL)
                    ON CONFLICT (source_id,posting_key) DO UPDATE
                    SET opening_id=EXCLUDED.opening_id,present=true,last_seen=GREATEST(p.last_seen,EXCLUDED.last_seen),
                        version_id=EXCLUDED.version_id,feed_missing_since=NULL,feed_misses=0,check_due_at=NULL,
                        feed_first_seen=COALESCE(p.feed_first_seen,EXCLUDED.feed_first_seen),
                        read_first_seen=COALESCE(p.read_first_seen,EXCLUDED.read_first_seen),
                        feed_owned=p.feed_owned AND EXCLUDED.feed_owned""",
                 {"source": source_id, "key": posting["key"], "opening": opening["id"], "version": version_id,
                  "seen": seen_at})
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


def close_absent(conn, source_id, listed_keys, present_ids, read_keys, *, revisions, gone_keys=(), complete_read=None):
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
    closed = f"present=false,last_seen={LAST_SEEN},feed_missing_since=NULL,feed_misses=0,check_due_at=NULL"
    if listed_keys and not held:
        conn.execute(f"""UPDATE rolewatch_index.posting_presence p SET {closed} FROM rolewatch_index.sources s
                         WHERE s.id=p.source_id AND p.source_id=%s AND p.present AND NOT (p.posting_key=ANY(%s))""",
                     (source_id, read_keys))
    else:
        conn.execute(f"""UPDATE rolewatch_index.posting_presence p SET {closed} FROM rolewatch_index.sources s
                         WHERE s.id=p.source_id AND p.source_id=%s AND p.posting_key=ANY(%s)""", (source_id, gone_keys))
        absent = set()
    affected = sorted(absent | gone)
    return refresh_openings(conn, affected, revisions=revisions), held


def _pause(conn, source_id):
    # A pause for review clears the failure count, so the retry of failure-paused sources leaves it alone.
    kind = conn.execute("""UPDATE rolewatch_index.sources SET state='paused',consecutive_failures=0,updated_at=now()
                           WHERE id=%s RETURNING kind""", (source_id,)).fetchone()["kind"]
    event("index_source_paused", level="warn", reason=_paused_reason("mass_closure_held", kind))


def _paused_reason(reason, kind, error=None):
    """The alert names the source's kind and its error class, so the digest says what stopped and why. Tens of sources
    can pause in a day, so it counts them per kind and error rather than listing each one."""
    cause = f" ({str(error).split(':', 1)[0]})" if error else ""
    return f"{reason}: {kind}{cause}"


def close_removed(conn, source_id, removed_keys, present_ids, read_keys, *, revisions):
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
    return close_absent(conn, source_id, [], present_ids, read_keys, gone_keys=removed, revisions=revisions)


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
        saved.update(row["key"] for row in conn.execute(
            "SELECT key FROM rolewatch_index.leads WHERE source_id=%s AND key=ANY(%s)", (source_id, reused)))
        conn.execute("""UPDATE rolewatch_index.leads SET last_seen=now()
                        WHERE source_id=%s AND key=ANY(%s) AND last_seen<now()-%s""", (source_id, reused, LEAD_SEEN_AGAIN))
    conn.execute("DELETE FROM rolewatch_index.leads WHERE source_id=%s AND (last_seen<now()-%s OR key=ANY(%s))",
                 (source_id, LEAD_RETENTION, list(gone)))
    return list(saved - gone), gone


_HOST = re.compile(r"https://([^/?#:]+)")


def posting_hosts(conn):
    """One open posting URL for each host the index's openings are published on."""
    # Streamed, since every open posting is decoded for its URL.
    hosts = {}
    with conn.cursor(name="posting_hosts") as cursor:
        cursor.execute("""SELECT v.posting FROM rolewatch_index.openings o
                          JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
                          WHERE o.state='open'""")
        for rows in batched(cursor, 1000):
            for row in index_text.describe(conn, rows):
                url = row["posting"].get("url") or ""
                if host := _HOST.match(url):
                    hosts.setdefault(host[1].lower(), url)
    return [{"host": host, "url": url} for host, url in sorted(hosts.items())]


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
    current = index_version.current_listing("%(key)s", "%(version)s")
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
        request = conn.execute(f"""
            WITH claimed AS (
                UPDATE rolewatch_index.workday_details SET due_at=now()+interval '2 minutes'
                WHERE version=(SELECT version FROM rolewatch_index.workday_details
                               WHERE due_at<=now() ORDER BY due_at LIMIT 1 FOR UPDATE SKIP LOCKED)
                RETURNING version,due_at
            )
            SELECT c.version,c.due_at,v.posting FROM claimed c
            LEFT JOIN LATERAL ({listing} LIMIT 1) v ON true
        """).fetchone()
        return request and index_text.describe(conn, [request])[0]


def finish_workday_detail(request, detail=None, *, throttled=None):
    """Only the current lease can publish. Waiting for a lane spends no attempt."""
    page = None
    if detail is not None:
        fields = {k: detail[k] for k in ("location", "location_evidence", "description", "board_facts")}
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


def activate_board_facts_reader():
    with db(control=True) as conn:
        changed = conn.execute("""INSERT INTO rolewatch_index.board_facts_reader (revision) VALUES (%s)
                        ON CONFLICT (singleton) DO UPDATE SET revision=EXCLUDED.revision,read_through=0
                        WHERE board_facts_reader.revision IS DISTINCT FROM EXCLUDED.revision""",
                               (index_version.BOARD_FACTS_REVISION,))
        if changed.rowcount:
            # Public pages include the board reader's projection and its read keys.
            conn.execute("DELETE FROM rolewatch_index.workday_details WHERE page IS NOT NULL")


def board_facts_due(conn):
    return conn.execute("SELECT 1 FROM rolewatch_index.board_facts_reader WHERE revision=%s AND read_through IS NOT NULL",
                        (index_version.BOARD_FACTS_REVISION,)).fetchone() is not None


def refresh_board_facts():
    """After the reader changed, read every version again from its saved posting, in the order they were saved, and save
    the facts that differ. A pass cut short resumes at the version it reached, and a version saved meanwhile already has
    this reader's facts. Returns how many versions it read and how many changed."""
    read = changed = 0
    while True:
        check_worker_stopping()
        with db(control=True) as conn:
            # The lock keeps a newer reader from activating before this page is saved.
            reader = conn.execute("""SELECT read_through FROM rolewatch_index.board_facts_reader
                                     WHERE revision=%s AND read_through IS NOT NULL FOR UPDATE""",
                                  (index_version.BOARD_FACTS_REVISION,)).fetchone()
            if reader is None:
                return read, changed
            rows = index_text.describe(conn, conn.execute("""
                SELECT v.id,v.facts AS board_facts,v.posting,s.kind FROM rolewatch_index.posting_versions v
                JOIN rolewatch_index.sources s ON s.id=v.source_id
                WHERE v.id>%s AND v.trimmed IS NULL ORDER BY v.id LIMIT %s
            """, (reader["read_through"], BOARD_FACTS_PAGE)))
            differ = {row["id"]: facts for row in rows
                      if (facts := index_version.read_board_facts(row["kind"], row["posting"])) != row["board_facts"]}
            if differ:
                _replace_board_facts(conn, differ)
            conn.execute("UPDATE rolewatch_index.board_facts_reader SET read_through=%s",
                         (rows[-1]["id"] if rows else None,))
        read += len(rows)
        changed += len(differ)


def _replace_board_facts(conn, facts_by_version):
    # The lock keeps retention from trimming a version between this read of its text and the new facts.
    rows = conn.execute(f"""
        SELECT v.id,v.posting,vt.body AS description_body FROM rolewatch_index.posting_versions v {index_text.TEXT_JOIN}
        WHERE v.id=ANY(%s) AND v.trimmed IS NULL ORDER BY v.id FOR UPDATE OF v
    """, (list(facts_by_version),))
    conn.cursor().executemany("""UPDATE rolewatch_index.posting_versions SET facts=%s,location_digest=decode(%s,'hex')
                                 WHERE id=%s""",
                              [(index_text.pack(conn, index_text.FACTS, facts := facts_by_version[row["id"]]),
                                location_digest(row["posting"], facts), row["id"])
                               for row in index_text.describe(conn, rows)])  # The location read key covers the description.


def _seen_versions(conn, source, postings, versions):
    """The openings of the listed postings saved at the version just read, by posting key."""
    return {row["posting_key"]: row["opening_id"] for row in conn.execute(f"""
        SELECT p.posting_key,p.opening_id,{index_version.VERSION} AS version FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.openings o ON o.id=p.opening_id AND o.state='open'
        LEFT JOIN rolewatch_index.posting_versions v ON v.id=p.version_id AND v.trimmed IS NULL
        WHERE p.source_id=%s AND p.present AND p.posting_key=ANY(%s)""", (source["id"], list(postings)))
            if versions.get(row["posting_key"], row["version"]) == row["version"]}


def _save_postings(conn, source, postings, fetched=None, seen_at=None, *, revisions, complete=False):
    """Save a read's postings. Returns the openings they belong to now, the ones to refresh, their leads, and the
    counts for the step. fetched names the fresh details on a read that can reuse stored postings.
    None means this source returned full postings directly. A complete read dates its unchanged postings afterwards
    (_date_sightings).

    A posting the source already lists at this version on an open opening is only seen again, so its sighting is all
    that changes, since most of a crawl's postings are unchanged.
    A feed ad that links a supported board registers that board. The openings an employer's board already publishes
    for the feed's ads are its leads."""
    kind = source["kind"]
    counts, feed = Counter(new_openings=0, new_versions=0, new_sources=0), kind in FEEDS
    keys = [posting["key"] for posting in postings]
    # A version is the publisher's posting, so it stays the same whatever the index stores of it.
    versions = {posting["key"]: index_version.posting_version(kind, posting) for posting in postings
                if fetched is None or posting["key"] in fetched}
    # The index keeps the text screening reads, so its read keys and stored text agree.
    postings = [{**posting, "description": (posting.get("description") or "")[:MAX_DESCRIPTION_CHARS]}
                for posting in postings]
    seen_again = _seen_versions(conn, source, {posting["key"]: posting for posting in postings}, versions)
    _seen_again(conn, source["id"], seen_again, seen_at, fetched, complete=complete)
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
                                                       seen_at=seen_at and seen_at.get(posting["key"]), revisions=revisions)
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
        JOIN rolewatch_index.openings o ON o.id=p.opening_id AND o.current_version_id<>p.version_id
        WHERE p.source_id=%s AND p.posting_key=ANY(%s)""", (source["id"], list(seen_again)))}
    return present, present - (set(seen_again.values()) - saved - shown_elsewhere), leads, counts


def _seen_again(conn, source_id, seen_keys, seen_at=None, fetched=None, *, complete=False):
    """Refresh the sightings of a source's postings already saved at their version.
    seen_at maps a key to when a daily dataset saw it; a key it lacks was seen by our own read now. A sighting settles
    a closure candidate. Our read takes a dataset's posting over only when it read the details itself, as fetched
    names them like in _save_postings: one that reused the saved posting leaves its content to the dataset. A complete
    read writes only the postings something other than the date changes for."""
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
                    WHERE p.source_id=%s AND p.posting_key=s.key AND (NOT %s OR s.detail OR p.read_first_seen IS NULL
                        OR p.feed_owned AND s.read OR p.feed_missing_since IS NOT NULL)""",
                 (keys, times, read, detail, source_id, complete))


def _date_sightings(conn, source_id, keys):
    """Date the postings a complete read listed: with one date for the source when the read found everything the source
    still lists, and one by one when a posting it left out stays open, held for a later read or seen by a newer check."""
    if not conn.execute("""UPDATE rolewatch_index.sources s SET seen_through=now()
                           WHERE id=%s AND NOT EXISTS (SELECT FROM rolewatch_index.posting_presence p
                               WHERE p.source_id=s.id AND p.present AND NOT (p.posting_key=ANY(%s)))""",
                        (source_id, keys)).rowcount:
        conn.execute("""UPDATE rolewatch_index.posting_presence SET last_seen=now()
                        WHERE source_id=%s AND posting_key=ANY(%s) AND present""", (source_id, keys))


def save_feed_rows(source, postings, seen_at):
    """Save a daily dataset's rows for one site as sightings of the site's own postings. Returns the counts.

    seen_at maps each posting key to when the dataset saw it. A sighting older than what the index last saw of a
    posting changes nothing, and so does one of a posting files left out that is no newer than the last file that
    read the site. A newer one replaces the content of a posting our own reads saved, since scheduled reads leave the
    sites the dataset covers, and reopens with its content a posting only the dataset closed;
    mark_feed_candidates reopens those the file lists without usable content. The rows save in one transaction, again if it deadlocked, and lock the postings they compare against, so a
    closure our read commits meanwhile wins over an older sighting. A site retired meanwhile, as a case twin, saves
    nothing: its board's other spelling gets the next file's rows."""
    def save(conn, revisions):
        if not _lock_unretired(conn, source["id"]):
            return {"seen": 0, "skipped": len(postings), "new_openings": 0, "new_versions": 0, "new_sources": 0}
        held = {row["posting_key"]: row for row in conn.execute(f"""
            SELECT p.posting_key,p.present,p.feed_misses,{LAST_SEEN} AS last_seen,s.feed_read_at
            FROM rolewatch_index.posting_presence p JOIN rolewatch_index.sources s ON s.id=p.source_id
            WHERE p.source_id=%s AND p.posting_key=ANY(%s) ORDER BY p.posting_key FOR UPDATE OF p""",
            (source["id"], [posting["key"] for posting in postings]))}

        def is_fresh(row, seen):
            # Misses count only from files newer than this sighting's, as an older file imported by hand.
            return (row["present"] or row["feed_misses"]) and seen > row["last_seen"] and not (
                row["feed_misses"] and row["feed_read_at"] and seen <= row["feed_read_at"])

        fresh = [posting for posting in postings if (row := held.get(posting["key"])) is None
                 or is_fresh(row, seen_at[posting["key"]])]
        present, changed, _, counts = _save_postings(conn, source, fresh, seen_at=seen_at, revisions=revisions)
        refresh_openings(conn, sorted(changed), revisions=revisions)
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
    present = conn.execute(f"""
        SELECT p.posting_key,{LAST_SEEN} AS last_seen,p.feed_missing_since,v.posting
        FROM rolewatch_index.posting_presence p JOIN rolewatch_index.sources s ON s.id=p.source_id
        JOIN rolewatch_index.posting_versions v ON v.id=p.version_id
        WHERE p.source_id=%s AND p.present""", (source_id,)).fetchall()
    unlisted = index_text.describe(conn, (row for row in present if row["last_seen"] < snapshot_at
                                          and row["posting_key"] not in listed))
    missing = [row for row in unlisted if not listed.intersection(identity_keys({"url": row["posting"].get("url")}))]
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
        WHERE v.id=p.version_id AND v.trimmed IS NULL
          AND p.source_id=%s AND NOT p.present AND p.feed_misses>0 AND p.posting_key=ANY(%s) RETURNING p.opening_id""",
        (snapshot_at, source_id, list(listed)))]
    # A posting the file lists only by its URL, under another key, was seen: its misses are no longer in a row.
    conn.execute("""UPDATE rolewatch_index.posting_presence SET feed_missing_since=NULL,feed_misses=0,check_due_at=NULL
                    WHERE source_id=%s AND present AND feed_misses>0 AND NOT (posting_key=ANY(%s))""",
                 (source_id, [row["posting_key"] for row in missing]))
    closing = [row["opening_id"] for row in conn.execute(f"""
        UPDATE rolewatch_index.posting_presence p
        SET feed_missing_since=COALESCE(feed_missing_since,%(snapshot)s),feed_misses=feed_misses+1,last_seen={LAST_SEEN},
            present=feed_misses+1<%(misses)s,check_due_at=CASE WHEN feed_misses+1<%(misses)s THEN check_due_at END
        FROM rolewatch_index.sources s
        WHERE s.id=p.source_id AND source_id=%(source)s AND posting_key=ANY(%(keys)s) AND present AND {LAST_SEEN}<%(snapshot)s
        RETURNING opening_id,present""", {"snapshot": snapshot_at, "misses": FEED_MISSES_TO_CLOSE, "source": source_id,
                                          "keys": [row["posting_key"] for row in missing]}) if not row["present"]]
    conn.execute("UPDATE rolewatch_index.sources SET feed_read_at=%s WHERE id=%s", (read_at, source_id))
    # The candidates were read without locks: a closure our own check committed meanwhile, or a sighting, wins.
    return {"new_candidates": sum(row["feed_missing_since"] is None for row in missing),
            "feed_closed": refresh_openings(conn, sorted(set(closing + reopening))), "feed_reopened": len(reopening)}


def request_closure_checks(conn, opening_ids=None):
    """Make the closure candidates of these openings due an on-demand check, or, when none are given, those of the
    openings in an inbox. Returns how many became due."""
    inbox = "SELECT opening_id FROM jobs WHERE status='Not applied yet'"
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
    rows = conn.execute("""
        SELECT p.posting_key,p.version_id,p.feed_missing_since,p.last_seen,v.posting
        FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.posting_versions v ON v.id=p.version_id
        WHERE p.source_id=%s AND p.posting_key=ANY(%s) AND p.present
          AND p.feed_missing_since IS NOT NULL AND p.check_due_at IS NOT NULL
        ORDER BY p.check_due_at,p.posting_key""", (source_id, posting_keys)).fetchall()
    return [row | {"url": row.pop("posting").get("url")} for row in index_text.describe(conn, rows)]


def _lock_unretired(conn, source_id):
    """Hold a source against retirement while a save writes to it. Returns False when it is retired already: a retired
    source is never read again, so a sighting saved to it would keep its opening open for good."""
    return conn.execute("SELECT 1 FROM rolewatch_index.sources WHERE id=%s AND state<>'retired' FOR SHARE",
                        (source_id,)).fetchone() is not None


def record_closure_checks(source, candidates, checks):
    """Save page checks for postings still in the same missing-feed episode at the same version."""
    def save(conn, revisions):
        if not _lock_unretired(conn, source["id"]):
            return {}
        rows = conn.execute("""
            SELECT posting_key,version_id,feed_missing_since,last_seen,exact_checked_at FROM rolewatch_index.posting_presence
            WHERE source_id=%s AND posting_key=ANY(%s) AND present AND feed_missing_since IS NOT NULL
            ORDER BY posting_key FOR UPDATE
        """, (source["id"], list(checks)))
        current = {}
        for row in rows:
            key = row["posting_key"]
            started, _ = checks[key]
            if row["exact_checked_at"] is not None and row["exact_checked_at"] >= started:
                continue
            if all(row[field] == candidates[key][field] for field in ("version_id", "feed_missing_since", "last_seen")):
                current[key] = checks[key]
        live = {key: posting for key, (_, posting) in current.items() if posting is not None}
        present, changed, _, _ = _save_postings(conn, source, list(live.values()), revisions=revisions)
        conn.execute("""UPDATE rolewatch_index.posting_presence SET last_seen=now(),feed_missing_since=NULL,feed_misses=0,
                            check_due_at=NULL
                        WHERE source_id=%s AND posting_key=ANY(%s)""", (source["id"], list(live)))
        closed, _ = close_absent(conn, source["id"], [], present, [posting["key"] for posting in live.values()],
                                 gone_keys=current.keys() - live.keys(), revisions=revisions)
        conn.execute("""UPDATE rolewatch_index.posting_presence p SET exact_checked_at=c.at
                        FROM unnest(%s::text[],%s::timestamptz[]) AS c(key,at)
                        WHERE p.source_id=%s AND p.posting_key=c.key""",
                     (list(current), [started for started, _ in current.values()], source["id"]))
        refresh_openings(conn, sorted(changed), revisions=revisions)
        return {"checked_live": len(live), "checked_closed": closed}

    return _write(save)[0]


def _platform_down(conn, kind):
    return conn.execute("""SELECT count(*) FILTER (WHERE consecutive_failures>0)>=greatest(%s,count(*)/2.0) AS down
                           FROM rolewatch_index.sources WHERE kind=%s AND state='active'""",
                        (PLATFORM_DOWN_BOARDS, kind)).fetchone()["down"]


def _record_step(conn, run, source, step, error, duration_ms, write_ms, *, board_gone=False, revisions=None):
    if step["state"] != "complete":
        # A source paused for review keeps its cleared count, so a read that started before the pause and fails after
        # it cannot make it look failure-paused.
        failures = conn.execute("""UPDATE rolewatch_index.sources SET consecutive_failures=CASE
                                WHEN state='paused' AND consecutive_failures<%s THEN consecutive_failures
                                ELSE consecutive_failures+1 END,updated_at=now()
                            WHERE id=%s RETURNING consecutive_failures""", (SOURCE_FAILURE_LIMIT, source["id"])
                                ).fetchone()["consecutive_failures"]
        if failures >= SOURCE_FAILURE_LIMIT:
            state = "paused"
            if _platform_down(conn, source["kind"]):
                state, failures = "active", SOURCE_FAILURE_LIMIT - 1
            conn.execute("UPDATE rolewatch_index.sources SET state=%s,consecutive_failures=%s WHERE id=%s",
                         (state, failures, source["id"]))
        if failures == SOURCE_FAILURE_LIMIT:
            event("index_source_paused", level="warn", reason=_paused_reason("repeated_failures", source["kind"], error))
        elif board_gone and failures >= SOURCE_RETIRE_FAILURES:
            step = {**step, "closed": step["closed"] + _retire(conn, source, revisions=revisions)}
    # Lock the run only to commit, so a long write never holds it while the source's postings save.
    check_crawl_claim(conn, run, lock=True)
    conn.execute("""INSERT INTO rolewatch_index.crawl_steps
                        (run_id,source_id,state,seen,new_openings,new_versions,closed,error,duration_ms,write_ms)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                 (run["id"], source["id"], step["state"], step["seen"], step["new_openings"], step["new_versions"],
                  step["closed"], error, duration_ms, write_ms))


def _retire(conn, source, *, revisions):
    """Stop reading a board its provider still answers as gone on the retries after its pause, and close what it
    listed, which no read would close otherwise. A retired source is never read again. Returns the count closed."""
    keys = [row["posting_key"] for row in conn.execute(
        "SELECT posting_key FROM rolewatch_index.posting_presence WHERE source_id=%s AND present", (source["id"],))]
    closed, _ = close_absent(conn, source["id"], [], set(), [], gone_keys=keys, revisions=revisions)
    # No read is newer than infinity, so a read another run began before this one saves nothing either.
    conn.execute("""UPDATE rolewatch_index.sources SET state='retired',read_started_at='infinity',updated_at=now()
                    WHERE id=%s""", (source["id"],))
    event("index_source_retired", level="warn", reason=f"board_gone: {source['kind']}")
    return closed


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
                revisions = set()
                result = save(conn, revisions)
                revise_inboxes(conn, revisions)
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


def record_source_read(run, board):
    """Save the read and its step atomically. A newer read supersedes an older one of the same source."""
    source, postings, complete = board.source, board.postings, board.complete
    fetched = board.fetched.keys() if board.fetched is not None else None
    failure = board.failure
    error = error_detail(failure) if failure is not None else None
    # A feed answering gone means our URL is stale, so it says nothing about the ads.
    board_gone = (not (postings or board.gone) and source["kind"] not in FEEDS
                  and isinstance(failure, HTTPError) and failure.code in (404, 410))
    write_started = monotonic()

    def save(conn, revisions):
        closed, held, skipped = 0, False, board.without_posting.copy()
        protected = set()
        empty = {"seen": 0, "new_openings": 0, "new_versions": 0, "closed": 0, "feed_leads": 0, "new_sources": 0}
        with _crawl_write_phase(source, "claim_source"):
            read = conn.execute("""UPDATE rolewatch_index.sources SET last_read_complete=%(complete)s,
                               read_started_at=COALESCE(%(started)s,clock_timestamp())
                               WHERE id=%(id)s AND state<>'retired' AND (read_started_at IS NULL
                                                    OR read_started_at<COALESCE(%(started)s,clock_timestamp()))
                               RETURNING read_started_at,last_complete_read,pending_closure""",
                            {"started": board.started, "complete": complete, "id": source["id"]}).fetchone()
        if not read:
            step = {"state": "complete", **empty}
            if not board.stopped:
                _record_step(conn, run, source, step, "Superseded by a newer read of this source", board.duration_ms,
                             round((monotonic() - write_started) * 1000))
            return {**step, "held_for_review": False}
        if source.get("aggregator"):
            with _crawl_write_phase(source, "save_leads"):
                keys, confirmed_gone = save_leads(conn, source["id"], postings, board.gone, fetched)
            # A gone lead's page stays skipped like any page without a posting, so no later read revives it.
            skipped = board.without_posting | confirmed_gone
            seen, counts = len(keys), Counter(new_openings=0, new_versions=0, feed_leads=0, new_sources=0)
        else:
            listed, protected = _board_presence(conn, source, read["read_started_at"], complete)
            accepted = [posting for posting in postings if posting["key"] not in protected] if protected else postings
            keys = [posting["key"] for posting in accepted]
            gone_keys = board.gone - protected
            fresh = set(fetched) - protected if protected and fetched is not None else fetched
            with _crawl_write_phase(source, "save_postings"):
                present, changed, leads, counts = _save_postings(conn, source, accepted, fresh, revisions=revisions,
                                                                 complete=complete)
            counts["feed_leads"] = len(leads)
            with _crawl_write_phase(source, "close_absent"):
                listed, exact = discovery_exact_presence(conn, source, listed)
                # A protected live posting still counts toward the size of the board for the mass-drop guard.
                preserved = _listed_openings(conn, source["id"], protected) if protected else set()
                closed, held = close_absent(conn, source["id"], listed, present | preserved,
                                            [*keys, *protected, *(exact - gone_keys)],
                                            gone_keys=gone_keys, complete_read=read if complete else None,
                                            revisions=revisions)
                if complete:
                    _date_sightings(conn, source["id"], keys)
            with _crawl_write_phase(source, "refresh_openings"):
                refresh_openings(conn, sorted(changed), revisions=revisions)
            seen = len(present)
        _record_pages_without_posting(conn, source["id"], skipped - protected, keys, board.retry - protected)
        if complete:
            if source.get("discovery_exact"):
                record_discovery_exact_checks(conn, source["id"], keys, board.retry, gone_keys)
            _completed(conn, source["id"], datetime.now(UTC), seen)
            _resume(conn, source["id"])
        step = {"state": "complete" if complete else "partial" if seen else "error", "seen": seen, **counts,
                "closed": closed}
        if board.stopped:
            # No step, so a run the worker's drain stopped reads the source again, reusing the details saved here.
            check_crawl_claim(conn, run, lock=True)
            return {**step, "held_for_review": held}
        with _crawl_write_phase(source, "record_step"):
            _record_step(conn, run, source, step, error, board.duration_ms, round((monotonic() - write_started) * 1000),
                         board_gone=board_gone, revisions=revisions)
        return {**step, "held_for_review": held}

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

    def save(conn, revisions):
        listed = read["listed"] if removed_keys is None and "listed" in read else (
            _listed_keys(conn, source["id"]) if removed_keys is None else None)
        with _crawl_write_phase(source, "save_postings"):
            present, changed, leads, counts = _save_postings(conn, source, postings, revisions=revisions)
        with _crawl_write_phase(source, "refresh_openings"):
            refresh_openings(conn, sorted(changed), revisions=revisions)
        saved, keys = read.get("saved", set()) | present, read.get("keys", set()) | set(batch_keys)
        with _crawl_write_phase(source, "close_absent"):
            if removed_keys is None:
                closed, held = (close_absent(conn, source["id"], listed, saved, sorted(keys),
                                            revisions=revisions) if through else (0, False))
            else:
                closed, held = close_removed(conn, source["id"], removed_keys, present, batch_keys, revisions=revisions)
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
