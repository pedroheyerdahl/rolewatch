"""Index retention: trim what closed openings no longer need, in steps, so closed data levels off instead of growing.

    python -m rolewatch.index_retention           # dry run: what each step would remove, and its bytes
    python -m rolewatch.index_retention --apply   # remove it

The worker runs it daily and saves each run's counts as a scorecard. It removes only when
ROLEWATCH_INDEX_RETENTION=on; until then each daily run is a dry run.

Steps, by how long an opening has been closed:
- any time: search embeddings no open opening's current posting uses (matching reads only open openings), and saved
  reads of a step no current digest or `read_reuse.KEPT` names, three days after the step changed;
- 14 days: versions no source shows, saved description reads no kept posting shares, and each remaining posting's raw
  board data, board facts and description beyond the excerpt dedup compares;
- 30 days (the end of dedup's window for closed openings): the excerpt, leaving a small record;
- 90 days: the opening, the openings merged into it, and every row that names them;
- any time: stored description texts no version, workspace job or saved assessment input names any more.

Never trimmed: an opening a workspace job links to or matches (applications, decisions and the decision set), with
the openings merged into it, and the posting texts the location benchmark's labels name."""
import argparse
import json
import os
from pathlib import Path
from concurrent.futures import CancelledError
from datetime import datetime, timedelta, UTC
from time import monotonic

from . import ai_steps, employer, index_dedup, index_match, index_store, index_text, index_version, read_reuse, store
from .store import bind_connection_pool, connection_pool, db
from .telemetry import event, failure_reason

SAMPLE = "retention"
# The location benchmark's committed labels. Its panel is rebuilt from the postings they name, so those stay.
LABELS = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "location_bench_labels.json"
RUN_INTERVAL = timedelta(days=1)
EXCERPT_DAYS = 14
RECORD_DAYS = index_dedup.DEDUP_CLOSED_DAYS
DELETE_DAYS = 90
BATCH = 500
RETIRED_READ_DAYS = 3
RETIRED_BATCH = 5000
EMBEDDING_BATCH = 5000
TEXT_BATCH = 5000

# Families: a surviving opening and the openings merged into it, which hold only versions no source shows.
FAMILY = """WITH RECURSIVE family(root,id) AS (
    SELECT id,id FROM rolewatch_index.openings WHERE id=ANY(%(roots)s)
    UNION ALL SELECT f.root,o.id FROM family f JOIN rolewatch_index.openings o ON o.merged_into=f.id
)"""
UNLABELED = "NOT coalesce(v.read_digest=ANY(%(bench)s),false)"
# A version a source or the closed opening still shows. The rest are older versions and merged openings' leftovers.
SHOWN = """(EXISTS (SELECT FROM rolewatch_index.posting_presence p WHERE (p.opening_id,p.version)=(v.opening_id,v.version))
    OR EXISTS (SELECT FROM rolewatch_index.openings o
               WHERE (o.id,o.current_version)=(v.opening_id,v.version) AND o.state='closed'))"""
# A trimmed posting keeps what a closed job's card and dedup read: its text becomes the excerpt dedup compares
# (_excerpt_texts). A posting read again under the same version gets its full text back (index_store.upsert_posting).
EXCERPT = """(v.posting - 'raw' - 'location_evidence' - 'source_facts' || '{"trimmed":"excerpt"}')"""
# Past dedup's window, the record step takes over from the excerpt step.
UNTIL_RECORD = f"""EXISTS (SELECT FROM rolewatch_index.openings r
    WHERE r.id=f.root AND r.closed_at>=now()-make_interval(days=>{RECORD_DAYS}))"""
RECORD = """(v.posting - 'raw' - 'location_evidence' - 'source_facts' || '{"trimmed":"record"}')"""
# A trimmed version keeps no board facts, so a parser change doesn't parse trimmed postings again (refresh_board_facts).
DROP_BOARD_FACTS = """DELETE FROM rolewatch_index.version_board_facts b USING trimmed t
    WHERE (b.version,b.opening_id)=(t.version,t.opening_id)"""


class IndexNotReady(RuntimeError):
    pass


def enabled():
    return os.environ.get("ROLEWATCH_INDEX_RETENTION", "off") == "on"


def bench_digests():
    """The posting texts the location benchmark's labels name: its panel is rebuilt from them."""
    return sorted({case["text_digest"] for case in json.loads(LABELS.read_text(encoding="utf-8"))["cases"]})


def _pin(conn):
    """Save the surviving openings of every family a workspace job links to or matches, by link, posting key or
    identity keys, the way the decision set finds them."""
    conn.execute("DROP TABLE IF EXISTS pg_temp.retention_pinned")
    conn.execute("""
        CREATE TEMP TABLE retention_pinned AS
        WITH RECURSIVE pinned(id) AS (
            SELECT opening_id FROM index_job_openings
            UNION SELECT p.opening_id FROM jobs j
                  JOIN rolewatch_index.posting_presence p ON p.posting_key=j.posting->>'key'
            UNION SELECT o.id FROM jobs j JOIN rolewatch_index.openings o ON o.identity_keys && j.identity_keys
        ), lineage(id,merged_into) AS (
            SELECT o.id,o.merged_into FROM rolewatch_index.openings o JOIN pinned USING (id)
            UNION SELECT o.id,o.merged_into FROM lineage l JOIN rolewatch_index.openings o ON o.id=l.merged_into
        )
        SELECT DISTINCT id FROM lineage WHERE merged_into IS NULL""")
    conn.execute("ALTER TABLE retention_pinned ADD PRIMARY KEY (id)")


def _closed_roots(conn, days, after, until=None):
    """The next batch of unpinned openings closed at least `days` ago and, with `until`, less than `until` days ago,
    by ID after `after`. Each opening is in one step's range, so the dry run's counts add up and no step trims what
    a later one removes anyway."""
    return [row["id"] for row in conn.execute("""
        SELECT o.id FROM rolewatch_index.openings o
        WHERE o.state='closed' AND o.closed_at<now()-make_interval(days=>%(days)s) AND o.id>%(after)s
          AND (%(until)s::int IS NULL OR o.closed_at>=now()-make_interval(days=>%(until)s))
          AND NOT EXISTS (SELECT FROM retention_pinned p WHERE p.id=o.id)
        ORDER BY o.id LIMIT %(batch)s""", {"days": days, "until": until, "after": after, "batch": BATCH})]


def _add(totals, step, row):
    total = totals.setdefault(step, {"rows": 0, "bytes": 0})
    total["rows"] += int(row["rows"] or 0)
    total["bytes"] += int(row["bytes"] or 0)


def _drop_embeddings(conn, apply, totals, _bench):
    after = ""
    while True:
        row = conn.execute(f"""
            WITH batch AS (SELECT text_digest,model,embedding FROM rolewatch_index.embeddings
                           WHERE text_digest>%(after)s ORDER BY text_digest LIMIT {EMBEDDING_BATCH}),
            unused AS (SELECT * FROM batch b WHERE NOT EXISTS (
                SELECT FROM rolewatch_index.posting_versions v
                JOIN rolewatch_index.openings o ON (o.id,o.current_version)=(v.opening_id,v.version) AND o.state='open'
                WHERE v.embedding_key=b.text_digest))
            SELECT (SELECT max(text_digest) FROM batch) AS last,count(*) AS rows,
                   coalesce(sum(pg_column_size(embedding)),0) AS bytes,array_agg(text_digest) AS digests
            FROM unused""", {"after": after}).fetchone()
        if row["last"] is None:
            return
        if apply and row["rows"]:
            conn.execute("DELETE FROM rolewatch_index.embeddings WHERE text_digest=ANY(%s)", (row["digests"],))
        _add(totals, "embeddings", row)
        after = row["last"]
        yield


def _drop_retired_reads(conn, apply, totals, _bench):
    """A change to a step's prompt, reply or model gives it a new digest, and nothing reads the old digest's saved
    reads again unless `read_reuse.KEPT` carries them or their model reading still matches. Without this they stay,
    a full copy of every read per change. They go RETIRED_READ_DAYS after the change, so a rollback inside that grace
    finds every read, however old. Reads are saved under a digest until its step changes, so the newest read under a
    retired digest dates the change."""
    live = sorted(set(ai_steps.digests().values())
                  | {kept.step_digest for steps in read_reuse.KEPT.values() for kept in steps})
    readings = sorted(set(ai_steps.reading_digests(ai_steps.STEPS).values()))
    # shortcut: a digest nothing was saved under in the days before it retired (a quiet step, or one `read_reuse.KEPT`
    # listed) gets less grace, upgrade to a recorded change time if such reads become costly to buy again.
    retired = [row["step_digest"] for row in conn.execute(f"""
        SELECT step_digest FROM rolewatch_index.saved_facts WHERE step_digest<>ALL(%s)
        GROUP BY step_digest HAVING max(saved_at)<now()-make_interval(days=>{RETIRED_READ_DAYS})""", (live,))]
    after = ("", "")
    while True:
        row = conn.execute(f"""
            WITH batch AS (SELECT step_digest,read_digest,pg_column_size(s.*) AS bytes
                           FROM rolewatch_index.saved_facts s
                           WHERE (step_digest,read_digest)>(%(step)s,%(read)s) AND step_digest=ANY(%(retired)s)
                             AND (reading_digest IS NULL OR reading_digest<>ALL(%(readings)s))
                           ORDER BY step_digest,read_digest LIMIT {RETIRED_BATCH})
            SELECT count(*) AS rows,coalesce(sum(bytes),0) AS bytes,
                   (array_agg(step_digest ORDER BY step_digest DESC,read_digest DESC))[1] AS step,
                   (array_agg(read_digest ORDER BY step_digest DESC,read_digest DESC))[1] AS read,
                   array_agg(step_digest) AS steps,array_agg(read_digest) AS reads
            FROM batch""", {"step": after[0], "read": after[1], "retired": retired, "readings": readings}).fetchone()
        if not row["rows"]:
            return
        if apply:
            _delete_facts(conn, row)
        _add(totals, "retired_reads", row)
        after = (row["step"], row["read"])
        yield


def _unshared_facts(conn, args):
    """Keep both kinds of read while another opening still references the input."""
    return conn.execute(f"""{FAMILY}, digests AS (
            SELECT DISTINCT unnest(ARRAY[v.read_digest,b.location_digest]) AS read_digest
            FROM family f JOIN rolewatch_index.posting_versions v ON v.opening_id=f.id {index_version.BOARD_FACTS_JOIN}
            WHERE {UNLABELED})
        SELECT count(*) AS rows,coalesce(sum(pg_column_size(s.*)),0) AS bytes,
               array_agg(s.step_digest) AS steps,array_agg(s.read_digest) AS reads
        FROM digests d JOIN rolewatch_index.saved_facts s ON s.read_digest=d.read_digest
        WHERE NOT EXISTS (
            SELECT FROM rolewatch_index.version_board_facts b
            WHERE b.location_digest=d.read_digest AND b.opening_id<>ALL(%(roots)s))
        AND NOT EXISTS (
            SELECT FROM rolewatch_index.posting_versions v
            JOIN rolewatch_index.openings o ON o.id=v.opening_id
            WHERE v.read_digest=d.read_digest AND o.id<>ALL(%(roots)s)
              AND (o.state='open' OR o.state='closed' AND (o.closed_at>=now()-make_interval(days=>{EXCERPT_DAYS})
                   OR EXISTS (SELECT FROM retention_pinned p WHERE p.id=o.id))))""", args).fetchone()


def _delete_facts(conn, facts):
    if facts["rows"]:
        conn.execute("""DELETE FROM rolewatch_index.saved_facts s USING unnest(%s::text[],%s::text[]) d(step,read)
                        WHERE (s.step_digest,s.read_digest)=(d.step,d.read)""", (facts["steps"], facts["reads"]))


def _excerpt_texts(conn, args):
    """The excerpt each untrimmed version of these families keeps, saved as a text of its own."""
    rows = conn.execute(f"""{FAMILY}
        SELECT v.opening_id,v.version,'{{}}'::jsonb AS posting,vt.body AS description_body
        FROM family f JOIN rolewatch_index.posting_versions v ON v.opening_id=f.id {index_text.TEXT_JOIN}
        WHERE NOT v.posting ? 'trimmed' AND v.description_digest IS NOT NULL AND {UNLABELED} AND {UNTIL_RECORD}""",
                        args).fetchall()
    excerpts = index_text.save(conn, [row["posting"]["description"][:args["chars"]]
                                      for row in index_text.describe(conn, rows)])
    return [row["opening_id"] for row in rows], [row["version"] for row in rows], excerpts


def _trim_excerpts(conn, apply, totals, bench):
    after = 0
    while roots := _closed_roots(conn, EXCERPT_DAYS, after, DELETE_DAYS):
        args = {"roots": roots, "bench": bench, "chars": index_dedup.DEDUP_DESCRIPTION_CHARS}
        old = conn.execute(f"""{FAMILY}
            SELECT count(*) AS rows,coalesce(sum(pg_column_size(v.*)+coalesce(pg_column_size(b.facts),0)),0) AS bytes,
                   array_agg(v.opening_id) AS ids,array_agg(v.version) AS versions
            FROM family f JOIN rolewatch_index.posting_versions v ON v.opening_id=f.id {index_version.BOARD_FACTS_JOIN}
            WHERE {UNLABELED}
              AND NOT {SHOWN}""",
                           args).fetchone()
        facts = _unshared_facts(conn, args)
        text = conn.execute(f"""{FAMILY}
            SELECT count(*) AS rows,coalesce(sum(pg_column_size(v.posting)-pg_column_size({EXCERPT})
                                                + coalesce(pg_column_size(b.facts),0)),0) AS bytes
            FROM family f JOIN rolewatch_index.posting_versions v ON v.opening_id=f.id {index_version.BOARD_FACTS_JOIN}
            WHERE NOT v.posting ? 'trimmed' AND {UNLABELED} AND {UNTIL_RECORD} AND {SHOWN}""", args).fetchone()
        if apply:
            conn.execute("""DELETE FROM rolewatch_index.posting_versions v USING unnest(%s::bigint[],%s::text[]) d(id,version)
                            WHERE (v.opening_id,v.version)=(d.id,d.version)""", (old["ids"], old["versions"]))
            _delete_facts(conn, facts)
            ids, versions, excerpts = _excerpt_texts(conn, args)
            # A version with text is trimmed only if its excerpt was captured: one merged into the family since stays
            # whole for a later pass.
            conn.execute(f"""{FAMILY}, excerpt AS (
                SELECT * FROM unnest(%(ids)s::bigint[],%(versions)s::text[],%(excerpts)s::bytea[]) e(opening_id,version,digest)
            ), trimmed AS (
                UPDATE rolewatch_index.posting_versions v SET posting={EXCERPT},description_digest=(
                    SELECT e.digest FROM excerpt e WHERE (e.opening_id,e.version)=(v.opening_id,v.version))
                FROM family f WHERE v.opening_id=f.id AND NOT v.posting ? 'trimmed' AND {UNLABELED} AND {UNTIL_RECORD}
                  AND (v.description_digest IS NULL
                       OR EXISTS (SELECT FROM excerpt e WHERE (e.opening_id,e.version)=(v.opening_id,v.version)))
                RETURNING v.opening_id,v.version)
                {DROP_BOARD_FACTS}""", args | {"ids": ids, "versions": versions, "excerpts": excerpts})
        _add(totals, "versions", old)
        _add(totals, "saved_facts", facts)
        _add(totals, "excerpts", text)
        after = roots[-1]
        yield


def _trim_records(conn, apply, totals, bench):
    after = 0
    while roots := _closed_roots(conn, RECORD_DAYS, after, DELETE_DAYS):
        args = {"roots": roots, "bench": bench}
        text = conn.execute(f"""{FAMILY}
            SELECT count(*) AS rows,coalesce(sum(pg_column_size(v.posting)-pg_column_size({RECORD})
                                                + coalesce(pg_column_size(b.facts),0)),0) AS bytes
            FROM family f JOIN rolewatch_index.posting_versions v ON v.opening_id=f.id {index_version.BOARD_FACTS_JOIN}
            WHERE v.posting->>'trimmed' IS DISTINCT FROM 'record' AND {UNLABELED}""", args).fetchone()
        if apply and text["rows"]:
            conn.execute(f"""{FAMILY}, trimmed AS (
                UPDATE rolewatch_index.posting_versions v SET posting={RECORD},description_digest=NULL
                FROM family f WHERE v.opening_id=f.id AND v.posting->>'trimmed' IS DISTINCT FROM 'record'
                  AND {UNLABELED}
                RETURNING v.opening_id,v.version)
                {DROP_BOARD_FACTS}""", args)
        _add(totals, "records", text)
        after = roots[-1]
        yield


def _delete_openings(conn, apply, totals, bench):
    after = 0
    while roots := _closed_roots(conn, DELETE_DAYS, after):
        # A family holding a labeled text stays whole.
        ids = [row["id"] for row in conn.execute(f"""{FAMILY}
            SELECT f.id FROM family f WHERE NOT EXISTS (
                SELECT FROM family g JOIN rolewatch_index.posting_versions v ON v.opening_id=g.id
                WHERE g.root=f.root AND NOT {UNLABELED})""", {"roots": roots, "bench": bench})]
        # A family the 14-day step never saw (retention turned on late) still leaves no saved read behind.
        facts = _unshared_facts(conn, {"roots": ids, "bench": bench})
        size = conn.execute("""
            SELECT (SELECT count(*) FROM rolewatch_index.openings WHERE id=ANY(%(ids)s)) AS rows,
                   (SELECT coalesce(sum(pg_column_size(o.*)),0) FROM rolewatch_index.openings o WHERE o.id=ANY(%(ids)s))
                 + (SELECT coalesce(sum(pg_column_size(v.*)),0) FROM rolewatch_index.posting_versions v
                    WHERE v.opening_id=ANY(%(ids)s))
                 + (SELECT coalesce(sum(pg_column_size(p.*)),0) FROM rolewatch_index.posting_presence p
                    WHERE p.opening_id=ANY(%(ids)s)) AS bytes""", {"ids": ids}).fetchone()
        if apply and ids:
            _delete_facts(conn, facts)
            # The facts pass already drops location keys and read demand of openings no longer open.
            for table, column in (("opening_merges", "opening_id"), ("opening_merges", "into_id"),
                                  ("dedup_decisions", "opening_id"), ("dedup_decisions", "other_id"),
                                  ("posting_presence", "opening_id"), ("posting_versions", "opening_id")):
                conn.execute(f"DELETE FROM rolewatch_index.{table} WHERE {column}=ANY(%s)", (ids,))
            # Merged openings go first: each names the opening it went into.
            conn.execute("DELETE FROM rolewatch_index.openings WHERE id=ANY(%s) AND merged_into IS NOT NULL", (ids,))
            conn.execute("DELETE FROM rolewatch_index.openings WHERE id=ANY(%s)", (ids,))
        _add(totals, "saved_facts", facts)
        _add(totals, "openings", size)
        after = roots[-1]
        yield


# A text some version, workspace job or saved assessment input still names. The two workspace tables also hold it
# by foreign key, so a delete that raced one of them fails instead of leaving a job without its text.
NAMED = """(EXISTS (SELECT FROM rolewatch_index.posting_versions v WHERE v.description_digest=t.digest)
    OR EXISTS (SELECT FROM jobs j WHERE j.description_digest=t.digest)
    OR EXISTS (SELECT FROM assessments a WHERE a.description_digest=t.digest))"""


def _drop_texts(conn, apply, totals, _bench):
    """Texts nothing names any more, once retention trimmed or deleted every version that did and no workspace job
    or assessment input reads them."""
    after = b""
    while True:
        row = conn.execute(f"""
            WITH batch AS (SELECT digest FROM rolewatch_index.texts WHERE digest>%(after)s ORDER BY digest
                           LIMIT {TEXT_BATCH}),
            unused AS (SELECT t.digest,pg_column_size(t.body) AS bytes FROM batch b
                       JOIN rolewatch_index.texts t USING (digest)
                       WHERE NOT {NAMED})
            SELECT (SELECT digest FROM batch ORDER BY digest DESC LIMIT 1) AS last,count(*) AS rows,coalesce(sum(bytes),0) AS bytes,
                   array_agg(digest) AS digests
            FROM unused""", {"after": after}).fetchone()
        if row["last"] is None:
            return
        if apply and row["rows"]:
            # A crawl holding one of these texts to reuse it (index_text.save) keeps it. The reference check runs again
            # after the lock, in a new statement, so it also sees a crawl that saved the text since the batch was read.
            locked = [r["digest"] for r in conn.execute("""SELECT digest FROM rolewatch_index.texts WHERE digest=ANY(%s)
                                                          FOR UPDATE SKIP LOCKED""", (row["digests"],))]
            row = conn.execute(f"""WITH deleted AS (
                DELETE FROM rolewatch_index.texts t WHERE t.digest=ANY(%s) AND NOT {NAMED}
                RETURNING pg_column_size(t.body) AS bytes)
                SELECT count(*) AS rows,coalesce(sum(bytes),0) AS bytes,%s::bytea AS last FROM deleted""",
                               (locked, row["last"])).fetchone()
        _add(totals, "texts", row)
        after = row["last"]
        yield


STEPS = (_drop_embeddings, _drop_retired_reads, _trim_excerpts, _trim_records, _delete_openings, _drop_texts)


def _saved_facts_storage(conn):
    # Read about 4 MiB of heap pages, even if the cache has grown to several GB, and extrapolate from their live rows.
    # A row's size counts its out-of-line values, so it compares with the heap plus TOAST, not the heap alone.
    return conn.execute("""
        WITH sample AS (
            SELECT least(100.0, 100.0 * 4194304 / greatest(pg_relation_size('rolewatch_index.saved_facts'), 1)) AS percent
        ), tuples AS (
            SELECT sum(pg_column_size(f)) AS bytes
            FROM rolewatch_index.saved_facts f TABLESAMPLE SYSTEM ((SELECT percent FROM sample))
        )
        SELECT pg_table_size('rolewatch_index.saved_facts') AS table_bytes,
               pg_total_relation_size('rolewatch_index.saved_facts') AS total_bytes,
               CASE WHEN percent = 100 THEN coalesce(bytes, 0)
                    ELSE round(bytes * 100.0 / percent)::bigint
               END AS estimated_live_tuple_bytes
        FROM sample CROSS JOIN tuples
        """).fetchone()


def trim(check_stopping, *, apply):
    """Run every step, committing each batch, so locks stay short and a stopping worker loses one batch. Returns each
    step's rows and bytes, removed or, in a dry run, due, and the observed saved-facts cache size."""
    bench = bench_digests()
    totals = {}
    # Without it, keeping a shared saved read scans every version. While another process builds it, the worker retries
    # the next hour (one that never builds shows as index_retention_overdue).
    index_match.ensure_search_indexes()
    with db(control=True) as conn:
        for name in ("posting_versions_read_digest", "board_location_digest"):
            if not conn.execute("""SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
                                   WHERE c.relname=%s AND i.indisvalid""", (name,)).fetchone():
                raise IndexNotReady(f"The {name} index is not built yet.")
    started = monotonic()
    with db(control=True) as conn:
        conn.execute("SET statement_timeout = '5min'")
        try:
            _pin(conn)
            conn.commit()
            for step in STEPS:
                for _ in step(conn, apply, totals, bench):
                    conn.commit()
                    check_stopping()
            saved_facts_storage = _saved_facts_storage(conn)
        finally:
            conn.rollback()
            conn.execute("DROP TABLE IF EXISTS pg_temp.retention_pinned")
            conn.execute("RESET statement_timeout")
    return {"applied": apply, "seconds": round(monotonic() - started), "steps": totals,
            "saved_facts_storage": saved_facts_storage}


def retention_tick():
    """Run retention when the last completed run is a day old."""
    try:
        with db(control=True) as conn:
            last = index_store.last_coverage_scorecard(conn, SAMPLE)
        if last is not None and last["created_at"] > datetime.now(UTC) - RUN_INTERVAL:
            return
        employer.expire_pages()
        card = trim(store.check_worker_stopping, apply=enabled())
        with db(control=True) as conn:
            index_store.save_coverage_scorecard(conn, SAMPLE, card)
    except (CancelledError, IndexNotReady):
        return
    except Exception as exc:
        # A failed run must not stop the worker. The next hourly check retries it.
        event("index_retention_failed", level="error", reason=failure_reason(exc))
        return
    event("index_retention_saved", applied=card["applied"], seconds=card["seconds"], **{
        f"{step}_rows": total["rows"] for step, total in card["steps"].items()})


def main(argv=None):
    parser = argparse.ArgumentParser(description="Print what index retention removes from closed openings, step by step.")
    parser.add_argument("--apply", action="store_true", help="Remove it. Without this, nothing changes.")
    args = parser.parse_args(argv)
    with connection_pool() as pool, bind_connection_pool(pool):
        print(json.dumps(trim(lambda: None, apply=args.apply), indent=2))


if __name__ == "__main__":
    main()
