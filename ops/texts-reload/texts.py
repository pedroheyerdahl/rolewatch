"""Move posting descriptions into the shared text store (migration 70) by reloading posting_versions.

    python texts.py pv        # posting_versions as JSON lines on stdout: description split out, plus a `kept` flag
    python texts.py samples   # 20,000 random descriptions as JSON lines, to train the zstd dictionary
    python texts.py boards    # board facts of versions still in use (current or listed), as COPY text
    python texts.py load SAMPLES_FILE < pv.jsonl   # into the emptied, migrated tables; progress on stderr

The export is the full table, so it is also the backup: posting || {"description": description} gives each row back.
`kept` is false for old versions of open jobs that nothing uses (Pedro, Dec 15): not the opening's current version,
no posting_presence row on it, seen more than 3 days ago, and its read_digest not pinned by the location benchmark.
The load leaves those out, stores each distinct description once through index_text (the code the index runs), cuts
descriptions longer than MAX_DESCRIPTION_CHARS and recomputes their read key through migration 70's save_texts."""
import json
import os
import sys
from itertools import batched

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from rolewatch import index_text
from rolewatch.index_retention import bench_digests
from rolewatch.index_text import MAX_DESCRIPTION_CHARS
from rolewatch.migrations.index_texts import save_texts

COLUMNS = ("opening_id", "version", "posting", "description", "source_id", "seen_at", "embedding_key", "read_digest",
           "kept")
EXPORT = """COPY (
    SELECT v.opening_id,v.version,v.posting-'description',
           CASE WHEN jsonb_typeof(v.posting->'description')='string' THEN v.posting->>'description' END,
           v.source_id,v.seen_at,v.embedding_key,v.read_digest,
           v.version=o.current_version OR o.state<>'open' OR v.seen_at>now()-interval '3 days'
             OR v.read_digest=ANY({pinned})
             OR EXISTS (SELECT FROM rolewatch_index.posting_presence p
                        WHERE p.opening_id=v.opening_id AND p.version=v.version)
    FROM rolewatch_index.posting_versions v JOIN rolewatch_index.openings o ON o.id=v.opening_id) TO STDOUT"""
SAMPLES = f"""COPY (SELECT left(posting->>'description',{MAX_DESCRIPTION_CHARS}) FROM rolewatch_index.posting_versions
                   WHERE jsonb_typeof(posting->'description')='string'
                   ORDER BY random() LIMIT {index_text.TRAINING_SAMPLES}) TO STDOUT"""
# The facts of versions the load keeps for certain. Others refill when their posting is read again.
BOARDS = """COPY (
    SELECT f.version,f.opening_id,f.revision,f.facts,f.location_digest
    FROM rolewatch_index.version_board_facts f JOIN rolewatch_index.openings o ON o.id=f.opening_id
    WHERE f.version=o.current_version
       OR EXISTS (SELECT FROM rolewatch_index.posting_presence p WHERE p.opening_id=f.opening_id AND p.version=f.version)
) TO STDOUT"""
LOAD = """COPY rolewatch_index.posting_versions
          (opening_id,version,posting,source_id,seen_at,embedding_key,read_digest,description_digest) FROM STDIN"""


def log(message):
    print(message, file=sys.stderr, flush=True)


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row)


def copy_out(query):
    """Each row as a JSON array on its own line: lossless for NULL and any text."""
    n = 0
    with connect() as conn, conn.cursor() as cur, cur.copy(query) as copy:
        for row in iter(copy.read_row, None):
            print(json.dumps(row, ensure_ascii=False))
            n += 1
            if n % 250000 == 0:
                log(f"{n} rows")
    log(f"done: {n} rows")


def copy_raw(query):
    """PostgreSQL's own COPY text, for loading back with COPY as it is."""
    with connect() as conn, conn.cursor() as cur, cur.copy(query) as copy:
        for block in copy:
            sys.stdout.buffer.write(block)


def rows(stream):
    for line in stream:
        yield dict(zip(COLUMNS, json.loads(line), strict=True))


def load(samples_file):
    with connect() as conn:
        with open(samples_file, encoding="utf-8") as samples:
            log(f"dictionary {index_text.train(conn, [json.loads(line)[0] for line in samples])}")
        conn.commit()
        loaded = cut = 0
        counts = {"t": 0, "f": 0}

        def kept():
            for row in rows(sys.stdin):
                counts[row["kept"]] += 1
                if row["kept"] == "t":
                    yield row

        for page in batched(kept(), 2000):
            # The title only matters to a cut description's read key, so only those payloads are parsed.
            saved = iter(save_texts(conn, [
                {"title": json.loads(row["posting"]).get("title") if len(row["description"]) > MAX_DESCRIPTION_CHARS
                 else None, "description": row["description"]} for row in page if row["description"] is not None]))
            with conn.cursor().copy(LOAD) as copy:
                for row in page:
                    digest, read_digest = next(saved) if row["description"] is not None else (None, None)
                    cut += read_digest is not None
                    copy.write_row((row["opening_id"], row["version"], row["posting"], row["source_id"],
                                    row["seen_at"], row["embedding_key"], read_digest or row["read_digest"], digest))
            conn.commit()
            loaded += len(page)
            if loaded % 100000 < 2000:
                log(f"{loaded} loaded, {counts['f']} left out")
        log(f"done: {loaded} loaded, {counts['f']} left out, {cut} descriptions cut to {MAX_DESCRIPTION_CHARS}")


def main():
    mode = sys.argv[1]
    if mode == "pv":
        copy_out(sql.SQL(EXPORT).format(pinned=sql.Literal(bench_digests())))
    elif mode == "samples":
        copy_out(SAMPLES)
    elif mode == "boards":
        copy_raw(BOARDS)
    elif mode == "load":
        load(sys.argv[2])
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
