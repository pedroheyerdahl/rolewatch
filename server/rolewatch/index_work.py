"""What screening and matching ask of the index: matched postings, reads on demand, and location keys."""
import json
from typing import NamedTuple
from uuid import NAMESPACE_OID, UUID, uuid4, uuid5

from psycopg.errors import LockNotAvailable

from . import index_text, index_version
from .description_facts import with_title_level
from .posting_facts import PostingFacts
from .queues import DECIDED
from .telemetry import event


def decided_openings(conn):
    return [row["opening_id"] for row in conn.execute(f"""
        SELECT j.opening_id FROM jobs j JOIN rolewatch_index.openings o ON o.id=j.opening_id
        WHERE {DECIDED} AND o.state='open'""")]


# The open openings of a covered company `c`: the ones queues.COVERS keeps on a board.
COMPANY_OPENINGS = """
    SELECT o.id FROM rolewatch_index.openings o WHERE o.employer_key=c.key AND o.state='open'
    UNION SELECT o.id FROM rolewatch_index.posting_presence p
    JOIN rolewatch_index.openings o ON o.id=p.opening_id AND o.state='open'
    WHERE p.source_id=c.source_id AND p.present"""


def covered_openings(conn, workspace, excluded):
    """The open openings of the companies a workspace covers, the newest first. Needs control access."""
    return [row["id"] for row in conn.execute(f"""
        SELECT DISTINCT o.id FROM covered_companies c CROSS JOIN LATERAL ({COMPANY_OPENINGS}) o
        WHERE c.workspace_id=%s AND o.id<>ALL(%s::bigint[]) ORDER BY o.id DESC""", (workspace, list(excluded)))]


def match_postings(conn, refs, *, lock=False):
    if not refs:
        return []
    ids, versions = zip(*refs)
    # Crawl writers lock by opening ID. Restore ranking order after taking the same locks.
    order = "o.id FOR SHARE OF o" if lock else "wanted.position"
    rows = conn.execute(f"""
        SELECT o.id,wanted.position,v.id AS version_id,{index_version.VERSION} AS version,v.posting,v.facts AS board_facts,
               vt.body AS description_body,
               -- Workspaces show the employer by its registry name, whichever board's spelling the posting has, and
               -- find it by its key, once dedup has signed this version; until then by its own company.
               e.name AS employer,CASE WHEN o.signed_version_id=o.current_version_id THEN o.employer_key END AS employer_key
        FROM unnest(%(ids)s::bigint[],%(versions)s::bigint[]) WITH ORDINALITY wanted(id,version_id,position)
        JOIN rolewatch_index.openings o ON (o.id,o.current_version_id)=(wanted.id,wanted.version_id)
        JOIN rolewatch_index.posting_versions v ON v.id=wanted.version_id
        {index_text.TEXT_JOIN}
        LEFT JOIN rolewatch_index.employers e ON e.key=o.employer_key AND o.signed_version_id=o.current_version_id
        WHERE o.state='open' ORDER BY {order}
    """, {"ids": list(ids), "versions": list(versions)}).fetchall()
    if lock:
        rows.sort(key=lambda row: row["position"])
    index_text.describe(conn, rows)
    return [{"id": row["id"], "version_id": row["version_id"],
             "posting": row["posting"] | {"company": row["employer"] or row["posting"]["company"],
                                          "employer_key": row["employer_key"],
                                          index_version.INDEX_BOARD_VERSION: row["version"],
                                          "board_facts": row["board_facts"]}}
            for row in rows]


# Look up exactly the keys the two readers wrote. A cross product of steps and digests
# can scan every answer for a step.
MATCH_READS = """FROM (VALUES (decode(%(step)s,'hex'), {location}), (decode(%(detail)s,'hex'), {detail})) inputs(step_digest, read_digest)
    CROSS JOIN LATERAL (
        SELECT facts,saved_at FROM rolewatch_index.saved_facts f
        WHERE (f.step_digest,f.read_digest)=(inputs.step_digest,inputs.read_digest) LIMIT 1
    ) answer"""


def match_facts(conn, opening_ids, step_digests):
    """Use batch answers for complete listings. For a provisional source use only fresh
    requisition evidence. Its reads must never outlive the page as persistent location keys."""
    location, detail = step_digests
    rows = conn.execute(f"""
        SELECT o.id,v.id AS version_id,o.title,v.facts AS board_facts,reads.facts,reads.saved,
               v.location_digest IS NOT NULL AS batchable, verified.page->'posting'->'board_facts' AS verified_facts,
               verified.page->'silent' AS silent
        FROM unnest(%(ids)s::bigint[]) WITH ORDINALITY ranked(id,position)
        JOIN rolewatch_index.openings o ON o.id=ranked.id AND o.state='open'
        JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
        LEFT JOIN rolewatch_index.workday_details verified
            ON v.location_digest IS NULL AND verified.version={index_version.VERSION} AND verified.expires_at>now()
        CROSS JOIN LATERAL (
            SELECT COALESCE(v.location_digest,decode(verified.page->>'location_digest','hex')) AS location,
                   CASE WHEN v.location_digest IS NOT NULL THEN v.read_digest
                        ELSE decode(verified.page->>'detail_digest','hex') END AS full
        ) digests
        LEFT JOIN LATERAL (
            SELECT jsonb_object_agg(encode(step_digest,'hex'),facts) AS facts,
                   array_agg(saved_at ORDER BY step_digest,read_digest) AS saved
            {MATCH_READS.format(location="digests.location", detail="digests.full")}
        ) reads ON true
        ORDER BY ranked.position
    """, {"ids": list(opening_ids), "step": location, "detail": detail})
    for row in index_text.describe(conn, rows):
        fields = row["verified_facts"]
        if fields is None:
            fields = row["board_facts"]
        board = with_title_level(index_version.validate_facts(fields), row["title"])
        saved = {step: facts for step, value in (row["facts"] or {}).items()
                 if (facts := index_version.saved_facts(value)) is not None}
        if row["silent"]:
            saved[location] = PostingFacts()
        yield row, board, saved


# Past every entry ID, so a pass that starts at the newest entry pages by index like the pages after it.
NEWEST_WORK = 2**63 - 1


def queue_all_on_change(conn, job, revision):
    """Queue every open opening for the job when the revision of what it computes changed, such as its rules or its
    model. Returns whether it did. Triggers queue each opening that changes in between."""
    if not conn.execute("""INSERT INTO rolewatch_index.opening_work_revisions AS r (job,revision) VALUES (%s,%s)
                           ON CONFLICT (job) DO UPDATE SET revision=EXCLUDED.revision
                           WHERE r.revision<>EXCLUDED.revision""", (job, revision)).rowcount:
        return False
    # The new entries replace those still waiting, so a second change does not make the job read every opening twice.
    conn.execute("""WITH waiting AS (DELETE FROM rolewatch_index.opening_work WHERE job=%(job)s RETURNING opening_id)
                    INSERT INTO rolewatch_index.opening_work (job,opening_id)
                    SELECT %(job)s,id FROM (SELECT id FROM rolewatch_index.openings WHERE state='open'
                                            UNION SELECT opening_id FROM waiting) due ORDER BY id""", {"job": job})
    return True


def opening_work(conn, job, limit, before=NEWEST_WORK):
    """The job's newest queued openings, before the entry ID `before`. An opening can be queued more than once."""
    return conn.execute("""SELECT id,opening_id FROM rolewatch_index.opening_work
                           WHERE job=%s AND id<%s ORDER BY id DESC LIMIT %s""", (job, before, limit)).fetchall()


def finish_opening_work(conn, job, work):
    """Drop the entries a job is done with. A change since it read them added an entry of its own, which stays."""
    conn.execute("DELETE FROM rolewatch_index.opening_work WHERE job=%s AND id=ANY(%s)",
                 (job, [entry["id"] for entry in work]))


QUEUE_INDEX_SLACK = 32 * 1024 * 1024
QUEUE_ENTRY_BYTES = 100  # About twice what an entry takes in a packed index.


def shrink_queue_index(conn):
    """Rebuild the queue's index once the queue drained. Queueing every open posting grows it to hundreds of MB, and
    vacuum empties its pages without returning them, then reads them all on every pass."""
    # The rows the last vacuum counted, not the table's size: a drained table can keep its empty pages for a while.
    size = conn.execute("""SELECT pg_relation_size('rolewatch_index.opening_work_pkey') AS index_bytes,reltuples AS entries
                           FROM pg_class WHERE oid='rolewatch_index.opening_work'::regclass""").fetchone()
    if size["index_bytes"] <= size["entries"] * QUEUE_ENTRY_BYTES + QUEUE_INDEX_SLACK:
        return
    # Crawl saves wait behind this lock, so give up soon and try again the next day. A drained queue rebuilds at once.
    conn.execute("SET LOCAL lock_timeout = '5s'")
    try:
        with conn.transaction():
            # REINDEX locks the table, then the index: a job that read the queue and then deletes from it would deadlock.
            conn.execute("LOCK TABLE rolewatch_index.opening_work IN ACCESS EXCLUSIVE MODE")
            conn.execute("REINDEX INDEX rolewatch_index.opening_work_pkey")
    except LockNotAvailable:
        event("queue_index_busy", index_bytes=size["index_bytes"])


def unchecked_versions(conn, step_digest, opening_ids):
    """The open ones of these openings whose current version has no saved location read at the step. A version waiting
    for its Workday page has no read key yet and is left out."""
    return conn.execute("""
        SELECT o.id AS opening_id,v.id AS version_id,encode(v.location_digest,'hex') AS location_digest
        FROM rolewatch_index.openings o
        CROSS JOIN LATERAL (
            SELECT v.id,v.location_digest FROM rolewatch_index.posting_versions v
            WHERE v.id=o.current_version_id AND v.location_digest IS NOT NULL
              AND NOT EXISTS (SELECT FROM rolewatch_index.saved_facts f
                              WHERE f.step_digest=decode(%(step)s,'hex') AND f.read_digest=v.location_digest)
            LIMIT 1  -- Keeps a lookup per opening: unlimited, the planner hashes the whole table.
        ) v
        WHERE o.state='open' AND o.id=ANY(%(ids)s)
        ORDER BY o.id
    """, {"step": step_digest, "ids": opening_ids}).fetchall()


def demand_detail_reads(conn, versions):
    """Queue the detail reads of versions a search ranked whose remote hiring area is still open.
    Acquire row locks in the same key order as the worker completing demand."""
    with conn.cursor() as cursor:
        cursor.executemany("""INSERT INTO rolewatch_index.read_demand (opening_id,version_id) VALUES (%s,%s)
                              ON CONFLICT (opening_id,version_id) DO UPDATE SET demanded_at=now()""",
                           sorted(set(versions)))


def detail_demand_page(conn, step_digest, detail_digest, limit):
    """Pick a bounded page before joining the current openings. Repeated ranking does not reset the pass."""
    return conn.execute("""
        WITH page AS MATERIALIZED (
            SELECT opening_id,version_id,free_checked_at FROM rolewatch_index.read_demand
            ORDER BY free_checked_at NULLS FIRST,opening_id,version_id
            LIMIT %(limit)s
        )
        SELECT p.opening_id,p.version_id,v.id IS NOT NULL AS active,f.read_digest IS NOT NULL AS saved,
               NOT EXISTS (
                   SELECT FROM rolewatch_index.saved_facts
                   WHERE step_digest=decode(%(detail)s,'hex') AND read_digest=v.read_digest) AS detail_pending
        FROM page p
        LEFT JOIN rolewatch_index.openings o ON (o.id,o.current_version_id)=(p.opening_id,p.version_id) AND o.state='open'
        LEFT JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
        LEFT JOIN rolewatch_index.saved_facts f ON f.read_digest=v.location_digest AND f.step_digest=decode(%(step)s,'hex')
        WHERE p.free_checked_at IS NULL OR p.free_checked_at <= now() - interval '1 hour'
        ORDER BY p.free_checked_at NULLS FIRST,p.opening_id,p.version_id
    """, {"step": step_digest, "detail": detail_digest, "limit": limit}).fetchall()


def detail_read_demand(conn, detail, limit):
    """Rotate the selected versions to the back even if their paid detail read fails or shares another version's read."""
    rows = conn.execute(f"""
        WITH picked AS MATERIALIZED (
            SELECT d.opening_id,d.version_id,d.detail_selected_at
            FROM rolewatch_index.read_demand d
            JOIN rolewatch_index.openings o ON (o.id,o.current_version_id)=(d.opening_id,d.version_id) AND o.state='open'
            JOIN rolewatch_index.posting_versions v ON v.id=d.version_id
            WHERE v.location_digest IS NOT NULL AND NOT EXISTS (
                SELECT FROM rolewatch_index.saved_facts
                WHERE read_digest=v.read_digest AND step_digest=decode(%(detail)s,'hex'))
            ORDER BY d.detail_selected_at NULLS FIRST,d.opening_id,d.version_id
            LIMIT %(limit)s
        ), locked AS MATERIALIZED (
            SELECT d.opening_id,d.version_id FROM picked
            JOIN rolewatch_index.read_demand d USING (opening_id,version_id)
            ORDER BY d.opening_id,d.version_id
            FOR UPDATE OF d
        ), marked AS (
            UPDATE rolewatch_index.read_demand d SET detail_selected_at=now() FROM locked
            WHERE (d.opening_id,d.version_id)=(locked.opening_id,locked.version_id)
            RETURNING d.opening_id,d.version_id
        )
        SELECT encode(v.read_digest,'hex') AS read_digest,v.posting,vt.body AS description_body
        FROM marked JOIN picked USING (opening_id,version_id)
        JOIN rolewatch_index.posting_versions v ON v.id=marked.version_id {index_text.TEXT_JOIN}
        ORDER BY picked.detail_selected_at NULLS FIRST,picked.opening_id,picked.version_id
    """, {"detail": detail, "limit": limit}).fetchall()
    return {row["read_digest"]: row["posting"] for row in index_text.describe(conn, rows)}


def finish_detail_demand(conn, page, ready, step_digest, detail_digest):
    """Retire completed versions and cool down the rest of the page, in the matcher's lock order."""
    conn.execute(f"""
        WITH checked AS MATERIALIZED (
            SELECT d.opening_id,d.version_id
            FROM unnest(%(ids)s::bigint[],%(versions)s::bigint[]) p(opening_id,version_id)
            JOIN rolewatch_index.read_demand d USING (opening_id,version_id)
            ORDER BY d.opening_id,d.version_id
            FOR UPDATE OF d
        ), done AS MATERIALIZED (
            SELECT d.opening_id,d.version_id FROM checked d
            LEFT JOIN rolewatch_index.openings o ON (o.id,o.current_version_id)=(d.opening_id,d.version_id) AND o.state='open'
            LEFT JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
            WHERE o.id IS NULL OR v.location_digest IS NULL OR (
                d.opening_id=ANY(%(ready)s) AND EXISTS (
                    SELECT FROM rolewatch_index.saved_facts
                    WHERE step_digest=decode(%(step)s,'hex') AND read_digest=v.location_digest)
                AND EXISTS (
                    SELECT FROM rolewatch_index.saved_facts
                    WHERE step_digest=decode(%(detail)s,'hex') AND read_digest=v.read_digest)
                AND EXISTS (
                    SELECT FROM rolewatch_index.location_keys k
                    WHERE (k.opening_id,k.version_id)=(o.id,v.id)
                      AND k.reads_saved=(
                          SELECT array_agg(saved_at ORDER BY step_digest,read_digest)
                          {MATCH_READS.format(location="v.location_digest", detail="v.read_digest")})))
        ), removed AS (
            DELETE FROM rolewatch_index.read_demand d USING done
            WHERE (d.opening_id,d.version_id)=(done.opening_id,done.version_id)
        )
        UPDATE rolewatch_index.read_demand d
        SET free_checked_at=CASE WHEN d.opening_id=ANY(%(ready)s) THEN NULL ELSE now() END
        FROM checked
        WHERE (d.opening_id,d.version_id)=(checked.opening_id,checked.version_id)
          AND NOT EXISTS (SELECT FROM done WHERE (done.opening_id,done.version_id)=(d.opening_id,d.version_id))
    """, {"ids": [row["opening_id"] for row in page], "versions": [row["version_id"] for row in page],
          "ready": list(ready), "step": step_digest, "detail": detail_digest})


def queue_saved_reads(conn, steps, revision):
    """Queue the openings whose location keys may miss a read saved since the last call, or every one after a rules
    change. Returns the horizon: each read an older transaction saved is queued by now."""
    # Taken before the reads are, so one that commits meanwhile is at or past the horizon and is queued next time.
    horizon = conn.execute("SELECT pg_snapshot_xmin(pg_current_snapshot()) AS xmin").fetchone()["xmin"]
    if queue_all_on_change(conn, "location_keys", revision):
        # Drop the lists earlier rules left unused. A new scan waits for one that is publishing, and supersedes it.
        start_location_keys_scan(conn)
        conn.execute("""DELETE FROM rolewatch_index.location_key_lists l WHERE NOT EXISTS (
                            SELECT FROM rolewatch_index.location_keys k WHERE k.list_id=l.id)""")
    else:
        # The horizon is sent as a value and OFFSET 0 looks up each opening: otherwise PostgreSQL expects far more reads
        # than an hour saves and scans the whole index.
        reads_before = conn.execute(
            "SELECT reads_before FROM rolewatch_index.opening_work_revisions WHERE job='location_keys'").fetchone()["reads_before"]
        conn.execute("""
            INSERT INTO rolewatch_index.opening_work (job,opening_id)
            WITH saved AS MATERIALIZED (
                SELECT step_digest,read_digest FROM rolewatch_index.saved_facts
                WHERE step_digest=ANY(%(steps)s) AND saved_xid >= %(reads_before)s
            ), carrying AS (
                SELECT v.opening_id,v.id FROM saved s
                JOIN rolewatch_index.posting_versions v ON v.location_digest=s.read_digest
                UNION
                SELECT v.opening_id,v.id FROM saved s
                JOIN rolewatch_index.posting_versions v ON v.read_digest=s.read_digest
            )
            SELECT 'location_keys',o.id FROM carrying c
            CROSS JOIN LATERAL (
                SELECT id FROM rolewatch_index.openings
                WHERE (id,current_version_id)=(c.opening_id,c.id) AND state='open' OFFSET 0) o
        """, {"steps": [bytes.fromhex(step) for step in steps], "reads_before": reads_before})
    conn.execute("UPDATE rolewatch_index.opening_work_revisions SET reads_before=%s WHERE job='location_keys'", (horizon,))
    return horizon


def openings_with_location_read(conn, step_digest, opening_ids):
    """The open ones of these openings whose current version has a saved read at the location step. Only they get keys."""
    return [row["id"] for row in conn.execute("""
        SELECT o.id FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
        JOIN rolewatch_index.saved_facts f ON f.step_digest=decode(%s,'hex') AND f.read_digest=v.location_digest
        WHERE o.state='open' AND o.id=ANY(%s) ORDER BY o.id
    """, (step_digest, opening_ids))]


# Openings with reads newer than both the complete scan and the scan that wrote their own keys.
# Two plain joins, one per read a key follows, so PostgreSQL can start from the few new reads.
STALE_KEY_OPENINGS = " UNION ".join(f"""
    SELECT k.opening_id FROM rolewatch_index.saved_facts f
    JOIN rolewatch_index.posting_versions v ON v.{digest}=f.read_digest
    JOIN rolewatch_index.location_keys k ON (k.opening_id,k.version_id)=(v.opening_id,v.id)
    WHERE f.step_digest=ANY(%(steps)s) AND f.saved_xid >= %(horizon)s
      AND f.saved_xid >= k.snapshot_xmin
""" for digest in ("location_digest", "read_digest"))


class LocationKeys(NamedTuple):
    """A scan's keys, its snapshot horizon and the queue entries it covered. The scan that empties the queue carries
    `reads_before`, the horizon it advances for all rows."""
    scan_id: UUID
    horizon: str
    rows: list
    work: list
    reads_before: str | None


def start_location_keys_scan(conn):
    """Register a new facts scan as the only one that may publish. Commit this before the scan reads, so a scan that
    publishes before it read nothing this one cannot see. Until a first publish, the horizon holds every read stale."""
    scan_id = uuid4()
    conn.execute("""INSERT INTO rolewatch_index.location_keys_scan (scan_id,snapshot_xmin) VALUES (%s,'0')
                    ON CONFLICT (id) DO UPDATE SET scan_id=EXCLUDED.scan_id""", (scan_id,))
    return scan_id


def save_location_keys(conn, keys):
    """Publish the latest scan, writing only the keys that changed. Each computed row holds every read saved before the
    scan's horizon."""
    if not conn.execute("""UPDATE rolewatch_index.location_keys_scan
                           SET snapshot_xmin=COALESCE(%s,snapshot_xmin)
                           WHERE scan_id=%s RETURNING 1""",
                        (keys.reads_before, keys.scan_id)).fetchone():
        return False
    held = {row["opening_id"]: (row["version_id"], row["reads_saved"], row["list_id"]) for row in conn.execute(
        "SELECT opening_id,version_id,reads_saved,list_id FROM rolewatch_index.location_keys WHERE opening_id=ANY(%s)",
        ([row[0] for row in keys.rows],))}
    shared, rows = {}, []
    for opening_id, version, saved, *lists in keys.rows:
        list_id = uuid5(NAMESPACE_OID, json.dumps(lists))
        if held.get(opening_id) != (version, saved, list_id):
            shared[list_id] = lists
            rows.append((opening_id, version, saved, list_id, keys.horizon))
    with conn.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO rolewatch_index.location_key_lists (id,keys,confirmed) VALUES (%s,%s,%s)
            ON CONFLICT DO NOTHING
        """, [(list_id, *lists) for list_id, lists in shared.items()])
        cursor.executemany("""
            INSERT INTO rolewatch_index.location_keys (opening_id,version_id,reads_saved,list_id,snapshot_xmin)
            VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT (opening_id) DO UPDATE SET version_id=EXCLUDED.version_id,reads_saved=EXCLUDED.reads_saved,
                list_id=EXCLUDED.list_id,snapshot_xmin=EXCLUDED.snapshot_xmin
        """, rows)
    return True


def finish_location_keys_work(conn, keys):
    """Retire a published scan's queue entries, with the keys of the openings that now have none: closed, or left
    without a location read."""
    conn.execute("DELETE FROM rolewatch_index.location_keys WHERE opening_id=ANY(%s)",
                 (list({entry["opening_id"] for entry in keys.work} - {row[0] for row in keys.rows}),))
    finish_opening_work(conn, "location_keys", keys.work)


def postings_for_facts(conn, refs, *, active=False, board=False):
    """Each version's posting, keyed by (opening ID, version ID). With `board`, it carries the board's facts."""
    opening_ids, versions = zip(*refs)
    rows = conn.execute(f"""
        SELECT v.opening_id,v.id,v.posting,vt.body AS description_body{",v.facts AS board_facts" if board else ""}
        FROM unnest(%(ids)s::bigint[],%(versions)s::bigint[]) ids(opening_id,id)
        JOIN rolewatch_index.posting_versions v USING (opening_id,id) {index_text.TEXT_JOIN}
        JOIN rolewatch_index.openings o ON o.id=v.opening_id
        WHERE NOT %(active)s OR (o.current_version_id=v.id AND o.state='open')
    """, {"ids": list(opening_ids), "versions": list(versions), "active": active}).fetchall()
    index_text.describe(conn, rows)
    return {(row["opening_id"], row["id"]): row["posting"] | (
        {"board_facts": row["board_facts"]} if board else {}) for row in rows}
