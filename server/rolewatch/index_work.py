"""What screening and matching ask of the index: matched postings, reads on demand, and location keys."""
import json
from typing import NamedTuple
from uuid import NAMESPACE_OID, UUID, uuid4, uuid5

from .boards import workday
from . import index_text, index_version
from .posting_facts import PostingFacts
from .queues import DECIDED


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
    rows = conn.execute(f"""
        SELECT o.id,v.version,v.posting,vt.body AS description_body,{index_version.BOARD_FACTS_COLUMNS},
               -- Workspaces show the employer by its registry name, whichever board's spelling the posting has, and
               -- find it by its key, once dedup has signed this version; until then by its own company.
               COALESCE(e.name,v.posting->>'company') AS company,
               CASE WHEN o.signed_version=o.current_version THEN o.employer_key END AS employer_key
        FROM unnest(%(ids)s::bigint[],%(versions)s::text[]) WITH ORDINALITY wanted(id,version,position)
        JOIN rolewatch_index.openings o ON (o.id,o.current_version)=(wanted.id,wanted.version)
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(wanted.id,wanted.version)
        {index_text.TEXT_JOIN}
        {index_version.BOARD_FACTS_JOIN}
        LEFT JOIN rolewatch_index.employers e ON e.key=o.employer_key AND o.signed_version=o.current_version
        WHERE o.state='open' ORDER BY wanted.position
    """ + (" FOR SHARE OF o" if lock else ""), {"ids": list(ids), "versions": list(versions)}).fetchall()
    index_text.describe(conn, rows)
    return [{"id": row["id"], "version": row["version"],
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
               verified.page->'silent' AS silent
        FROM unnest(%(ids)s::bigint[]) WITH ORDINALITY ranked(id,position)
        JOIN rolewatch_index.openings o ON o.id=ranked.id AND o.state='open'
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
        {index_version.BOARD_FACTS_JOIN}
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
    """, {"ids": list(opening_ids), "step": location, "detail": detail})
    for row in rows:
        fields = row["verified_facts"]
        if fields is None:
            fields = index_version.board_facts_of(row)
        board = index_version.validate_facts(fields)
        # For a version saved without board facts, only the posting itself can tell
        # whether an existing detail answer describes the full source.
        if row["board_posting"] is not None and workday.needs_detail(row["board_posting"], fields):
            yield row, board, {}
            continue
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


def unchecked_versions(conn, step_digest, opening_ids):
    """The open ones of these openings whose current version has no saved location read at the step. A version waiting
    for its Workday page has no read key yet and is left out."""
    return conn.execute("""
        SELECT o.id AS opening_id,b.version,b.location_digest
        FROM rolewatch_index.openings o
        CROSS JOIN LATERAL (
            SELECT b.version,b.location_digest FROM rolewatch_index.version_board_facts b
            WHERE (b.version,b.opening_id)=(o.current_version,o.id) AND b.location_digest IS NOT NULL
              AND NOT EXISTS (SELECT FROM rolewatch_index.saved_facts f
                              WHERE f.step_digest=%(step)s AND f.read_digest=b.location_digest)
            LIMIT 1  -- Keeps a lookup per opening: unlimited, the planner hashes the whole facts table.
        ) b
        WHERE o.state='open' AND o.id=ANY(%(ids)s)
        ORDER BY o.id
    """, {"step": step_digest, "ids": opening_ids}).fetchall()


def demand_detail_reads(conn, versions):
    """Queue the detail reads of versions a search ranked whose remote hiring area is still open.
    Acquire row locks in the same key order as the worker completing demand."""
    with conn.cursor() as cursor:
        cursor.executemany("""INSERT INTO rolewatch_index.read_demand (opening_id,version) VALUES (%s,%s)
                              ON CONFLICT (opening_id,version) DO UPDATE SET demanded_at=now()""",
                           sorted(set(versions)))


def detail_demand_page(conn, step_digest, detail_digest, limit):
    """Pick a bounded page before joining the current openings. Repeated ranking does not reset the pass."""
    return conn.execute("""
        WITH page AS MATERIALIZED (
            SELECT opening_id,version,free_checked_at FROM rolewatch_index.read_demand
            ORDER BY free_checked_at NULLS FIRST,opening_id,version
            LIMIT %(limit)s
        )
        SELECT p.opening_id,p.version,v.version IS NOT NULL AS active,f.read_digest IS NOT NULL AS saved,
               NOT EXISTS (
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
            WHERE b.location_digest IS NOT NULL AND NOT EXISTS (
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
    """, {"detail": detail, "limit": limit}).fetchall()
    return {row["read_digest"]: row["posting"] for row in index_text.describe(conn, rows)}


def finish_detail_demand(conn, page, ready, step_digest, detail_digest):
    """Retire completed versions and cool down the rest of the page, in the matcher's lock order."""
    conn.execute(f"""
        WITH checked AS MATERIALIZED (
            SELECT d.opening_id,d.version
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
                AND EXISTS (
                    SELECT FROM rolewatch_index.saved_facts WHERE step_digest=%(detail)s AND read_digest=v.read_digest)
                AND EXISTS (
                    SELECT FROM rolewatch_index.location_keys k
                    WHERE (k.opening_id,k.version)=(v.opening_id,v.version)
                      AND k.reads_saved=(
                          SELECT array_agg(saved_at ORDER BY step_digest,read_digest)
                          {MATCH_READS.format(location="b.location_digest", detail="v.read_digest")})))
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
                SELECT b.opening_id,b.version FROM saved s
                JOIN rolewatch_index.version_board_facts b ON b.location_digest=s.read_digest
                UNION
                SELECT v.opening_id,v.version FROM saved s
                JOIN rolewatch_index.posting_versions v ON v.read_digest=s.read_digest
            )
            SELECT 'location_keys',o.id FROM carrying c
            CROSS JOIN LATERAL (
                SELECT id FROM rolewatch_index.openings
                WHERE (id,current_version)=(c.opening_id,c.version) AND state='open' OFFSET 0) o
        """, {"steps": list(steps), "reads_before": reads_before})
    conn.execute("UPDATE rolewatch_index.opening_work_revisions SET reads_before=%s WHERE job='location_keys'", (horizon,))
    return horizon


def openings_with_location_read(conn, step_digest, opening_ids):
    """The open ones of these openings whose current version has a saved read at the location step. Only they get keys."""
    return [row["id"] for row in conn.execute("""
        SELECT o.id FROM rolewatch_index.openings o
        JOIN rolewatch_index.version_board_facts b ON (b.version,b.opening_id)=(o.current_version,o.id)
        JOIN rolewatch_index.saved_facts f ON f.step_digest=%s AND f.read_digest=b.location_digest
        WHERE o.state='open' AND o.id=ANY(%s) ORDER BY o.id
    """, (step_digest, opening_ids))]


# Openings with reads newer than both the complete scan and the scan that wrote their own keys.
# Two plain joins, one per read a key follows, so PostgreSQL can start from the few new reads.
STALE_KEY_OPENINGS = " UNION ".join(f"""
    SELECT k.opening_id FROM rolewatch_index.saved_facts f
    JOIN rolewatch_index.{table} t ON t.{digest}=f.read_digest
    JOIN rolewatch_index.location_keys k USING (opening_id,version)
    WHERE f.step_digest=ANY(%(steps)s) AND f.saved_xid >= %(horizon)s
      AND f.saved_xid >= k.snapshot_xmin
""" for table, digest in (("version_board_facts", "location_digest"), ("posting_versions", "read_digest")))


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
    held = {row["opening_id"]: (row["version"], row["reads_saved"], row["list_id"]) for row in conn.execute(
        "SELECT opening_id,version,reads_saved,list_id FROM rolewatch_index.location_keys WHERE opening_id=ANY(%s)",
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
            INSERT INTO rolewatch_index.location_keys (opening_id,version,reads_saved,list_id,snapshot_xmin)
            VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT (opening_id) DO UPDATE SET version=EXCLUDED.version,reads_saved=EXCLUDED.reads_saved,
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
    """, {"ids": list(opening_ids), "versions": list(versions), "active": active}).fetchall()
    index_text.describe(conn, rows)
    return {(row["opening_id"], row["version"]): row["posting"] | (
        {"board_facts": index_version.board_facts_of(row)} if board else {}) for row in rows}
